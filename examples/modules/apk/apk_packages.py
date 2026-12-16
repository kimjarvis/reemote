# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install packages by name with version-pin idempotence.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines.

The example assumes the module's supporting software is already provisioned with
``provision_apk.py --inventory inventory.json --present True``; it does not provision
it itself. ``apk`` ships with Alpine, so that prerequisite is an explicit no-op.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apk.packages`` installs (or with ``present=False`` removes) packages by
name -- here two small CLI utilities, the kind of baseline tooling a deploy
ensures on every Alpine machine. It reads the installed versions through the
``ApkInstalledPackages`` fact and installs only what is missing with ``apk add``, so
re-running is a no-op. A name can be pinned as ``<pkg>=<version>``: a pin
counts as present when an installed version satisfies it -- verbatim for a
literal pin (the baseline's ``ensure_packages`` version match), or by
``fnmatch`` for a wildcard pin such as ``curl=8*``, so "any 8.x" converges
on the second pass instead of reinstalling every run (issue #81, mirroring
``apt.packages``' #41 and ``dnf.packages``' #80). apk's own CLI has no glob
syntax, so such a pin is emitted in apk's prefix grammar -- ``apk add
'curl~8'`` -- while the request keeps the ``<pkg>=<version>`` spelling. (A
wildcard whose prefix ends in punctuation, such as ``curl=8.*`` rendering
``curl~8.``, is rejected by apk-tools 3 as an invalid world dependency, hence
the prefix-shaped ``=8*`` spelling.) ``latest=True`` would additionally upgrade
each requested installed, unpinned name with ``apk upgrade <names>`` (the
baseline's legacy blind upgrade of the requested names; a wildcard pin is still
a pin, so it stays out of that set). apk never prompts,
so the commands carry no ``-y`` flag -- unlike
the apt and dnf examples. Where the baseline's ``apk.packages`` also takes
``update`` and ``upgrade`` options that prefix the operation with a
whole-system ``apk update`` / ``apk upgrade``, reemote drops
both from this operation -- use the standalone ``apk.update`` and
``apk.upgrade`` operations instead -- so those keywords are absorbed with
no effect here.

The requests exercise every input form and branch of the operation: a
``packages=None`` request (no packages requested, so no command is planned);
the baseline tuple; a bare string naming one package; a literal pin on
``busybox`` at the version the host already has (a no-op); a wildcard pin on
``curl`` together with ``no_cache=True`` and ``no_scripts=True`` (which add
``--no-cache`` and ``--no-scripts``, bypassing the package cache and skipping
post-install triggers and scriptlets, on the install path and the ``latest``
upgrade path alike), yielded only when ``curl`` was absent from the pre-run
snapshot so an already-installed ``curl`` is never upgraded; ``latest=True``
over the baseline packages the example installed; and the removal direction
with ``present=False``.

The script yields the *same* baseline install request twice to show
idempotence across the two phases: the prepare phase plans both as changes
(nothing is installed yet, so both compare against the same pre-deployment
state), while the apply phase installs on the first and reports the second
as a no-op, because the fresh per-step fact cache now sees the packages the
first step installed. The wildcard pin, the ``latest`` upgrade and the
removal requests follow the same pattern: the first runs and its repeat is a
no-op against the fresh fact cache. A read-only ``ApkInstalledPackages``
snapshot taken before the run tells the example which packages it installed
itself, so the deploy's removals and the cleanup run in a ``finally`` remove
only those packages -- anything that was already installed stays in place,
and the wildcard pin on ``curl`` is skipped if ``curl`` was already present.
The deploy is therefore self-restoring, and the ``finally`` cleanup is a
safety net if the deploy fails partway.

Installing packages writes to the root-owned apk database, so the requests
are flagged ``doas=True`` and the driver elevates their commands. ``doas``
rather than ``sudo`` because the Alpine host has no ``sudo`` installed at
all -- ``sudo apk add`` would die with ``sh: sudo: not found`` (exit 127)
before reaching ``apk``. ``doas`` is passwordless here: reemote always runs
``doas -n``, which fails rather than prompts, so the host must grant the
login user a ``permit nopass`` rule in ``/etc/doas.conf`` (see
``examples/demonstrations/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``. No target user is named, so the command
sent is a bare ``doas -n apk add ...`` (doas already targets root, so there
is no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``doas``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host keeps the
identical request schedule (no ``if`` in the deploy body) and each request still
consumes its lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``ApkInstalledPackages`` fact behind it -- is materialized at all, which is exactly why
a package manager's operations must be guarded rather than run blind on a host without
``apk``. The shared ``inventory.json`` holds Alpine hosts alongside hosts in other
families, so the run visibly installs and removes on the Alpine hosts and skips every
other one. ``--check`` (``-c``) stops after the dry plan without touching any host.

Guarding per request is the operation-side counterpart of what the read-only
fact example ``apk_apk_packages.py`` does for a gather: ``gather_fact`` takes
no ``when`` parameter, so there the predicate filters the host list before
the fan-out, while a deploy request carries the guard itself and the driver
skips it per host.

Run it with::

    uv run python examples/modules/apk/apk_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkInstalledPackages,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The apk provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apk`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apk import inventory_parser

# The packages to ensure, as a tuple -- OperationRequest kwargs must stay
# hashable. Shared by both baseline requests below so they carry identical
# operation kwargs (only the log ``name`` differs).
BASELINE_PACKAGES = ("htop", "tree")

# Every package this example may install, so the removal requests and the
# finally cleanup can take back exactly what was not installed before the run.
EXAMPLE_PACKAGES = ("htop", "tree", "curl")

# A wildcard pin, matched by fnmatch against installed versions and rendered
# as apk's prefix constraint ``curl~8`` on the wire. The literal prefix has no
# trailing dot: apk-tools 3 rejects a prefix ending in punctuation.
WILDCARD_PIN_PACKAGE = "curl=8*"


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apk itself is the reason for the guard: on a
    non-Alpine host every request below would fail on a missing ``apk``
    binary, so the driver skips them all instead.
    """
    return host.family == "Alpine"


async def _read_installed(
    inventory: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """One unprivileged ``ApkInstalledPackages`` pass over the Alpine hosts only.

    ``gather_fact`` has no ``when`` parameter, so the predicate filters the
    materialized hosts before the fan-out -- a skipped host is never connected,
    exactly as a skipped request is never materialized. Every connection opened
    here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        alpine_hosts = [host for host in hosts if is_alpine(host)]
        return await gather_fact(alpine_hosts, ApkInstalledPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def make_deploy(
    snapshot: dict[str, tuple[frozenset[str], str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: install, pin, upgrade and remove -- closing over *snapshot*.

    *snapshot* maps each Alpine host name to the set of package names installed
    before the run and the host's installed ``busybox`` version (the literal pin
    target). The returned generator looks the host up in that plain mapping, so
    both phases schedule identically and a package that was already installed is
    never upgraded or removed by the example.
    """

    def install_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled, busybox_version = snapshot.get(
            host.name, (frozenset(), "0.0.0-r0")
        )
        yield op(
            apk.packages,
            name="Request no packages (no-op)",
            packages=None,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.packages,
            name="Install baseline packages",
            packages=BASELINE_PACKAGES,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.packages,
            name="Re-install baseline packages (no-op)",
            packages=BASELINE_PACKAGES,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.packages,
            name="Install one package by bare name (no-op after baseline)",
            packages="htop",
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.packages,
            name="Pin busybox to its installed version (no-op)",
            packages=(f"busybox={busybox_version}",),
            doas=True,
            when=is_alpine,
        )
        if "curl" not in preinstalled:
            yield op(
                apk.packages,
                name="Install with a wildcard pin and modifiers",
                packages=(WILDCARD_PIN_PACKAGE,),
                no_cache=True,
                no_scripts=True,
                doas=True,
                when=is_alpine,
            )
            yield op(
                apk.packages,
                name="Re-apply the wildcard pin (no-op)",
                packages=(WILDCARD_PIN_PACKAGE,),
                no_cache=True,
                no_scripts=True,
                doas=True,
                when=is_alpine,
            )
        to_upgrade = tuple(pkg for pkg in BASELINE_PACKAGES if pkg not in preinstalled)
        if to_upgrade:
            yield op(
                apk.packages,
                name="Upgrade the installed baseline packages (latest)",
                packages=to_upgrade,
                latest=True,
                no_cache=True,
                no_scripts=True,
                doas=True,
                when=is_alpine,
            )
        to_remove = tuple(pkg for pkg in EXAMPLE_PACKAGES if pkg not in preinstalled)
        if to_remove:
            yield op(
                apk.packages,
                name="Remove the packages this example installed",
                packages=to_remove,
                present=False,
                doas=True,
                when=is_alpine,
            )
            yield op(
                apk.packages,
                name="Re-remove the example packages (no-op)",
                packages=to_remove,
                present=False,
                doas=True,
                when=is_alpine,
            )

    return install_packages


def build_cleanup(
    snapshot: dict[str, tuple[frozenset[str], str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove the packages this example installed as a safety net.

    The deploy already removes them at the end; repeating the removal in a
    ``finally`` guarantees a partial deploy leaves nothing behind. Only names
    that were absent from the pre-run *snapshot* are removed, so a package the
    host already had is left untouched.
    """

    def cleanup_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled, _busybox_version = snapshot.get(
            host.name, (frozenset(), "0.0.0-r0")
        )
        to_remove = tuple(pkg for pkg in EXAMPLE_PACKAGES if pkg not in preinstalled)
        if not to_remove:
            return
        yield op(
            apk.packages,
            name="Remove the packages this example installed",
            packages=to_remove,
            present=False,
            doas=True,
            when=is_alpine,
        )

    return cleanup_packages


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

        # The snapshot, taken before anything is written: which packages were
        # already installed decides what the example upgrades and removes.
        installed = await _read_installed(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in installed
        )
        if skipped:
            print("== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not installed:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return
        snapshot: dict[str, tuple[frozenset[str], str]] = {}
        for name, entries in installed.items():
            versions_by_name: dict[str, list[str]] = {}
            for entry in entries:
                versions_by_name.setdefault(entry["name"], []).append(entry["version"])
            busybox_version = versions_by_name.get("busybox", ["0.0.0-r0"])[-1]
            snapshot[name] = (frozenset(versions_by_name), busybox_version)

        # Build both deploys ONCE, before either phase of either run: each closes
        # over the same frozen snapshot, so the two phases agree by construction.
        deploy = make_deploy(snapshot)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the example packages whatever happened above -- the shared
            # hosts must come back as the sweep found them. A cleanup failure
            # must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up ==")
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
