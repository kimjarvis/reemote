# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create a ZFS snapshot and clone it on real SSH hosts.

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
does not provision it. Each request carries ``when=is_supported`` -- the guard
admits only the Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists and
skips the Alpine host, whose demo kernel ships no ZFS module. Because the
prebuilt ``kmod-zfs`` carries no ``kernel-core`` pin, the read-only capability
probe ``blocked_hosts`` asks each RedHat host whether its running kernel can
load the module: a host that cannot is dropped from the run by ``drop_blocked``
and named on its own ``== Skipped ... ==`` line, which is what the CentOS
Stream 9 demo hosts hit.

The branch-free deploy first ensures the source dataset, then its snapshot, then
a clone created with ``zfs.dataset(origin=...)``. Each operation reads the fact
that governs its own presence, so every step converges on a rerun against a host
that already has the objects. Properties use tuple pairs to keep operation
requests hashable, and every mutation is elevated.

The example is self-restoring: after the apply phase -- or a failure partway
through it -- a cleanup deploy destroys the clone, then its origin snapshot,
then the source dataset in that dependency order, so the shared ``tank`` pool is
left as found. ``--check`` never runs that cleanup because nothing was applied.

``main`` prints a dry-run plan followed by the real apply log and the cleanup
log. The dry run gathers facts but sends no mutations. ``run`` closes every
connection it opens; the pytest suite injects ``SimulatedHost`` and never uses
this transport.

Run it with::

    uv run python examples/modules/zfs/zfs_clone.py --inventory inventory.json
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
SNAPSHOT = SOURCE + "@reemote-clone"
CLONE = "tank/reemote-clone"
PROPERTIES = (("compression", "lz4"),)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same skip decision. These
    are the families ``provision_zfs.py`` provisions OpenZFS on; on the Alpine
    host the demo kernel ships no ZFS module, so the driver skips every request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the source, snapshot and clone without branching on host state."""
    yield op(
        zfs.dataset,
        name="Ensure clone source dataset",
        dataset_name=SOURCE,
        recursive=True,
        properties=PROPERTIES,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.snapshot,
        name="Ensure clone source snapshot",
        snapshot_name=SNAPSHOT,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.dataset,
        name="Ensure snapshot clone",
        dataset_name=CLONE,
        origin=SNAPSHOT,
        properties=PROPERTIES,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Destroy the clone, then its origin snapshot, then the source dataset.

    Reverse dependency order: ZFS refuses to destroy a snapshot while a clone of
    it exists, so the clone goes first, the snapshot second, and the source
    dataset -- now empty -- last. Every request is absent-gated on the fact, so a
    failed or partial deploy still converges cleanly.
    """
    yield op(
        zfs.dataset,
        name="Destroy the snapshot clone",
        dataset_name=CLONE,
        present=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.snapshot,
        name="Destroy the clone source snapshot",
        snapshot_name=SNAPSHOT,
        present=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        zfs.dataset,
        name="Destroy the clone source dataset",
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
            print("\n== Cleaning up the example clone ==")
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
