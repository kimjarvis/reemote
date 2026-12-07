# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``fluentd`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.fluentd`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``fluentd`` role mapping (``version``, ``package_state``, ``service_name``,
   ``service_state``, ``service_enabled``, ``plugins`` and the three
   ``conf_*`` blocks -- the fields of
   :class:`~reemote.roles.fluentd.FluentdVars`) is bound under the bare field
   names, the call-site ``FLUENTD_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``fluentd(vars_set)`` is the role's whole task list and
   its handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs. The role yields a leading family barrier
   (the Ubuntu ``fact(LinuxDistribution)`` codename read, the RedHat
   ``control(files.fetch_url)`` key fetch), a ``fact(files.FileExists,
   fluent-gem)`` gate after the package, and the ``checkpoint("configure done")``
   that selects the ``restart td-agent`` hosts -- all *inside* the body, not in a
   gather-then-run split. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. The td-agent signing key is fetched *control-side* (the controller
needs egress to ``packages.treasuredata.com``; on Ubuntu the fetch happens inside
``apt.sources_file``'s URL ``signed_by``, on RedHat through the leading
``control(files.fetch_url)``), and the Treasure Data repository brings in the
``td-agent`` package, so the apply pass transfers a package tree on a fresh host.

Installing and running
----------------------

The role renders ``td-agent.conf.j2`` with Jinja2, which reemote does not ship:
install the ``reemote[templates]`` extra (or run inside this repo, whose ``dev``
group declares jinja2). Run it with::

    uv run python examples/roles/fluentd.py

The call-site ``overrides`` channel
-----------------------------------

``FLUENTD_OVERRIDES`` pins the default ``fluent-plugin-elasticsearch`` gem to a
version and adds a second plugin, so the demonstration exercises the whole
``gem.packages`` loop behind the ``fluent-gem`` gate -- not just the package
install and the rendered config. The rendered ``td-agent.conf`` differs from the
packaged default anyway (the role writes the full block set from
``defaults/main.yml``), so the first apply demonstrably writes the file and
demonstrably restarts the service through the checkpoint -> handler wave.
Overrides and the inventory mapping both use the model's bare field names --
there is no key prefix anywhere. Precedence is model defaults < inventory role
mapping < these overrides. Everything ``FLUENTD_OVERRIDES`` carries is uniform
across hosts; the ``version`` that picks the repository channel is not, so it
stays out of it and is resolved per host into the entry's ``roles`` mapping --
the documented home for per-host variation. Apart from ``version``, everything
else stays at upstream's ``defaults/main.yml``: the td-agent package and
service, started and enabled at boot.

Treasure Data does not publish the same td-agent channel for every release, and
the role's package name never varies, so the example chooses the channel from
what the vendor actually serves (measured against ``packages.treasuredata.com``
in December 2026):

* Ubuntu 20.04/22.04/24.04 (focal, jammy, noble) use channel ``5``, the only one
  with a noble ``Release`` file -- the v3 default and v4 404 on
  ``dists/noble/Release``, so the unmodified role fails ``apt-get update``
  (exit 100) on a 24.04 host exactly as the Ansible role does.
* Enterprise Linux 9 uses channel ``4``, whose ``redhat/9`` tree ships
  ``td-agent`` (4.3.2 up to 4.5.2) together with the
  ``/opt/td-agent/bin/fluent-gem`` executable
  :func:`~reemote.roles.fluentd.fluent_gem_executable` derives for a version 4
  install. Channel ``5`` does serve ``redhat/9``, but it publishes
  ``fluent-package``/``fluent-release`` and no ``td-agent`` -- and nothing
  provides that name, so the example's v5 pin could install nothing.
* Ubuntu 26.04 (resolute) and Enterprise Linux 10 have **no** channel: their
  candidate trees 404 at versions 3, 4 and 5 alike. Those hosts are left out of
  the run with a printed reason rather than driven into a role whose only
  package is unobtainable.

``host.family`` cannot express the last two, because it reads the same
``"RedHat"`` on EL9 and EL10, so the split needs a
``server.LinuxDistribution`` read; the example gathers it once, control-side,
before building any deploy.

The stream and the ``fluent-gem`` gate
--------------------------------------

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``fluentd(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep,
and on this role the family's *leading* barrier is that first wave: Ubuntu stops
at ``barrier: LinuxDistribution -> unknown until run``, RedHat at
``barrier: fetch_url -> unknown until run``. Because the repository URL (Ubuntu)
and the ``dnf.key`` stream (RedHat) are built from that read, the setup wave the
barrier feeds is deliberately not faked -- nothing is applied and nothing beyond
the barrier is planned.

The real apply runs four waves on either family: the family's read closes wave
0; the dependency/key/repository and the ``td-agent`` package run in wave 1,
which the ``fact(files.FileExists, fluent-gem)`` barrier closes; the rendered
config, its metadata companion, the per-plugin ``gem.packages`` requests and the
started/enabled service run in wave 2 up to ``checkpoint("configure done")``; and
the ``restart td-agent`` handler is wave 3 on the notified hosts. That barrier is
the role's live-safety gate: a ``dry``/plan pass materializes *every* request of
a wave -- running each ``gem.packages`` ``fluent-gem list`` probe -- before
applying any of them, so without it the probe would hit ``command not found`` on
a host that does not yet have td-agent installed. td-agent ships the binary, so a
healthy first install reads ``yes`` and the config/plugin/service tail runs in the
same invocation; if a prior invocation's package install has not landed yet, the
tail simply defers to the next run rather than crashing (the ``ruby`` role's
``GEM_BIN`` barrier, the live double-run converges).

Convergence is what the offline pytest suite pins: on a rerun against a converged
host every request reports no change -- the dependencies and package are
installed, the key and repository line are in place (so the change-gated
``apt-get update`` never re-runs), the config is byte-identical with root:root
``0644`` metadata, each gem is present at its requested version, the service is
running and enabled -- the notification set is empty, the handler wave never
appears, and the stream is three waves rather than four.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host (there is no
Alpine branch in the Ansible role) returns before its first ``yield`` and appears
in no wave. A supported-family host whose release has no published channel is
dropped before the deploy is built, so it appears in no wave either -- and,
having never been handed to the role, in no removal wave (see the gate note
under "Sharing the demo host").

Sharing the demo host
---------------------

The ``ubuntu`` demo host has Fluentd's forward input listening on TCP ``24224``
once ``td-agent`` starts. The program does not leave it there: like the apache
example's restore pass, ``main`` ends with an undo pass in a ``finally``, so a
failed or interrupted run tears the demo down too. The pass is a plain ``run``
over the same inventory, not the role -- the role converges toward
``package_state="present"``, so handing the machine back needs the removal
direction of the very operations the role used:
``systemd.service`` down-and-disables ``td-agent``; the family's repository
artifact goes back (Ubuntu one ``apt.sources_file`` with ``present=False``,
which takes the ``td-agent.sources`` file *and* the ``td-agent.asc`` keyring
its URL ``signed_by`` installed, RedHat ``dnf.repo`` plus
``dnf.key(keyid=TD_KEY_ID)``); the package is removed with the family's own
manager (``purge=True`` on apt, so the config dir's package payload goes too);
and one ``files.file`` request names ``CONFIG_PATH`` for the case the
package-side removal leaves it behind. Every request is fact-gated, so an
unsupported family, an already-clean host or a re-run plans nothing -- Alpine
hosts simply receive no requests. Two residues stay, both measured on an EL9 host
after a full run and undo: the gems the plugin loop installs land under
``/opt/td-agent/lib`` and belong to no RPM, so ``dnf remove td-agent`` takes the
package's own files and leaves that tree, and because the role overwrote the
packaged config, the removal renames it to ``td-agent.conf.rpmsave`` beside the
``CONFIG_PATH`` the request names. Neither is what the demo is demonstrating, and
the last request deliberately removes the file the role wrote rather than the
whole directory.

The pass runs over the hosts the channel gate let through, not over the raw
inventory: ``main`` arms the inventory the ``finally`` below reads only once
:func:`select_lanes` has returned, so a release with no td-agent channel is
never handed a teardown of a demo that did not run.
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
    apt,
    dnf,
    files,
    gather_fact,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import FluentdVars, fluentd
from reemote.roles.fluentd import (
    APT_REPO_NAME,
    CONFIG_PATH,
    KEY_URL,
    TD_KEY_ID,
    YUM_SECTION,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``plugins``) -- the same names the
# inventory's ``fluentd`` role mapping uses -- and win over it for every host.
# Pinning the default plugin and adding a second one drives two ``gem.packages``
# requests through the ``fluent-gem`` gate (one with a version pin, which
# ``gem.packages`` spells ``fluent-plugin-systemd:<version>``), so the
# demonstration covers the plugin loop and not just the package/config install.
# ``version`` is deliberately absent: no single channel serves both Ubuntu's
# modern releases and Enterprise Linux, so :func:`select_lanes` resolves it per
# host into the inventory entry's ``roles`` mapping, which ``overrides`` would
# shadow. ``resolve_vars`` validates each mapping into a frozen ``Plugin``, so
# the tuple stays hashable through the deploy body.
FLUENTD_OVERRIDES = {
    "plugins": [
        {"name": "fluent-plugin-elasticsearch", "version": "5.4.3"},
        {"name": "fluent-plugin-systemd"},
    ],
}

# The two families the role acts on; the undo pass filters on the same
# inventory key the role's own family guard reads.
FAMILIES = ("Ubuntu", "RedHat")

# The td-agent major channel each family installs, measured against the trees
# Treasure Data publishes. ``version`` keys both the repository URL and the
# ``fluent-gem`` path, and the role's package name is always ``td-agent``, so a
# channel that does not carry that name is a hard failure rather than merely a
# newer build: channel 5's ``redhat/9`` tree ships ``fluent-package`` and
# ``fluent-release`` only, while channel 4 carries ``td-agent`` 4.3.2 to 4.5.2.
UBUNTU_VERSION = 5
REDHAT_VERSION = 4

# The Ubuntu codenames channel 5 publishes a ``dists/<codename>/Release`` for.
# Ubuntu 26.04 (resolute) 404s at channels 3, 4 and 5 alike, so such a host has
# no td-agent repository to add and no older channel to fall back on either.
UBUNTU_CHANNELS = ("focal", "jammy", "noble")

# The highest Enterprise Linux major with a ``redhat/<major>`` tree at any
# channel. EL10 404s on both ``redhat/10`` and ``redhat/10.1`` for every channel,
# and no ``td-agent`` sits in the base or EPEL repositories to install instead.
REDHAT_MAX_MAJOR = 9


def td_channel(family: str, info: dict[str, Any]) -> int | None:
    """The td-agent channel a host's distribution can install, or ``None``.

    ``info`` is that host's ``server.LinuxDistribution`` read. On Ubuntu the
    release codename decides it -- the apt URL is keyed by codename, exactly the
    value the role's own
    :func:`~reemote.roles.fluentd.distribution_parts` needs -- and on Enterprise
    Linux only ``major`` separates the EL9 host that has a channel from the EL10
    host that has none. ``None``, including for a read whose major version is
    missing or unparseable, means the host is skipped rather than run into an
    install that cannot resolve.
    """
    if family == "Ubuntu":
        codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
        return UBUNTU_VERSION if codename in UBUNTU_CHANNELS else None
    try:
        major = int(info.get("major"))
    except (TypeError, ValueError):
        return None
    return REDHAT_VERSION if major <= REDHAT_MAX_MAJOR else None


async def select_lanes(
    entries: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """Split the inventory into channel-resolved entries and hosts to skip.

    Returns ``(runnable, skipped)``. ``runnable`` holds copies of the entries the
    role can serve, each carrying its td-agent channel in the nested ``roles``
    mapping ``resolve_vars`` binds from, which lets one vars set cover both
    families. ``skipped`` pairs each dropped host's name with the release it was
    read on, for the banner ``main`` prints. Entries of an unsupported family are
    neither runnable nor skipped -- the role's own family guard ignores them, so
    they are never contacted. The hosts this read builds are closed here: the
    deploy runs its own passes afterwards, and a pre-run fact read must not
    leave an idle SSH session behind.
    """
    target = [entry for entry in entries if entry.get("family") in FAMILIES]
    hosts = [Host.from_inventory(entry) for entry in target]
    try:
        distros = await gather_fact(hosts, server.LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    runnable: list[dict[str, Any]] = []
    skipped: list[tuple[str, str]] = []
    for entry in target:
        info = distros.get(entry["host"]) or {}
        version = td_channel(entry["family"], info)
        if version is None:
            name = info.get("name") or entry["family"]
            major = info.get("major")
            skipped.append((entry["host"], f"{name} {major}" if major else name))
            continue
        roles = dict(entry.get("roles") or {})
        roles["fluentd"] = {**(roles.get("fluentd") or {}), "version": version}
        runnable.append({**entry, "roles": roles})
    return runnable, skipped


def undo_fluentd(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back, in removal order.

    Service down before the package goes (the unit file must exist for
    ``systemctl disable --now``), the family's repository artifacts next so no
    later transaction re-reads a dead channel, then the package itself and a
    belt-and-braces ``files.file`` for the rendered config. The branches read
    only ``host.family`` -- static inventory data -- so the deploy is as
    deterministic as the role's own body, and every request is fact-gated:
    a host the demo never touched plans nothing.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable td-agent",
        service="td-agent",
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        # present=False on a URL-signed sources_file removes the .sources
        # file and the keyring the URL installed beside it.
        yield op(
            apt.sources_file,
            name="Remove the td-agent repository",
            filename=APT_REPO_NAME,
            signed_by=KEY_URL,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove td-agent",
            packages=("td-agent",),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the td-agent repository",
            src=YUM_SECTION,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the td-agent GPG key",
            keyid=TD_KEY_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove td-agent",
            packages=("td-agent",),
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {CONFIG_PATH}",
        path=CONFIG_PATH,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_fluentd)
    print("\n== Undo pass: td-agent, repository, key and config removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below: while it is still ``None`` no host was contacted, so there
    # is nothing to hand back. ``demo_ok`` distinguishes the two ways the
    # program can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # The channel gate runs before the inventory is armed for the undo
        # finally below: a release with no published td-agent channel is dropped
        # from the run, so it must not be handed a teardown either. The read
        # costs one SSH session per supported-family host, closed inside
        # select_lanes.
        runnable, skipped = await select_lanes(entries)
        if skipped:
            print("\n== Skipped: no td-agent channel published for this release ==")
            for host_name, release in skipped:
                print(f"{host_name}: {release}")
        if not runnable:
            print("\n== No host has a published td-agent channel, nothing to run ==")
            return
        inventory = runnable

        # Resolve the role's variables before any host is contacted: the
        # inventory's fluentd role mapping -- annotated with each host's channel
        # by the gate above -- overlaid with the call-site overrides. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(
            FluentdVars, "fluentd", inventory, overrides=FLUENTD_OVERRIDES
        )
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = fluentd(vars_set)

        # Dry preview: one wave deep. The family's leading barrier is that wave,
        # so the run parks on it -- LinuxDistribution on Ubuntu, the key fetch on
        # RedHat -- reading nothing and applying nothing. The setup/config waves
        # it feeds are deliberately not faked. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the leading barrier) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH -- the family read, then dependencies/key/repo/package gated by the
        # fluent-gem existence barrier, then the config/plugins/service tail up to
        # the checkpoint, then the restart handler on the hosts whose config
        # actually changed.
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
        # A rejected role variable (pydantic's ValidationError, or a
        # RoleVarsError for an unknown key in the fluentd mapping, is a
        # ValueError), or the body's own hard error: an Ubuntu host whose facts
        # carry no distribution id or release codename raises before the
        # repository request is built. An ImportError here would mean the
        # reemote[templates] extra is missing -- the config render happens when
        # the first wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a refused
        # ``apt-get install td-agent``, a failed ``fluent-gem install`` of a
        # plugin, or a key/rpm operation that could not run. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # host is parked mid-install with a dead treasuredata channel that
        # poisons every later dnf transaction. Broad ``Exception`` catching,
        # ``demo_ok``-gated re-raise: same contract as the apache example's
        # restore finally -- a stranded install on an otherwise clean run must
        # fail the program, a teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
