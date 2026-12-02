# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Format ``src`` with Ruff and repeat the request to show idempotence.

The script reads and validates ``inventory.json`` and runs a two-phase deploy.
``ruff.format`` gathers a formatting diff first, yields ``ruff format`` only
when files differ, and reports a no-op once the formatter has converged. Ruff
and the selected source paths must already exist on each target.

Adjust ``PATHS`` for your application.

Run it with::

    uv run python examples/modules/ruff/ruff_format.py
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
    OperationError,
    OperationRequest,
    format_log,
    format_plan,
    op,
    ruff,
    run,
    validate_inventory,
)

PATHS = ("src",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Format the source tree, then repeat to show the converged no-op."""
    yield op(ruff.format, name="Format Python sources", paths=PATHS)
    yield op(ruff.format, name="Re-run formatter (no-op)", paths=PATHS)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, OperationError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
