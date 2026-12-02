# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write, re-check, and remove a Ruff TOML configuration file.

The script reads and validates ``inventory.json`` and runs a two-phase deploy.
Configuration is expressed as hashable tuples: nested tables are tuples of
``(key, value)`` pairs and arrays are tuples. ``ruff.config`` renders TOML and
delegates the content write to ``files.install``. The repeated write is a no-op
once content and metadata match; the final request removes the example file.

Run it with::

    uv run python examples/modules/ruff/ruff_config.py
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

CONFIG_PATH = "/tmp/reemote-ruff-example.toml"
CONFIG = (
    ("line-length", 88),
    ("lint", (("select", ("E", "F", "I", "UP")),)),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write the configuration twice, then remove it twice."""
    yield op(
        ruff.config,
        name="Write Ruff configuration",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0644",
    )
    yield op(
        ruff.config,
        name="Re-run configuration (no-op)",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0644",
    )
    yield op(
        ruff.config,
        name="Remove Ruff configuration",
        path=CONFIG_PATH,
        present=False,
    )
    yield op(
        ruff.config,
        name="Re-run removal (no-op)",
        path=CONFIG_PATH,
        present=False,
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
