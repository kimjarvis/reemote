# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS volume and its properties on real SSH hosts.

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

``zfs.volume`` delegates to the dataset behavior with ``volume_size=size``. A
missing volume is created with ``zfs create -V``; an existing volume has its
differing properties updated, while its creation size is left unchanged. Pass
``present=False`` to destroy it and ``recursive=True`` to manage parents or
children. Shorthand property keywords override the tuple-of-pairs mapping.

The deploy is branch-free and elevated. ``main`` prints the dry-run plan and then
the apply log. The example is self-restoring: a cleanup deploy in ``finally``
destroys the volume again (``present=False``, ``recursive=True``), even after a
failed apply, so the shared ``tank`` pool is left as found; ``--check`` never
runs it. ``run`` owns connection cleanup. Tests use ``SimulatedHost`` and never
connect to the example inventory.

Run it with::

    uv run python examples/modules/zfs/zfs_volume.py --inventory inventory.json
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

VOLUME = "tank/reemote-example-volume"
SIZE = "1G"
PROPERTIES = (("compression", "lz4"),)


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
    """Ensure the example volume without branching on live state."""
    yield op(
        zfs.volume,
        name="Ensure example volume",
        volume_name=VOLUME,
        size=SIZE,
        sparse=True,
        recursive=True,
        properties=PROPERTIES,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Destroy the example volume and any children it created."""
    yield op(
        zfs.volume,
        name="Destroy example volume",
        volume_name=VOLUME,
        size=SIZE,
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
            print("\n== Cleaning up the example volume ==")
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
