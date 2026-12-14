# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``solr`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.solr`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``solr`` role mapping (``version``, ``user``, ``port``, the two heap sizes,
   ``cores`` and the rest of the :class:`~reemote.roles.solr.SolrVars` field
   surface) is bound under the bare field names, the call-site
   ``SOLR_OVERRIDES`` below wins over them, and a bad value raises before any
   host is contacted.
3. Build the deploy -- the role's whole task list and its one handler, one
   per-host generator -- composed behind the Java prerequisite (see below), and
   drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``FileExists`` read that gates the
   whole install branch and the ``checkpoint("configure done")`` that selects
   the ``restart solr`` hosts sit *inside* the body, not in a separate
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The release tarball is fetched *control-side* twice on a fresh host
(the download and the URL-sourced extraction -- see deviations D2/D3 on the
role page), so the apply pass transfers a few hundred megabytes before the
target's own ``install_solr_service.sh`` takes over.

Prerequisite
------------

Solr needs a Java runtime on the target: the upstream README's
``geerlingguy.java`` requirement. Rather than asking the operator to install a
JDK out of band, this example composes the shipped :func:`~reemote.roles.java.java`
role as the leading stage of the same deploy --
``yield from scoped("java", java(java_vars))(host)`` -- which reads the
distribution barrier, picks the family/major-version OpenJDK package and
installs it with apt or dnf. Both roles guard on the same two families, so the
composed stage simply emits nothing on a host the example skips (the Alpine
entry), and no ``when`` guard is needed. The default :class:`~reemote.roles.java.JavaVars`
are used as-is; ``JAVA_HOME`` is not exported, since the installer finds the JVM
through the distro package's own path.

The RedHat hosts need one more thing the role never asks for: the vendor's
``install_solr_service.sh`` installs a SysV script at ``/etc/init.d/solr``, which
systemd's sysv generator turns into ``solr.service`` -- run in the ``init_t``
domain, where the stock policy denies ``init_t`` the ``execute`` of
``su_exec_t``. The script's own ``su - solr -c ...`` line then dies with
``/usr/bin/su: Permission denied`` and the unit fails at status 126. Ubuntu
(AppArmor, no such label) is unaffected. So the example exempts the domain the
way the shipped :func:`~reemote.selinux.permissive_domain` operation documents,
ahead of both roles and gated on ``is_redhat``:

* ``dnf.packages`` installs ``policycoreutils-python-utils``, the EL8/EL9 package
  that ships ``/usr/sbin/semanage``;
* a ``fact(files.FileExists, "/usr/sbin/semanage")`` barrier parks the wave so
  the binary exists before the next request plans;
* ``selinux.permissive_domain`` writes the ``semanage permissive -a init_t``
  exemption that lets the script (and every other SysV unit) run.

One caveat the run shows: the operation's ``PermissiveDomains`` read is the
unprivileged ``semanage permissive -l``, which on these hosts exits 1 with
``ValueError: SELinux policy is not managed or store cannot be accessed``, so the
request cannot see an exemption it already made and plans
``semanage permissive -a`` on every pass. The command itself is a no-op once the
domain is exempt, so the wave is idempotent in effect while reporting a change.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders no templates;
the config file is managed by line-level transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/solr.py

The call-site overrides channel
-------------------------------

``SOLR_OVERRIDES`` lowers the two heap sizes to ``128M``/``256M``, so the
demonstration leaves ``/etc/default/solr.in.sh`` visibly different from what the
install script wrote -- which is what gives the first apply a config change and a
demonstrable ``restart solr`` handler through
the checkpoint. Overrides and the inventory mapping both use the model's bare
field names -- there is no key prefix anywhere -- and the overrides win over
the inventory's ``solr`` role mapping for every host. Everything else stays
default: version ``9.11.0`` from the Apache archive, the ``solr`` user and
group created under workspace ``/root``, installed to ``/opt/solr`` with home
``/var/solr``, started and enabled on port ``8983``, core ``collection1``.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function -- the
role's barriers (the distribution and ``FileExists`` facts, the script and
probe acts, the checkpoint) are all built inside the body -- so ``solr(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep:
on RedHat the ``dnf.packages`` install of the SELinux toolchain is planned, then
the run parks at ``barrier: FileExists -> unknown until run`` because the
``selinux.permissive_domain`` request's own ``PermissiveDomains`` read shells
``semanage`` (see the wave-split caveat above); on Ubuntu the first request is
the composed ``java`` role's ``LinuxDistribution`` barrier. Nothing is applied.
Convergence is what the offline pytest
suite pins: on a rerun against
a converged host the ``FileExists`` gate reads the installer's ``bin/solr`` and
the whole download/extract/script branch is never emitted, the config
transforms are byte-identical fixes, the service is running and enabled, and
the notification set is empty so the restart handler never appears. (The core
probe and create chain ride every pass -- the same ``when:`` the Ansible loop
used -- and an ``act`` never logs a change.)

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave; with this repo's own
``inventory.json``, the ``alpine`` entry is the one skipped host. The upstream
role's ``meta/main.yml`` ships no Alpine support either, so that silence is the
migration's family parity, not a scope cut.

Skipping a wrapper package the host cannot install
--------------------------------------------------

One EL10 condition is not a package the role can install around. Its RedHat
branch starts by ensuring the service wrappers ``install_solr_service.sh``
drives -- ``initscripts-service``/``service`` and ``chkconfig`` -- but an altarch
build ships the ``chkconfig`` RPM with a payload that fails to unpack, so the
dnf transaction aborts with "Transaction failed" before a single Solr request
lands (an issue-#107 class D packaging condition). No read-only probe can see a
broken payload -- the name resolves in the repo and only fails once unpacked --
so ``main`` gates the same way the deploy runs: one elevated
``dnf -y install chkconfig`` action per RedHat host, which ``chkconfig`` alone
needs to reproduce the abort and is the wrapper element every EL release shares
(Ubuntu needs no such package and is always kept). When no RedHat host can supply
it, ``main`` prints a skip and exits 0 without deploying or undoing anything --
the same control-side capability gate the ``docker`` and ``kubernetes`` examples
use on EL10. ``dnf`` is idempotent, so on a host that already has ``chkconfig``
the probe is a no-op that exits 0 and the demo runs unchanged.

Undoing the demo
----------------

This role leaves more behind than most: a ``solr`` account, the tree the
upstream ``install_solr_service.sh`` script builds, the tarball it was given and
its extraction in the workspace, the ``/etc/default`` file the role templates,
and -- on the RedHat hosts -- the ``init_t`` permissive domain this example adds
before the role runs. ``main`` ends by taking all of it back from a ``finally``:
service down and off boot, the config, init script and tarball, the SELinux
exemption, the ``/opt`` symlink and the trees, ``daemon_reload`` now that the SysV
script is gone, then the account. The exemption's removal runs through
``semanage``, so the undo re-ensures ``policycoreutils-python-utils`` before the
act: on a host whose demo crashed before the install landed, the ``Permissive
Domains`` read the op opens with would otherwise exit 127.

Every path comes from :func:`~reemote.roles.solr.solr_plan` run on the same
variables ``main`` resolves -- pure, no fact, no control read -- so the pass
names what the role created rather than guessing at it. Three artifacts stay.
The JDK package the composed :func:`~reemote.roles.java` role installed is the
dependency's, and the ``apache_php_fpm`` precedent is that a demo does not
unmake what it only depended on. ``lsof``, ``acl``, ``sudo`` and ``curl`` are
packages the role only *ensures*, several of them hosts of their own on a normal
system, and removing ``sudo`` would be an outage.
``policycoreutils-python-utils`` stays because the exemption's own removal is
``semanage``, which that package owns.
"""

import asyncio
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
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    server,
    systemd,
    validate_inventory,
)
from reemote.modules import dnf, selinux
from reemote.roles import JavaVars, SolrVars, java, solr
from reemote.roles.solr import TARGET_FAMILIES, solr_plan

#: The EL8/EL9 package that ships ``/usr/sbin/semanage``, which the exemption
#: below needs. EL6/EL7 called it ``policycoreutils-python``.
SEMANAGE_PACKAGE = "policycoreutils-python-utils"

#: The domain systemd runs the generated ``solr.service`` in: the SysV script's
#: ``su - solr -c ...`` is what the stock policy refuses there.
SYSV_DOMAIN = "init_t"


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so the
    two prerequisite requests take the same branch in the plan and the apply
    phase. SELinux is what makes the SysV service unit fail, and only these hosts
    run it.
    """
    return host.family == "RedHat"


# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``xmx``) -- the same names the
# inventory's ``solr`` role mapping uses -- and win over it for every host.
# Lowering the two heaps keeps the demo light on the shared host, and is what
# makes the first apply a visible config change on a host whose ``SOLR_JAVA_MEM``
# line still carries the installer's own defaults -- which gives the checkpoint a
# notified host and the handler a restart to run.
SOLR_OVERRIDES: dict[str, object] = {
    "xms": "128M",
    "xmx": "256M",
}


# The plan the demo ran: the model defaults under the call-site overrides, which
# move only the two heap sizes. ``solr_plan`` gathers no fact and reads no
# controller file, so the pass derives exactly the paths the role used.
_UNDO_VARS = SolrVars(**SOLR_OVERRIDES)
_UNDO_PLAN = solr_plan(_UNDO_VARS)

#: ``install_solr_service.sh``'s SysV script, which is what the ``solr.service``
#: unit systemd generates for it runs. Neither name is a role variable.
INIT_SCRIPT = f"/etc/init.d/{_UNDO_PLAN.service_name}"

# The trees the run built: the versioned install under ``install_dir``, the
# ``var`` home the script made, and the workspace extraction.
SOLR_TREES = (
    f"{_UNDO_PLAN.install_dir}/solr-{_UNDO_VARS.version}",
    _UNDO_PLAN.home,
    _UNDO_PLAN.src_dir,
)

# The plain files: the template's destination, the SysV script, and the tarball
# the ``Download Solr`` task left in the workspace -- ``files.unarchive`` removes
# only its own spool, not what ``files.download_url`` deliberately parked there.
SOLR_FILES = (_UNDO_PLAN.config_file, INIT_SCRIPT, _UNDO_PLAN.tgz_path)


def undo_solr(host: Host) -> Generator[OperationRequest]:
    """Take the whole Solr install back out, in reverse order.

    Service, files, the RedHat exemption, the symlink, the trees, the reload,
    then the account. ``files.link`` with ``force=True`` is the one tool that
    accepts the symlink the script leaves at ``install_path`` -- ``files.directory``
    would call it "not a directory" -- and every request but the reload is
    fact-gated, so a host the demo never reached sends only that reload. Only
    ``host.family`` is read, so the pass is one barrier-free wave.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable solr",
        service=_UNDO_PLAN.service_name,
        running=False,
        enabled=False,
        sudo=True,
    )
    for path in SOLR_FILES:
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            sudo=True,
        )
    if host.family == "RedHat":
        # Ensure the SELinux toolchain is installed before the permissive read
        # below: the demo may have been cut short by the chkconfig capability
        # gate or a plan-time crash, and the ``PermissiveDomains`` fact
        # ``selinux.permissive_domain`` shells is unusable without
        # ``/usr/sbin/semanage``. Idempotent on any host the demo reached.
        yield op(
            dnf.packages,
            name="Ensure the SELinux policy administration tool is available.",
            packages=(SEMANAGE_PACKAGE,),
            sudo=True,
        )
        yield op(
            selinux.permissive_domain,
            name="Drop the init_t permissive domain",
            domain=SYSV_DOMAIN,
            present=False,
            sudo=True,
        )
    yield op(
        files.link,
        name=f"Remove the {_UNDO_PLAN.install_path} link",
        path=_UNDO_PLAN.install_path,
        present=False,
        force=True,
        sudo=True,
    )
    for path in SOLR_TREES:
        yield op(
            files.directory,
            name=f"Remove {path}",
            path=path,
            present=False,
            sudo=True,
        )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after the SysV script goes",
        sudo=True,
    )
    yield op(
        server.user,
        name="Remove the solr service user",
        user=_UNDO_PLAN.user,
        present=False,
        remove_home=True,
        sudo=True,
    )
    yield op(
        server.group,
        name="Remove the solr group",
        group=_UNDO_PLAN.group,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu/RedHat hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_solr)
    print("\n== Undo pass: solr stopped, its files, trees and account removed ==")


#: The Solr service wrapper the role's RedHat branch ensures, of which
#: ``chkconfig`` is the element every EL release shares and the one an EL10
#: altarch build ships with an ununpackable RPM payload. Attempting the install
#: is the only way to see that break -- the name resolves in the repo and fails
#: only when unpacked -- and ``dnf`` is idempotent, so a host that already has
#: it (or installs it cleanly) exits 0 and the demo runs unchanged.
SOLR_WRAPPER_PROBE = "dnf -y install chkconfig"


async def solr_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The ``TARGET_FAMILIES`` entries the Solr role can actually converge on.

    Ubuntu hosts are always kept -- their wrapper is ``init-system-helpers``,
    which installs cleanly. A RedHat host is kept only when
    ``dnf -y install chkconfig`` exits 0; the EL10 altarch build ships a
    ``chkconfig`` RPM whose payload fails to unpack and aborts the transaction
    the role opens with, so its entry is dropped. Returns ``None`` when the
    inventory holds no Ubuntu/RedHat host at all (there is then nothing to gate
    and ``main`` runs its no-op deploy unchanged); otherwise the capable subset
    in inventory order. An empty subset is the blocked case the demo skips.
    Connection handling mirrors :func:`undo_demo`: fresh hosts, one elevated
    ``Shell`` action, every connection closed in the ``finally``.
    """
    supported = [entry for entry in entries if entry.get("family") in TARGET_FAMILIES]
    if not supported:
        return None
    redhat = [entry for entry in supported if entry.get("family") == "RedHat"]
    blocked: set[str] = set()
    if redhat:
        hosts = [Host.from_inventory(entry) for entry in redhat]
        try:
            results = await gather_action(
                hosts, Shell, command=SOLR_WRAPPER_PROBE, sudo=True
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        blocked = {
            name
            for name, result in results.items()
            if result["exit_status"] != 0
        }
    return [entry for entry in supported if entry["host"] not in blocked]


async def main() -> None:
    # Armed once the demo commits to deploying -- after the read-only capability
    # gate below -- and read by the undo finally: while it is still ``None``
    # nothing was installed, so there is nothing to hand back and a clean skip
    # touches no host. ``demo_ok`` distinguishes the two ways the program can
    # fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #107 class D): the Solr service wrapper needs
        # chkconfig, and an EL10 altarch build ships an RPM whose payload fails
        # to unpack, aborting the transaction before any Solr request lands. Skip
        # cleanly when no RedHat host can supply it -- returning before
        # ``inventory`` is armed, so the undo finally touches no host and prints
        # no teardown of a demo that never ran -- and otherwise narrow the demo
        # to the capable hosts (Ubuntu is always kept).
        capable = await solr_capable(entries)
        if capable is not None:
            if not capable:
                print(
                    "\n== Skipped: no RedHat host can install chkconfig -- the EL10"
                    " altarch RPM payload fails to unpack and aborts the transaction"
                    " the Solr service wrapper needs =="
                )
                return
            entries = capable

        # Arm the undo pass now that the demo will really deploy (the capability
        # probe above is the only host IO so far). Resolve the role's variables:
        # the inventory's solr role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        inventory = entries
        vars_set = resolve_vars(SolrVars, "solr", inventory, overrides=SOLR_OVERRIDES)
        # The prerequisite role's variables: the distribution's default OpenJDK,
        # no JAVA_HOME profile. Nothing needs overriding -- Solr only needs a
        # JVM on the target.
        java_vars = resolve_vars(JavaVars, "java", inventory)

        # One per-host generator that embeds both role factories behind the two
        # SELinux prerequisite requests: the Java runtime first (both roles guard
        # on the same two families, so a host neither supports emits nothing),
        # then the role's whole task list and handler, barriers and all. The scope
        # labels put the role in front of each line of the wave tree. A plain
        # (non-async) factory per role, so each is called, not awaited.
        def deploy(host: Host):
            if is_redhat(host):
                yield op(
                    dnf.packages,
                    name="Install the SELinux policy administration tool",
                    packages=(SEMANAGE_PACKAGE,),
                    sudo=True,
                )
                # Wave split: ``selinux.permissive_domain`` below reads the
                # ``PermissiveDomains`` fact -- which shells ``semanage
                # permissive -l`` -- at plan time. On a bare EL host
                # ``/usr/sbin/semanage`` is only shipped by the package installed
                # just above, so without a barrier the dry pass materialises
                # both requests in wave 0 and the fact read exits 127 before
                # anything lands. The ``FileExists`` probe parks the wave until
                # the install has run.
                yield fact(files.FileExists, "/usr/sbin/semanage")
                yield op(
                    selinux.permissive_domain,
                    name="Let the SysV solr service script run",
                    domain=SYSV_DOMAIN,
                    sudo=True,
                )
            yield from scoped("java", java(java_vars))(host)
            yield from scoped("solr", solr(vars_set))(host)

        # Dry preview: one wave deep. The two SELinux requests are planned on the
        # RedHat hosts and skipped on the others, then the composed java role
        # opens with the fact(LinuxDistribution) read its JDK package table
        # dispatches on, so the run parks there -- before Solr's own account
        # requests -- and applies nothing. run_waves owns the hosts
        # it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the semanage package and the init_t exemption, then the JDK
        # package wave, then accounts, the package wave its
        # FileExists gate decides, the fetch/script wave (fresh hosts only), the
        # service and configure wave, the checkpoint-fed restart, the core loop,
        # and the trim tail.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a typoed role-mapping key (RoleVarsError): a non-dotted version, a
        # major below 5, a port out of range. Both are raised while the
        # inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # errors the role raises from its own barrier results: a failing
        # install script, an unreachable core probe, a failed create chain.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded solr keeps a JVM on port 8983 -- and, on RedHat, a
        # permissive ``init_t`` the pass exists to close.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
