# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff's formatting diff for ``src`` on every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and gathers ``RuffFormatDiff`` concurrently. The fact runs
``ruff format --check --diff``: an empty string means the files already match
the formatter, while a non-empty result is the unified diff Ruff would apply.
Connections are closed in ``finally``.

Adjust ``PATHS`` for the source tree on your targets.

Run it with::

    uv run python examples/modules/ruff/ruff_format_diff.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    RuffFormatDiff,
    gather_fact,
    validate_inventory,
)

PATHS = ("src",)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        diffs = await gather_fact(hosts, RuffFormatDiff, PATHS)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: RuffFormatDiff ==")
        print(diffs[host.name] or "<already formatted>")


if __name__ == "__main__":
    asyncio.run(main())
