# SPDX-License-Identifier: EPL-2.0

"""Repair broken apt packages and dependencies over a real SSH transport.

The deploy yields ``apt.fix_broken`` twice. The operation reads dpkg package
states and apt's dependency check, then runs ``apt-get install -f`` only when
either reports a problem. In the prepare phase both requests plan a repair;
in the apply phase the second sees the repaired state and is a no-op.

The inventory is loaded from ``inventory.json`` in the current working
directory. Edit that file to target your machines. The Ubuntu ``when`` guard
skips hosts where apt is unavailable without materializing the requests.

Run it with::

    uv run python examples/modules/apt/apt_fix_broken.py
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)


def is_ubuntu(host: Host) -> bool:
    """Skip non-Ubuntu hosts using only static inventory data."""
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Repair twice to demonstrate convergence across the two requests."""
    yield op(
        apt.fix_broken,
        name="Repair broken packages",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.fix_broken,
        name="Re-run repair (no-op)",
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Facts are still gathered in a dry run, but no repair is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
