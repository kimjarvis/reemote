# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff lint diagnostics for ``src`` on every inventory host.

The script reads and validates ``inventory.json``, materializes one ``Host`` per
entry, and gathers ``RuffCheckIssues`` concurrently. Ruff exits 1 when it finds
diagnostics; the fact accepts that normal status and parses the JSON array of
rule codes, messages, locations, and fix metadata. A missing Ruff executable is
reported as ``CommandNotFoundError``. Connections are closed in ``finally``.

Adjust ``PATHS`` for the source tree on your targets.

Run it with::

    uv run python examples/modules/ruff/ruff_check_issues.py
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
    RuffCheckIssues,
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
        diagnostics = await gather_fact(hosts, RuffCheckIssues, PATHS)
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
        print(f"== {host.name}: RuffCheckIssues ==")
        print(json.dumps(diagnostics[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
