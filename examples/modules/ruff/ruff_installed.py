# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, pin, re-check, and remove Ruff with ``ruff.installed``.

The script reads and validates ``inventory.json``, then runs the same deploy
through reemote's dry-run and apply phases. The deploy installs Ruff 0.17.2 with
``uv tool install --force``, repeats the request to demonstrate idempotence,
removes the tool, and repeats the removal. Requests stay unprivileged because
``uv tool`` manages the connecting user's tool directory.

Run it with::

    uv run python examples/modules/ruff/ruff_installed.py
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
    format_log,
    format_plan,
    op,
    ruff,
    run,
    validate_inventory,
)

VERSION = "0.17.2"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install and remove Ruff, repeating each request to show convergence."""
    yield op(
        ruff.installed,
        name="Install pinned Ruff",
        version=VERSION,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Re-run install (no-op)",
        version=VERSION,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Remove Ruff",
        present=False,
        installer="uv",
    )
    yield op(
        ruff.installed,
        name="Re-run removal (no-op)",
        present=False,
        installer="uv",
    )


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
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
