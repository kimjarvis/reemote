# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``zabbix_agent`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.zabbix_agent`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``zabbix_agent`` role mapping (``server``, ``serveractive``, ``version``
   and the rest of the :class:`~reemote.roles.zabbix_agent.ZabbixAgentVars`
   fields) is bound under the bare field names -- ``zabbix_agent_server`` in
   the inventory sets ``server``.
3. **Await** the factory -- ``zabbix_agent(vars_set)`` is ``async def``
   because it downloads the vendor signing key control-side before returning
   the deploy. That IO runs even under ``dry`` (§6.3). Here the overrides
   move the repository into this script (§"Prerequisite" below), so the
   factory has no IO of its own left to do and ``main`` fetches the key.
4. Drive the deploy with ``run_waves``: a ``dry=True`` preview first, then
   the real apply.

Installing and running
----------------------

The role renders ``zabbix_agentd.conf.j2`` with Jinja2, so the ``templates``
extra is required::

    uv run python examples/roles/zabbix_agent.py

Or with an explicit extra::

    pip install "reemote[templates]"
    python examples/roles/zabbix_agent.py

The control machine needs outbound HTTP to ``repo.zabbix.com`` (the signing key,
which this script fetches once before the first wave) and each target needs egress
to the same host for its own manager: the apt archive on Ubuntu, the
``rhel/<major>`` one on RedHat. Hosts outside the ``"Ubuntu"`` and ``"RedHat"``
families are skipped silently by the role's guard.

Prerequisite -- the vendor repository
-------------------------------------

No stock archive carries the three packages the role installs
(``zabbix-agent``, ``zabbix-sender``, ``zabbix-get``): they live on
``repo.zabbix.com`` only. So the example writes that repository itself, through the
package-manager modules, and hands the packages over the wave the role's own
install will read:

* ``apt.key`` places the armored vendor key in ``/etc/apt/trusted.gpg.d/``, gated on
  its key id so a converged host reports no change;
* ``apt.repo`` writes the ``deb`` line and refreshes the index (``update_cache``);
* ``dnf.repo`` writes the ``[zabbix]`` file, whose ``$releasever`` dnf expands;
* ``dnf.packages`` installs the trio on the RedHat side, scoped to that one
  repository with ``repos=("zabbix",)``.

Each carries a ``when`` guard, so an Alpine host sees four skipped lines and the
role's own silence, and every one of them lands in the wave ahead of the role's
package requests -- the driver applies each request before pulling the next out of
a wave.

The scoped install is needed because EPEL carries Zabbix packages of its own on
both supported majors, and none of them is spelled the way the role asks. On EPEL 9
``zabbix-agent`` is a Zabbix 6.0 (``1:6.0.48-1.el9``): the epoch outranks the
vendor's un-epochled ``7.0.32``, so an unscoped request resolves ``zabbix-agent`` to
EPEL, which requires EPEL's ``zabbix`` package -- the archive that still owns
``/usr/bin/zabbix_get`` and ``/usr/bin/zabbix_sender`` -- and the transaction dies
at its test with ``file /usr/bin/zabbix_sender conflicts between attempted
installs``. On EPEL 10 there is no ``zabbix-agent`` package at all: the archive
publishes the dotted ``zabbix7.0-agent``, which *provides* the plain name, so an
unscoped request takes EPEL's stream wherever the vendor has no candidate -- and
there the vendor wins only on a release comparison (``7.0.32-release2`` over
``7.0.32-1``), never on the name. Scoping the transaction to the vendor repository
settles both without consulting either -- ``repos`` renders dnf's
``--disablerepo='*' --enablerepo=zabbix`` -- so the prerequisite installs three
``7.0.32`` packages, the role's own (unscoped) package request then reads the trio
as installed and reports no change, and no EPEL ``zabbix`` is ever pulled in. The apt
side needs no such scope, since there the vendor version really is the newer one.
Nothing on this path is the role's own EPEL lane: ``repo`` is overridden to
``"other"``, so the ``epel_packages`` rename never runs -- the role's D17 note
carries the names EPEL really publishes.

The repository cannot come from the role's own stage on these hosts.
:attr:`~reemote.roles.zabbix_agent.ZabbixAgentVars.repo` ``= "zabbix"`` looks the
(``version``, codename) pair up in the role's ``sign_keys`` table, which is upstream's
4.4-era one and lists no ``noble`` row, so a 24.04 host raises the D4
:class:`ValueError` at its release read. The example therefore overrides ``repo`` to
``"other"`` -- the role's own spelling for "managed outside me" -- and ``version`` to
``"7.0"``, the release whose vendor archive serves both supported families here (4.4 has
no ``rhel/9`` directory either). ``server`` and ``serveractive`` are overridden to a
placeholder Zabbix server, so the rendered configuration names a source instead of
reproducing upstream's empty ``Server=`` line.

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The signing key is fetched in ``main``, before either pass, and the dry pass
parks at each host's release read -- ``fact(LsbRelease)`` on Ubuntu,
``fact(LinuxDistribution)`` on RedHat -- so it plans one wave deep: the four
prerequisite requests, then that barrier on every supported host. A
converged rerun is the honest preview: run the whole program a second time and
every package, repository and configuration line reports no change, and the
restart-handler wave disappears -- the checkpoint's notification set holds none
of the notifying request names. The one exception is the role's own RedHat
SELinux exemption: ``Allow zabbix_agent to start (SELinux)`` re-plans
``semanage permissive -a`` on every pass, because its ``PermissiveDomains`` read
is the unprivileged ``semanage permissive -l``, which an enforcing host refuses
(``ValueError: SELinux policy is not managed or store cannot be accessed``), so
the request never sees the exemption it made. It is a no-op command and its name
sits outside the role's notifying set, so it changes nothing downstream. On
RedHat one stage disappears outright: with
``repo: "other"`` the role never reaches its own ``.repo`` writes, so
``Do a yum clean`` is not issued at all (D15) and the example's ``dnf.repo`` request
stands in for that whole wave.

The undo pass
-------------

Like the apache example's restore finally, ``main`` ends by handing the host
back -- a plain ``run`` of the removal directions for everything this script
and the role together placed: ``systemd.service`` down-and-disables
``zabbix-agent``; a guarded elevated ``semanage permissive -d`` drops the SELinux
exemption the role re-applies every pass; the three packages come out
(``purge=True`` on apt); the artifacts go (Ubuntu the ``ZABBIX_APT_FILENAME``
drop-in line and the global-trust keyring, RedHat the ``[zabbix]`` repo file --
issue #107's ``zabbix`` residue); and ``files.directory`` clears ``/etc/zabbix``
of the rendered ``zabbix_agentd.conf`` an RPM would otherwise leave as a
``.rpmsave``. Fact-gated throughout, so an untouched host plans nothing.
"""

import asyncio
import io
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    systemd,
    validate_inventory,
)
from reemote.modules import apt, dnf, files
from reemote.roles import ZabbixAgentVars, zabbix_agent

#: The Zabbix release the example installs. 4.4 -- the role's default -- has no
#: ``rhel/9`` directory and no ``noble`` suite on ``repo.zabbix.com``; this one serves
#: both supported families on the demo hosts.
ZABBIX_VERSION = "7.0"

#: The Ubuntu suite named in the apt line. ``apt.repo`` writes a literal line, so the
#: example pins the release it verified; another suite needs its own name here.
ZABBIX_CODENAME = "noble"

#: The Zabbix server the rendered configuration allows for passive checks and reports
#: active checks to. Upstream leaves both variables empty; the example names a
#: placeholder so the converged agent has a server line worth reading.
ZABBIX_SERVER = "192.168.1.10"

#: The vendor signing key, the short id ``apt.key`` gates on, and the keyring path --
#: the same trio the role's Debian stage uses, in D3's global-trust location so the
#: ``deb`` line needs no ``signed-by`` option.
ZABBIX_KEY_URL = "http://repo.zabbix.com/zabbix-official-repo.key"
ZABBIX_KEY_ID = "A14FE591"
ZABBIX_KEYRING = "/etc/apt/trusted.gpg.d/zabbix-official-repo.gpg"

#: The two repository lines, both served from :data:`ZABBIX_REPO_BASE`. The apt file
#: keeps the name the role gives its own (``repo_zabbix_com_zabbix_<version>_ubuntu``)
#: and the dnf file the vendor's ``[zabbix]`` id, with ``$releasever`` left for dnf to
#: expand. Neither copies the role's second, non-supported repository: one archive is
#: enough for the three packages.
ZABBIX_REPO_BASE = f"http://repo.zabbix.com/zabbix/{ZABBIX_VERSION}"
ZABBIX_VERSION_FILED = ZABBIX_VERSION.replace(".", "_")
ZABBIX_APT_LINE = f"deb {ZABBIX_REPO_BASE}/ubuntu {ZABBIX_CODENAME} main"
ZABBIX_APT_FILENAME = f"repo_zabbix_com_zabbix_{ZABBIX_VERSION_FILED}_ubuntu"
ZABBIX_DNF_BASEURL = f"{ZABBIX_REPO_BASE}/rhel/$releasever/$basearch/"

#: The trio the role installs, restated here for the repository-scoped RedHat
#: prerequisite. Same names as the role's default
#: :attr:`~reemote.roles.zabbix_agent.ZabbixAgentVars.packages`.
ZABBIX_PACKAGES = ("zabbix-agent", "zabbix-sender", "zabbix-get")

#: The id of the repository file ``dnf.repo`` writes below, and the scope of the
#: scoped install -- the id dnf's ``--enablerepo`` takes.
ZABBIX_REPO_ID = "zabbix"

#: Bound above the inventory's ``zabbix_agent`` mapping: the pinned release, the
#: repository this script manages (the default cannot survive D4's table), and the two
#: server addresses. A mapping in ``inventory.json`` still supplies anything else.
ZABBIX_OVERRIDES: dict[str, object] = {
    "version": ZABBIX_VERSION,
    "repo": "other",
    "server": ZABBIX_SERVER,
    "serveractive": ZABBIX_SERVER,
}


def is_ubuntu(host: Host) -> bool:
    """The apt family: ``host.family == "Ubuntu"``."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """The dnf family: ``host.family == "RedHat"``."""
    return host.family == "RedHat"


#: The unit the role starts and enables, the config tree it renders into, and
#: the permissive domain the SELinux stage re-adds every pass.
ZABBIX_SERVICE = "zabbix-agent"
ZABBIX_CONF_DIR = "/etc/zabbix"
ZABBIX_PERMISSIVE_DOMAIN = "zabbix_agent_t"

#: The SELinux exemption lives outside every operation's reach -- the role
#: runs ``semanage permissive -a`` as its own act -- so the undo rides one
#: guarded elevated action: remove the domain only where it is actually
#: listed, exit 0 on a host the example never served.
ZABBIX_PERMISSIVE_UNDO_COMMAND = (
    "sh -c 'if semanage permissive -l 2>/dev/null | grep -qx "
    f"{ZABBIX_PERMISSIVE_DOMAIN}; "
    f"then semanage permissive -d {ZABBIX_PERMISSIVE_DOMAIN}; fi'"
)


def undo_zabbix_agent(host: Host) -> Generator[OperationRequest]:
    """Stop the agent, drop the vendor artifacts, remove packages and config.

    Service first while the unit file exists, then the family's repository
    and key artifacts, then the package trio, then the rendered config tree.
    Branches read only ``host.family`` -- static inventory data -- and every
    request is fact-gated: a host the demo never touched sends nothing.
    """
    if host.family not in ("Ubuntu", "RedHat"):
        return
    yield op(
        systemd.service,
        name="Stop and disable zabbix-agent",
        service=ZABBIX_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        yield op(
            apt.repo,
            name="Remove the Zabbix Ubuntu repository",
            src=ZABBIX_APT_LINE,
            filename=ZABBIX_APT_FILENAME,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name=f"Remove {ZABBIX_KEYRING}",
            path=ZABBIX_KEYRING,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove the Zabbix packages",
            packages=ZABBIX_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the Zabbix RHEL repository",
            src=ZABBIX_REPO_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove the Zabbix packages",
            packages=ZABBIX_PACKAGES,
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {ZABBIX_CONF_DIR}",
        path=ZABBIX_CONF_DIR,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy (plus the RedHat semanage action) over both families."""
    entries = [entry for entry in inventory if entry.get("family") in ("Ubuntu", "RedHat")]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_zabbix_agent)
    redhat = [Host.from_inventory(entry) for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        try:
            results = await gather_action(
                redhat, Shell, command=ZABBIX_PERMISSIVE_UNDO_COMMAND, sudo=True
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in redhat))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, ZABBIX_PERMISSIVE_UNDO_COMMAND, result["exit_status"], result["stderr"]
                )
    print("\n== Undo pass: zabbix-agent removed, repo/key/config handed back ==")


#: The shell command the capability gate runs on each Ubuntu host to learn its
#: codename. Sourcing ``/etc/os-release`` is the standard idiom; the variable
#: is already set and the echo prints it.
ZABBIX_CODENAME_PROBE = '. /etc/os-release && echo "$VERSION_CODENAME"'


async def zabbix_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Ubuntu/RedHat entries whose codename can install from the pinned suite.

    The example writes a literal ``deb …/noble main`` line (ZABBIX_CODENAME);
    a Ubuntu host whose codename is not noble -- jammy's archive carries
    ``1:5.0.17`` which conflicts with the 7.0 suite -- fails with "E: Unable
    to correct problems, you have held broken packages". RedHat uses
    ``$releasever`` and is always kept. Returns ``None`` when no Ubuntu/RedHat
    entry exists (nothing to gate); otherwise the capable subset.
    """
    supported = [e for e in entries if e.get("family") in ("Ubuntu", "RedHat")]
    if not supported:
        return None
    ubuntu = [e for e in supported if e.get("family") == "Ubuntu"]
    blocked: set[str] = set()
    if ubuntu:
        hosts = [Host.from_inventory(e) for e in ubuntu]
        try:
            results = await gather_action(hosts, Shell, command=ZABBIX_CODENAME_PROBE)
        finally:
            await asyncio.gather(*(h.aclose() for h in hosts))
        for e in ubuntu:
            result = results[e["host"]]
            stdout = (result["stdout"] if result else "").strip()
            # Keep the host only when its codename matches the pinned suite.
            # A missing probe result (host unreachable) is kept so the deploy
            # surfaces the real connection error.
            if result and stdout != ZABBIX_CODENAME:
                blocked.add(e["host"])
    return [e for e in supported if e["host"] not in blocked]


def _key_stream(key_text: str) -> io.BytesIO:
    """The fetched armored key as the stream ``apt.key`` reads.

    Built per host, the way the role builds its own: a stream is hashable but
    identity-compared, so a single module-level stream would be consumed by the first
    host to install it.
    """
    return io.BytesIO(key_text.encode("utf-8"))


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below; ``demo_ok`` makes a failed teardown honest -- apache.py.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #120 section 4): the example pins
        # ZABBIX_CODENAME="noble" in the apt line; a jammy host whose codename
        # differs cannot satisfy the versioned packages from that suite.
        capable = await zabbix_capable(entries)
        if capable is not None:
            if not capable:
                print(
                    "\n== Skipped: no Ubuntu/RedHat host in this inventory can "
                    "install from the pinned Zabbix suite =="
                )
                return
            entries = capable

        inventory = entries

        # Resolve the role's variables before any host is contacted. The overrides sit
        # above the inventory's mapping, so the example needs no inventory edit.
        vars_set = resolve_vars(
            ZabbixAgentVars, "zabbix_agent", inventory, overrides=ZABBIX_OVERRIDES
        )

        # Control-side IO, once for the whole inventory and ahead of both passes: the
        # armored vendor key. ``files.fetch_url`` is the helper the role's own factory
        # uses for this URL; the text is frozen here and the stream is built per host.
        key_text = await files.fetch_url(ZABBIX_KEY_URL)

        # The factory stays ``async def`` for its default ``repo``, which downloads this
        # key itself; with ``repo: "other"`` it has no IO left and returns directly.
        deploy_role = await zabbix_agent(vars_set)

        def deploy(host: Host):
            # The prerequisite, ahead of the role in the same deploy: the driver applies
            # each request before pulling the next one out of a wave, so the role's
            # package install already sees the repository this script just wrote.
            yield op(
                apt.key,
                name="Install the Zabbix repository key",
                src=_key_stream(key_text),
                dest=ZABBIX_KEYRING,
                keyid=ZABBIX_KEY_ID,
                sudo=True,
                when=is_ubuntu,
            )
            yield op(
                apt.repo,
                name="Add the Zabbix Ubuntu repository",
                src=ZABBIX_APT_LINE,
                filename=ZABBIX_APT_FILENAME,
                update_cache=True,
                sudo=True,
                when=is_ubuntu,
            )
            yield op(
                dnf.repo,
                name="Add the Zabbix RHEL repository",
                src="zabbix",
                description="Zabbix Official Repository - $basearch",
                baseurl=ZABBIX_DNF_BASEURL,
                gpgcheck=False,
                sudo=True,
                when=is_redhat,
            )
            yield op(
                dnf.packages,
                name="Install the Zabbix agent packages from the vendor repository",
                packages=ZABBIX_PACKAGES,
                repos=(ZABBIX_REPO_ID,),
                sudo=True,
                when=is_redhat,
            )
            yield from scoped("zabbix_agent", deploy_role)(host)

        # Dry preview: one wave deep (parks at each family's release barrier).
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError), a
        # refused control-side fetch, or the role body's own gate: a scoped-out knob
        # (D11) or a RedHat release read with no numeric major version (D20) -- plus,
        # for an inventory that puts ``repo`` back to ``"zabbix"``, the (version,
        # codename) pair D4's frozen table has no key for.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass: runs whether the demo converged, raised or was cut
        # short. Same contract as the apache example's restore finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
