# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enforce a read-only Ruff lint gate for ``src``.

The script reads and validates ``inventory.json`` and runs a two-phase deploy
containing ``ruff.check``. The operation gathers diagnostics and raises
``OperationError`` during preparation when any remain; a clean tree yields no
commands and reports ``ruff check passed``. Ruff and the selected source paths
must already exist on each target.

Adjust ``PATHS`` for your application.

Run it with::

    uv run python examples/modules/ruff/ruff_check.py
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
    """Fail preparation if Ruff reports any remaining diagnostic."""
    yield op(ruff.check, name="Enforce Ruff lint gate", paths=PATHS)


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
