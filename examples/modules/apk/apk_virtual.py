# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage an apk virtual package group: create it, then tear it down.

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

``apk.virtual`` is a reemote original -- the baseline's ``apk`` namespace ships
only ``upgrade``, ``update`` and ``packages``, with no virtual-group
management. Alpine's ``apk add -t <tag> <packages>`` (``--virtual``) creates a
temporary *virtual package* ``<tag>`` that depends on ``<packages>`` and
records ``<tag>`` in ``/etc/apk/world``; a single ``apk del <tag>`` later
removes the group and the members nothing else needs. This is the classic
Alpine build-dependency pattern: pull a toolchain in for a compile step, then
tear it back out so it does not linger on the finished image -- which is
exactly what this script demonstrates, creating a ``.build-deps`` group and
then removing it.

Idempotence reads the ``ApkExplicitPackages`` fact (the world names): the
group is present exactly when its tag appears in ``/etc/apk/world``, so
``present=True`` creates it with ``apk add -t`` only when the tag is absent
and ``present=False`` removes it with ``apk del`` only when the tag is
present. The script covers the two ``packages`` input forms live fixtures do not
already demonstrate: a tuple of members for the multi-member build-deps group
and a bare string for a single-member group. A read-only
``ApkExplicitPackages`` snapshot taken before the run records which managed tags
were already in the world: a tag the host already carried is left untouched in
both directions (neither created nor removed), because ``ApkExplicitPackages``
reports only world names and not a virtual group's member list, so restoring a
pre-existing group's membership is not possible. Each managed group is created
and then removed, so the teardown also exercises ``present=False`` on an
existing group. The deploy is therefore self-restoring, and a cleanup run in a
``finally`` removes the tags this run created again as a safety net if the
deploy fails partway.

Creating and removing both write the root-owned apk database and world file,
so every request is flagged ``doas=True`` and the driver elevates its
command. ``doas`` rather than ``sudo`` because the Alpine host has no
``sudo`` installed at all -- ``sudo apk add -t`` would die with
``sh: sudo: not found`` (exit 127) before reaching ``apk``. ``doas`` is
passwordless here: reemote always runs ``doas -n``, which fails rather than
prompts, so the host must grant the login user a ``permit nopass`` rule in
``/etc/doas.conf`` (see
``examples/core/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``. No target user is named, so each command
sent is a bare ``doas -n apk ...`` (doas already targets root, so there is
no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/core/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. On a host the guard rejects, the plan and the run log render the step as
``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``ApkExplicitPackages`` fact behind them, the world read -- is materialized at all,
which is exactly why an apk-native operation must be guarded rather than run blind on a
host without ``apk``. The shared ``inventory.json`` holds Alpine hosts alongside
hosts in other families, so the run visibly creates and removes the groups on
the Alpine hosts and skips every other one. ``--check`` (``-c``) stops after the
dry plan without touching any host.

Run it with::

    uv run python examples/modules/apk/apk_virtual.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkExplicitPackages,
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

# The virtual group's tag -- the name apk records in ``/etc/apk/world``. A
# leading dot is the Alpine convention for a temporary group (here the build
# toolchain a compile step wraps itself in).
VIRTUAL_TAG = ".build-deps"

# A second, single-member group whose member is passed as a bare string.
SINGLE_TAG = ".single-dep"
SINGLE_PACKAGE = "tree"

# The tags this example manages; a tag already present in the pre-run world
# snapshot is left untouched.
MANAGED_TAGS = (VIRTUAL_TAG, SINGLE_TAG)

# The member packages the virtual group depends on, as a tuple --
# OperationRequest kwargs must stay hashable. A *lightweight* but genuine
# compile toolchain: tcc (the Tiny C
# Compiler, ~25 KiB installed) plus the musl C headers and make. The full gcc
# toolchain is deliberately not used -- gcc alone is ~159 MiB installed and
# does not fit the small demo Alpine host's disk (the earlier ``gcc`` member
# failed with "No space left on device") -- while tcc + musl-dev + make really
# can compile C, so the create-then-tear-down pattern is demonstrated for real
# within the host's free space.
BUILD_DEPS = ("tcc", "musl-dev", "make")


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


async def _read_world(
    inventory: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """One unprivileged ``ApkExplicitPackages`` pass over the Alpine hosts only.

    ``gather_fact`` has no ``when`` parameter, so the predicate filters the
    materialized hosts before the fan-out -- a skipped host is never connected,
    exactly as a skipped request is never materialized. Every connection opened
    here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        alpine_hosts = [host for host in hosts if is_alpine(host)]
        return await gather_fact(alpine_hosts, ApkExplicitPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def make_deploy(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: create and remove the virtual groups not pre-existing.

    *snapshot* maps each Alpine host name to the managed tags already present
    in ``/etc/apk/world`` before the run. The returned generator looks the host
    up in that plain mapping, so both phases schedule identically and a tag the
    host already carried is left untouched. Each managed group is created and
    then removed, so the teardown exercises removal of an existing group.

    Creating and removing both write the root-owned apk database and world
    file, so every request is flagged ``doas=True`` (the host has no ``sudo``)
    and the driver elevates its command over SSH with passwordless
    ``doas -n``. The ``when=is_alpine`` guard on every request keeps the
    schedule identical on every host: eligibility is the driver's decision,
    not an ``if`` in this body.
    """

    def manage_groups(host: Host) -> Generator[OperationRequest]:
        preexisting = snapshot.get(host.name, frozenset())
        if VIRTUAL_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Create build-deps virtual group",
                tag=VIRTUAL_TAG,
                packages=BUILD_DEPS,
                doas=True,
                when=is_alpine,
            )
        if SINGLE_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Create single-member virtual group (bare string)",
                tag=SINGLE_TAG,
                packages=SINGLE_PACKAGE,
                doas=True,
                when=is_alpine,
            )
        if VIRTUAL_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Remove build-deps virtual group",
                tag=VIRTUAL_TAG,
                present=False,
                doas=True,
                when=is_alpine,
            )
        if SINGLE_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Remove single-member virtual group",
                tag=SINGLE_TAG,
                present=False,
                doas=True,
                when=is_alpine,
            )

    return manage_groups


def build_cleanup(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove the virtual groups this example created.

    The deploy already removes them at the end; repeating the removal in a
    ``finally`` guarantees a partial deploy leaves neither newly created tag
    in ``/etc/apk/world``. Tags already present in the pre-run *snapshot* are
    left untouched, so a pre-existing group is never deleted.
    """

    def cleanup_groups(host: Host) -> Generator[OperationRequest]:
        preexisting = snapshot.get(host.name, frozenset())
        if VIRTUAL_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Remove build-deps virtual group",
                tag=VIRTUAL_TAG,
                present=False,
                doas=True,
                when=is_alpine,
            )
        if SINGLE_TAG not in preexisting:
            yield op(
                apk.virtual,
                name="Remove single-member virtual group",
                tag=SINGLE_TAG,
                present=False,
                doas=True,
                when=is_alpine,
            )

    return cleanup_groups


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

        # Snapshot the world entries before anything is written: which managed
        # virtual tags already exist decides what the example touches.
        world = await _read_world(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in world
        )
        if skipped:
            print("== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not world:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return
        snapshot: dict[str, frozenset[str]] = {
            name: frozenset(
                entry["name"] for entry in entries if entry["name"] in MANAGED_TAGS
            )
            for name, entries in world.items()
        }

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
        print("== Plan (prepare phase, --dry) ==")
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
            # Remove the virtual groups this run created whatever happened
            # above -- the shared hosts must come back as the sweep found them.
            # A cleanup failure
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
