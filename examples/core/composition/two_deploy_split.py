# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: splitting a fact-dependent deploy into two deterministic deploys.

This is a *usage* example, not part of the library. It demonstrates the
 sanctioned workaround for a task the ``run()`` determinism rule otherwise
forbids: "install nginx, then configure it only if the install actually put it
on the box". Written as ONE deploy under ``run()``, that branch is illegal --
the generator runs twice (prepare against pre-deployment state, apply against
live state), so a body branching on ``dnf.DnfPackages`` after a ``dnf.packages``
install yields a different request sequence per phase and ``run_apply`` raises
``DeterminismError``. On the ``run_waves`` barrier path the very same branch is
the point of the model, not a violation -- see the closing paragraph below.

The fix is to move the mutable-fact read OUT of the generator and into the
gap between two complete prepare/apply cycles:

1. ``install_nginx`` -- a branch-free deploy that only installs the package.
   Both phases trivially yield the same single request.
2. A fact SNAPSHOT taken between the runs: ``gather_fact`` fans the
   installed-package read out across the hosts and returns a
   ``{host.name: list[entry]}`` mapping of the real POST-install state. The
   apply-phase join of run 1 is the barrier: every host has finished installing
   before any host's snapshot is read.
3. ``build_configure_nginx(installed)`` -- a factory closing over that
   frozen mapping, returning the second deploy. Its ``if`` consults the
   snapshot, never a live fact, so the generator is a pure function of
   static input: prepare and apply resolve the branch identically and the
   determinism guard holds. The second run's ``dry=True`` plan is therefore
   an honest preview computed against the state run 1 actually left behind.

The trade-off: the snapshot is frozen. If something external uninstalled
nginx between the snapshot and run 2, the second deploy would not re-plan --
the same no-mid-run-replanning guarantee the determinism rule always makes,
now with the boundary at a point the script controls.

The configure step stages the config with ``files.put`` to ``/tmp``:
transfers ride the connection's scp channel as the login user and are never
elevated, so writing into root-owned ``/etc/nginx`` would be a follow-up
elevated shell operation (out of scope here). The put source is a
module-level ``io.StringIO`` -- one stable identity across both phases, as
``OperationRequest`` compares a stream by identity -- and its
sha1-based idempotence means re-running the whole script transfers nothing
once the staged content matches.

``run`` closes the hosts it owns, but ``aclose`` only resets the cached
connection and ``connect`` is lazy, so ``gather_fact`` on the returned hosts
transparently re-opens them; the script closes them again afterwards. Run 2
builds fresh hosts from the same inventory via the default factory.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``), validated up front with ``validate_inventory``, and every
host in it takes part.
Two things have to be dispatched per family for that to work, and the snapshot is
the interesting one. ``gather_fact`` takes a single fact for its whole host list --
one escalation spelling, one reader -- so the hosts are grouped by ``host.family``
and read group by group: ``apt.AptPackages`` on Ubuntu, ``dnf.DnfPackages`` on
RedHat, ``apk.ApkInstalledPackages`` on Alpine. All three return a list of typed
entries rather than bare names, so each group's value is normalized through
:func:`package_names` into a sorted name tuple before the two deploys share it --
otherwise the ``"nginx" in ...`` test below would never match anything. The
``when=is_supported`` guard now states the families the script knows instead of
naming one: it keeps the install (and, as a host-list filter, the snapshot) off a
host whose family has no entry in those tables.

On the barrier path (``run_waves``) this scenario is one stream, not two runs:
the package read becomes ``yield fact(dnf.DnfPackages, ...)`` and the
configure branch moves inside the generator, which ``run_waves`` permits
precisely because it pulls each body once -- there is no second pass to
flatten differently. ``examples/core/waves/barrier_fact.py`` is that
form, in a third of the machinery. This script keeps the two-``run()`` split
for what the barrier path cannot give here: a whole-deploy ``dry=True`` preview
of the configure step. The real trade-off is freshness against previewability --
a mid-stream barrier reads live state but marks everything past it ``unknown
until run``, while this frozen snapshot is stale yet fully previewable. Both
idioms are legitimate; the two-phase rule is a ``run()`` rule, not an
absolute one.

Everything the deploys write is this example's own payload, so a cleanup pass
in a ``finally`` undoes it, in the reverse of the deploy order: the unit the
install started goes down and loses its boot assignment at the init system
the host actually runs -- the Debian/Ubuntu deb's postinst starts nginx and
binds port 80, so that stop is a real change there and a fact-gated no-op
where nothing runs -- the staged ``/tmp`` file is deleted (the transfer and
the removal both ride the login user's own permissions, no elevation), and
the packages are handed back last -- dependencies named, because removing
the metapackage alone leaves the daemon installed. ``--check`` stops after
run 1's dry plan: the snapshot and deploy 2's branch presuppose the install
having run, so there is nothing honest to preview past it.

Run it with::

    uv run python examples/core/composition/two_deploy_split.py --inventory inventory.json
"""

import argparse
import asyncio
import io
import json
import sys
from collections.abc import Callable, Generator, Iterable, Mapping
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser for this example's inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser

# The package manager per OS family, selected from the host's static
# ``family``: a host is never addressed by a manager it does not have.
PACKAGE_MODULES = {"Ubuntu": apt.packages, "RedHat": dnf.packages, "Alpine": apk.packages}

# The installed-package fact per OS family, for the snapshot between the two
# runs. Every one of them reads a manager the host actually has -- there is no
# portable "what is installed" fact that works across all three.
PACKAGE_FACTS = {
    "Ubuntu": apt.AptPackages,
    "RedHat": dnf.DnfPackages,
    "Alpine": apk.ApkInstalledPackages,
}

# The escalation tool per OS family: a stock Alpine image ships no ``sudo`` at
# all -- only a passwordless ``doas``.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The config payload, created once on the control machine: a stream, never a
# local path. The same object is passed to put in every phase, so the prepare
# and apply request sequences compare equal.
NGINX_CONF = io.StringIO(
    "# Managed by reemote -- staged by the two-deploy split example.\n"
    "worker_processes auto;\n"
)

# Staging destination under /tmp: the unprivileged scp transfer can write it
# as the login user. Moving it into /etc/nginx would need an elevated op.
STAGED_CONF = "/tmp/nginx.conf"

# What each family's nginx transaction actually leaves installed, metapackage
# and dependencies named -- the *removal* set the cleanup hands back. A name
# that is not installed is simply not in the removal set the fact gate
# produces.
WEB_REMOVAL_PACKAGES = {
    "Ubuntu": ("nginx", "nginx-core", "nginx-common"),
    "RedHat": ("nginx", "nginx-core", "nginx-filesystem"),
    "Alpine": ("nginx", "nginx-openrc"),
}

#: The families this example knows how to install, read and snapshot; every host
#: in the demo inventory is one of them.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameter for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs a family this deploy was written for.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. It guards the
    install request and, because ``gather_fact`` takes no ``when`` parameter,
    doubles as the host-list filter for the snapshot.
    """
    return host.family in SUPPORTED_FAMILIES


def package_names(entries: Iterable[Mapping[str, object]]) -> tuple[str, ...]:
    """Normalize one family's installed-package fact to a sorted name tuple.

    All three facts return typed entries (``{"name": ..., "versions": [...]}``
    or ``{"name": ..., "version": ...}``), never bare names, so the snapshot
    keeps its shape across families by pulling the one key they share.
    """
    return tuple(sorted(str(entry["name"]) for entry in entries))


def install_nginx(host: Host) -> Generator[OperationRequest]:
    """Deploy 1: install only, branch-free, so both phases yield one request."""
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nginx",
        packages=("nginx",),
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def build_configure_nginx(
    installed: dict[str, tuple[str, ...]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy 2 factory: close over the frozen post-install fact snapshot.

    The returned generator branches on ``installed.get(host.name, ())`` -- an
    ordinary dict lookup on a snapshot taken BEFORE this deploy's prepare
    phase -- so both phases resolve the branch identically. Reading the live
    package fact here instead would re-introduce the phase-dependent branch and
    trip the determinism guard. The snapshot covers the supported hosts -- the
    gather was filtered by :func:`is_supported` -- so the lookup defaults to
    empty for any other host, whose request is skipped by the same guard.
    """

    def configure_nginx(host: Host) -> Generator[OperationRequest]:
        if "nginx" in installed.get(host.name, ()):
            yield op(
                files.put,
                name="Stage nginx.conf",
                src=NGINX_CONF,
                dest=STAGED_CONF,
                when=is_supported,
            )

    return configure_nginx


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Self-undo deploy: stop the unit, drop the staged file, hand back the packages.

    In the reverse of the deploy order. The stop comes first because the
    Debian/Ubuntu deb's postinst starts nginx and binds port 80 -- a real
    change there, and a fact-gated no-op on a host where nothing runs (the
    rpm and apk leave the unit inactive and disabled). The staged ``/tmp``
    file belongs to the login user -- the scp transfer was deliberately
    unprivileged -- so its removal elevates nowhere, on any family. The
    packages go last, dependencies named, because removing the metapackage
    alone leaves the daemon installed. The defaults on the lookups keep an
    unsupported family's kwargs evaluable; its requests are skipped by the
    guard either way.
    """
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Stop and disable nginx",
            service="nginx",
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    else:
        yield op(
            systemd.service,
            name="Stop and disable nginx",
            service="nginx",
            running=False,
            enabled=False,
            **privilege_kwargs(host.family),
            when=is_supported,
        )
    yield op(
        files.file,
        name=f"Remove {STAGED_CONF}",
        path=STAGED_CONF,
        present=False,
        when=is_supported,
    )
    removal = WEB_REMOVAL_PACKAGES.get(host.family, ())
    yield op(
        PACKAGE_MODULES.get(host.family, apk.packages),
        name="Remove nginx",
        packages=removal,
        present=False,
        purge=host.family == "Ubuntu",
        **privilege_kwargs(host.family),
        when=is_supported,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Dry plan for the install. --check stops here: the snapshot and
        # deploy 2's branch presuppose the install having run, so there is
        # nothing honest to preview past this point.
        plans, _, _hosts = await run(inventory, install_nginx, dry=True)
        print("\n== Deploy 1 plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Run 1: prepare + apply the install. Its apply-phase join is the
            # barrier guaranteeing every host finished before the snapshot below.
            # The when=is_supported guard skips the install on an unknown family.
            plans, report, hosts = await run(inventory, install_nginx)
            print("\n== Deploy 1: install nginx ==")
            print(format_plan(plans))
            assert report is not None
            print(format_log(report))

            # The snapshot: one concurrent read of the real post-install state per
            # family, keyed by host name. A gather carries one fact -- and one
            # escalation spelling -- for its whole host list, so the hosts are
            # grouped by family first and read group by group. gather_fact has no
            # ``when`` parameter, so is_supported filters the host list before the
            # fan-out: each fact would fail on a host whose manager it is not.
            # run closed these hosts, but connect is lazy, so gather_fact re-opens
            # the eligible ones; close them all again when done.
            installed: dict[str, tuple[str, ...]] = {}
            eligible = [host for host in hosts if is_supported(host)]
            skipped = [host.name for host in hosts if not is_supported(host)]
            if skipped:
                print(
                    "\n== Skipped (when guard is_supported): "
                    + ", ".join(skipped)
                    + " =="
                )
            groups: dict[str, list[Host]] = {}
            for host in eligible:
                groups.setdefault(host.family, []).append(host)
            try:
                for family, group in groups.items():
                    snapshot = await gather_fact(group, PACKAGE_FACTS[family])
                    for name, entries in snapshot.items():
                        installed[name] = package_names(entries)
            finally:
                for host in hosts:
                    await host.aclose()
            print("\n== Post-install snapshot (installed packages) ==")
            for name, packages in sorted(installed.items()):
                print(f"{name}: nginx {'installed' if 'nginx' in packages else 'ABSENT'}")

            # Build deploy 2 ONCE, before either of its phases: both the dry run
            # and the real run use the very same callable closing over the same
            # frozen mapping -- determinism by construction, as in
            # composed_environments.
            configure = build_configure_nginx(installed)

            # --dry for deploy 2: the plan is honest because the branch consults
            # the post-install snapshot, not pre-deployment state.
            plans, _, _hosts = await run(inventory, configure, dry=True)
            print("\n== Deploy 2 plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run 2: configure the hosts whose snapshot shows nginx present.
            plans, report, _hosts = await run(inventory, configure)
            print("\n== Deploy 2 run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Self-undo: the demo's nginx and its staged file come down whether
            # the deploys above succeeded or not. A cleanup failure must not
            # mask the main failure, but a cleanup failure after a successful
            # run still exits non-zero.
            print("\n== Cleaning up: nginx stopped and removed ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
