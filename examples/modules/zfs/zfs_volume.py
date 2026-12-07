# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS volume and its properties on real SSH hosts.

Validate ``inventory.json`` before connecting.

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

``zfs.volume`` delegates to the dataset behavior with ``volume_size=size``. A
missing volume is created with ``zfs create -V``; an existing volume has its
differing properties updated, while its creation size is left unchanged. Pass
``present=False`` to destroy it and ``recursive=True`` to manage parents or
children. Shorthand property keywords override the tuple-of-pairs mapping.

The deploy is branch-free and elevated. ``main`` prints the dry-run plan and then
the apply log; ``run`` owns connection cleanup. Tests use ``SimulatedHost`` and
never connect to the example inventory.

Run it with::

    uv run python examples/modules/zfs/zfs_volume.py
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

VOLUME = "tank/reemote-example-volume"
SIZE = "1G"
PROPERTIES = (("compression", "lz4"),)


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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install OpenZFS, load its module and bring up a ``tank`` pool before
        # the deploy, so the volume has somewhere to live even on a host that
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
