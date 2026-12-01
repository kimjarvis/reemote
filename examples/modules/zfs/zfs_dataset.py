# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a ZFS dataset and its properties on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. Point it only at machines with a
working ZFS pool and the ``zfs`` command; this example does not provision ZFS.

``zfs.dataset`` reads ``ZfsDatasets``, creates a missing dataset with ``zfs
create``, updates only differing properties with ``zfs set``, and removes an
existing dataset when ``present=False``. Creation-only options such as
``volume_size``, ``sparse`` and ``recursive`` are ignored for an existing object.
Create-only ZFS properties follow ``create_only_mismatch`` (``fail`` by default),
size properties compare as byte counts, and boolean properties use ``on``/``off``.
Set ``destroy_dependents=True`` to remove dependent clones with ``zfs destroy -R``.
Properties are a tuple of pairs so the request stays hashable, and shorthand
keywords override matching entries in that mapping.

The branch-free deploy yields one elevated request. ``main`` first runs a dry
plan, then the real apply phase, printing ``format_plan`` and ``format_log``.
The dry run gathers facts but sends no mutations. ``run`` closes every connection
it opens; the pytest suite injects ``SimulatedHost`` and never uses this transport.

Run it with::

    uv run python examples/modules/zfs/zfs_dataset.py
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

DATASET = "tank/reemote-example"
PROPERTIES = (("compression", "lz4"), ("canmount", "on"))


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example dataset without branching on mutable host state."""
    yield op(
        zfs.dataset,
        name="Ensure example dataset",
        dataset_name=DATASET,
        recursive=True,
        properties=PROPERTIES,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, deploy)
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
