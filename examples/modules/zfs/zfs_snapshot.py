# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS snapshot and its properties on real SSH hosts.

Read and validate ``inventory.json`` before connecting.

**Host prerequisite.** This example needs OpenZFS and a pool, and the script
provisions both: before its own logic it awaits ``provision_zfs`` from the
sibling ``provision_zfs.py``, which installs the tools (the ``zfs`` RPM from the
zfsonlinux ``zfs-kmod`` repository on RedHat, ``zfsutils-linux`` on Ubuntu),
loads the ``zfs`` module and creates a loopback-backed ``tank`` pool where none
exists. Every step is idempotent, so a converged host plans no change and sends
nothing. The request carries ``when=is_supported`` -- the guard admits only the
Ubuntu and RedHat families the helper provisions and skips the Alpine host,
whose demo kernel ships no ZFS module. The helper also asks each RedHat host
whether its running kernel can load the repository's prebuilt module: a host that
cannot is dropped from the run by ``drop_blocked`` and named on its own
``== Skipped ... ==`` line, which is what the CentOS Stream 9 demo hosts hit.

``zfs.snapshot`` reads ``ZfsSnapshots``. A missing snapshot is created with ``zfs
snap``, an existing snapshot has differing properties updated with ``zfs set``,
and ``present=False`` destroys it. ``recursive=True`` snapshots child datasets.
Properties are hashable tuple pairs, with shorthand keywords taking precedence.

The deploy is branch-free: it first ensures the source dataset the snapshot
rides, then the snapshot itself, so the example is self-contained on a freshly
provisioned pool. ``main`` prints a dry-run plan and the real apply log; ``run``
closes all connections it opens. Tests use
``SimulatedHost`` so no example ever contacts the real inventory during pytest.

Run it with::

    uv run python examples/modules/zfs/zfs_snapshot.py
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
from provision_zfs import drop_blocked, provision_zfs

SOURCE = "tank/reemote-example"
SNAPSHOT = SOURCE + "@example"
PROPERTIES = (("com.example:description", "managed by reemote"),)


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same skip decision. These
    are the families ``provision_zfs`` installs OpenZFS on; on the Alpine host
    the demo kernel ships no ZFS module, so the driver skips the request.
    """
    return host.family in ("Ubuntu", "RedHat")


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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install OpenZFS, load its module and bring up a ``tank`` pool before
        # the deploy, so the snapshotted dataset exists even on a host that
        # never had ZFS (see provision_zfs.py).
        print("== Provisioning zfs (provision_zfs.py) ==")
        blocked = await provision_zfs(inventory)
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can load a ZFS module; nothing to do ==")
            return
        plans, _, _ = await run(entries, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(entries, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
