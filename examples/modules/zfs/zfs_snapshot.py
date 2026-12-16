# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS snapshot and its properties on real SSH hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by ``when=is_supported``.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

**Host prerequisite.** OpenZFS and a ``tank`` pool are assumed already
provisioned: run the standalone ``provision_zfs.py --inventory inventory.json
--present True`` first (it installs the tools -- the ``zfs`` RPM from the
zfsonlinux ``zfs-kmod`` repository on RedHat, ``zfsutils-linux`` on Ubuntu --
loads the ``zfs`` module and creates the loopback-backed pool). This example
does not provision it. The request carries ``when=is_supported`` -- the guard
admits only the Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists and
skips the Alpine host, whose demo kernel ships no ZFS module. Because the
prebuilt ``kmod-zfs`` carries no ``kernel-core`` pin, the read-only capability
probe ``blocked_hosts`` asks each RedHat host whether its running kernel can
load the module: a host that cannot is dropped from the run by ``drop_blocked``
and named on its own ``== Skipped ... ==`` line, which is what the CentOS
Stream 9 demo hosts hit.

``zfs.snapshot`` reads ``ZfsSnapshots``. A missing snapshot is created with ``zfs
snap``, an existing snapshot has differing properties updated with ``zfs set``,
and ``present=False`` destroys it. ``recursive=True`` snapshots child datasets.
Properties are hashable tuple pairs, with shorthand keywords taking precedence.

The deploy is branch-free: it first ensures the source dataset the snapshot
rides, then the snapshot itself, so the example is self-contained on a freshly
provisioned pool. The example is self-restoring: a cleanup deploy in ``finally``
destroys the snapshot and then its source dataset, even after a failed apply, so
the shared ``tank`` pool is left as found; ``--check`` never runs it. ``main``
prints a dry-run plan and the real apply log; ``run`` closes all connections it
opens. Tests use ``SimulatedHost`` so no example ever contacts the real inventory
during pytest.

Run it with::

    uv run python examples/modules/zfs/zfs_snapshot.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
    zfs,
)

# The ZFS provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_zfs`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_zfs import (
    SUPPORTED_FAMILIES,
    blocked_hosts,
    drop_blocked,
    inventory_parser,
)

SOURCE = "tank/reemote-example"
SNAPSHOT = SOURCE + "@example"
PROPERTIES = (("com.example:description", "managed by reemote"),)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same skip decision. These
    are the families ``provision_zfs.py`` provisions OpenZFS on; on the Alpine
    host the demo kernel ships no ZFS module, so the driver skips the request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the source dataset, then the example snapshot, branch-free."""
    yield op(
        zfs.dataset,
        name="Ensure snapshot source dataset",
        dataset_name=SOURCE,
        recursive=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.snapshot,
        name="Ensure example snapshot",
        snapshot_name=SNAPSHOT,
        properties=PROPERTIES,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Destroy the example snapshot, then the source dataset it rides."""
    yield op(
        zfs.snapshot,
        name="Destroy example snapshot",
        snapshot_name=SNAPSHOT,
        present=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.dataset,
        name="Destroy snapshot source dataset",
        dataset_name=SOURCE,
        present=False,
        recursive=True,
        sudo=True,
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

        blocked = await blocked_hosts(inventory)
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can load a ZFS module; nothing to do ==")
            return

        plans, _, _ = await run(entries, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            _, report, _ = await run(entries, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the demo whatever happened above -- the shared pool must come
            # back as the sweep found it. A cleanup failure must not replace the
            # apply error: print it and exit non-zero only when the apply
            # succeeded.
            print("\n== Cleaning up the example snapshot ==")
            try:
                _, cleanup_report, _ = await run(entries, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
