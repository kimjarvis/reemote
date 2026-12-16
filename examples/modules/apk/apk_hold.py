# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hold packages back from upgrades, then release the holds.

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

``apk.hold`` is the apk counterpart of ``apt.mark`` and a reemote original --
the baseline ships no apk hold. apk has no ``apt-mark`` verb: it keeps a package
out of upgrades by writing a version *constraint* into ``/etc/apk/world``, so
``present=True`` re-adds each name with ``apk add <pkg>=<version>`` to pin it,
while ``present=False`` re-adds the bare ``apk add <pkg>``, rewriting the
world line without a bound. Releasing a hold therefore keeps the package
installed and drops only the pin -- the mirror image of ``apt-mark unhold``.

The ``version`` argument selects what to pin to. Omitted (as for the core
packages below), each name is pinned to its *currently installed* version --
the newest ``ApkInstalledPackages`` reports -- which is the usual "freeze these at what
is on the box now" patch-window move; a name that is not installed cannot be
pinned this way (there is no version to pin to) and is reported rather than
held. Given (as for ``openssl`` below), it is an explicit constraint: a bare
``1.2.3-r0`` is normalized to ``=1.2.3-r0``, while an operator-led ``>=3.0`` or
``<2.0`` is kept as written, and the pin is written whether or not the package
is installed yet.

Idempotence reads the ``ApkHeldPackages`` fact (a list of ``ApkPackageVersion``
entries -- the bare name with the world constraint, operator included, as its
``version``, the ``@tag`` dropped -- parsed from the same
``/etc/apk/world``, looked up by name and compared on the entry's
``version``): a name is held exactly when its
world constraint already matches the wanted pin, so re-running is a no-op and
re-pinning to a *different* version is detected as a change. The script yields
the core-package hold and the release-all twice (the single ``openssl`` pin
once) to show that idempotence across the two phases: in the
prepare phase nothing is sent and one fact cache is shared, so the world stays
as the host has it -- both core-package holds and the ``openssl`` pin plan as
changes (when the host does not already carry those exact pins) while both
releases plan as no-ops (nothing is held in the shared-cache view); in the
apply phase the cache is recreated per step, so the first hold writes the
pins, the second sees them present and is a no-op, the ``openssl`` pin is
written, the first release then drops all three, and the second release sees
them gone and is a no-op.

A pair of read-only facts taken before the run -- ``ApkInstalledPackages`` and
``ApkHeldPackages`` -- tell the example what the host looked like: the deploy
and a cleanup run in a ``finally`` remove ``openssl`` only when the example
installed it itself, and restore any hold that was already present before the
example's release-all dropped it. The deploy is therefore self-restoring, and
the ``finally`` cleanup is a safety net if the deploy fails partway.

Holding and releasing both write the root-owned apk database and world file,
so every request is flagged ``doas=True`` and the driver elevates its
command. ``doas`` rather than ``sudo`` because the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with
``sh: sudo: not found`` (exit 127) before reaching ``apk``. ``doas`` is
passwordless here: reemote always runs ``doas -n``, which fails rather than
prompts, so the host must grant the login user a ``permit nopass`` rule in
``/etc/doas.conf`` (see
``examples/demonstrations/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``. No target user is named, so each command
sent is a bare ``doas -n apk add ...`` (doas already targets root, so there
is no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. On a host the guard rejects, the plan and the run log render the step as
``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``ApkHeldPackages`` and ``ApkInstalledPackages`` facts behind them -- is materialized at
all, which is exactly why an apk-native operation must be guarded rather than run blind
on a host without ``apk``. The shared ``inventory.json`` holds Alpine hosts alongside
hosts in other families, so the run visibly pins and releases on the Alpine hosts and
skips every other one. ``--check`` (``-c``) stops after the dry plan without touching
any host.

Run it with::

    uv run python examples/modules/apk/apk_hold.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkHeldPackages,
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

# Core packages to freeze at whatever version is installed now -- pinned with
# no explicit ``version``, so the operation reads each name's installed version
# from ``ApkInstalledPackages``. A tuple, since ``OperationRequest`` kwargs must stay
# hashable. Both are always present on an Alpine box.
HELD_PACKAGES = ("busybox", "musl")

# A single package pinned to an explicit constraint instead of its installed
# version: ``>=3.0`` holds openssl to any 3.x or newer, and the pin is written
# whether or not the package is installed yet (openssl is not installed on the
# demo host, so this also exercises the install-and-pin path). The constraint
# must be satisfiable by the repository: the demo Alpine host ships openssl
# 3.5.x, so the old ``~3.3`` pin failed with "unable to select packages" --
# ``>=3.0`` is satisfied by 3.5.x. Passed as a bare string to show the one-name
# shorthand (the operation normalizes it to a one-item tuple).
PINNED_PACKAGE = "openssl"
PINNED_VERSION = ">=3.0"

# Every name the release direction drops the pin from: the two installed-version
# holds plus the explicit openssl pin. Tuple concatenation keeps it hashable.
ALL_HELD = HELD_PACKAGES + (PINNED_PACKAGE,)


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


async def _read_snapshot(
    inventory: list[dict[str, Any]],
) -> dict[str, tuple[frozenset[str], tuple[tuple[str, str], ...]]]:
    """Read installed names and prior holds over the Alpine hosts only.

    Maps each Alpine host name to the set of package names installed before the
    run and the prior held constraints among ``ALL_HELD``. ``gather_fact`` has no
    ``when`` parameter, so the predicate filters the materialized hosts before
    the fan-out -- a skipped host is never connected, exactly as a skipped
    request is never materialized. Every connection opened here is closed again,
    whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        alpine_hosts = [host for host in hosts if is_alpine(host)]
        installed = await gather_fact(alpine_hosts, ApkInstalledPackages)
        held = await gather_fact(alpine_hosts, ApkHeldPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    snapshot: dict[str, tuple[frozenset[str], tuple[tuple[str, str], ...]]] = {}
    for host in alpine_hosts:
        preinstalled = frozenset(entry["name"] for entry in installed[host.name])
        prior_holds = tuple(
            (entry["name"], entry["version"])
            for entry in held[host.name]
            if entry["name"] in ALL_HELD
        )
        snapshot[host.name] = (preinstalled, prior_holds)
    return snapshot


def make_deploy(
    snapshot: dict[str, tuple[frozenset[str], tuple[tuple[str, str], ...]]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: hold the core packages, pin openssl, release, and restore.

    The returned generator closes over *snapshot* (the pre-run installed names
    and prior holds): after releasing every hold it removes ``openssl`` only when
    the host did not have it before, and restores any prior hold the release-all
    dropped -- leaving the host as the example found it.
    """

    def hold_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled, prior_holds = snapshot.get(host.name, (frozenset(), ()))
        yield op(
            apk.hold,
            name="Hold core packages at their installed versions",
            packages=HELD_PACKAGES,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.hold,
            name="Re-hold core packages (no-op)",
            packages=HELD_PACKAGES,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.hold,
            name="Pin openssl to an explicit >=3.0 constraint",
            packages=PINNED_PACKAGE,
            version=PINNED_VERSION,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.hold,
            name="Release every hold",
            packages=ALL_HELD,
            present=False,
            doas=True,
            when=is_alpine,
        )
        yield op(
            apk.hold,
            name="Re-release every hold (no-op)",
            packages=ALL_HELD,
            present=False,
            doas=True,
            when=is_alpine,
        )
        if PINNED_PACKAGE not in preinstalled:
            yield op(
                apk.packages,
                name="Remove the openssl installed for the explicit pin",
                packages=(PINNED_PACKAGE,),
                present=False,
                doas=True,
                when=is_alpine,
            )
        for name, constraint in prior_holds:
            yield op(
                apk.hold,
                name=f"Restore the prior {name} hold",
                packages=(name,),
                version=constraint,
                doas=True,
                when=is_alpine,
            )

    return hold_packages


def build_cleanup(
    snapshot: dict[str, tuple[frozenset[str], tuple[tuple[str, str], ...]]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: release holds, drop example-installed openssl, restore.

    The deploy already restores the host at the end; repeating it in a
    ``finally`` guarantees a partial deploy leaves no example holds behind, no
    openssl the example installed, and every prior hold back in place.
    """

    def cleanup_holds(host: Host) -> Generator[OperationRequest]:
        preinstalled, prior_holds = snapshot.get(host.name, (frozenset(), ()))
        yield op(
            apk.hold,
            name="Release every hold this example wrote",
            packages=ALL_HELD,
            present=False,
            doas=True,
            when=is_alpine,
        )
        if PINNED_PACKAGE not in preinstalled:
            yield op(
                apk.packages,
                name="Remove the openssl installed for the explicit pin",
                packages=(PINNED_PACKAGE,),
                present=False,
                doas=True,
                when=is_alpine,
            )
        for name, constraint in prior_holds:
            yield op(
                apk.hold,
                name=f"Restore the prior {name} hold",
                packages=(name,),
                version=constraint,
                doas=True,
                when=is_alpine,
            )

    return cleanup_holds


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

        # The snapshot, taken before anything is written: what was already
        # installed and which holds were already present decides what the
        # example removes and restores at the end.
        snapshot = await _read_snapshot(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in snapshot
        )
        if skipped:
            print("== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not snapshot:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return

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
            # Restore the host whatever happened above -- the shared hosts must
            # come back as the sweep found them. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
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
