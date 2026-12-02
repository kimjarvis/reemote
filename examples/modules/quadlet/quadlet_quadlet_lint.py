# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletLint`` fact over SSH.

This is a *usage* example, not part of the library. It runs the Quadlet generator
in a throwaway output directory on every host and collects the diagnostics it
writes to stderr as a list of ``QuadletLintEntry`` records (each ``{message}``) --
an unknown option, a bad section, a malformed value. An empty list means the
sources generated cleanly (or there is no generator to complain); a non-empty
list is what ``quadlet.validate(strict=True)`` would fail the deploy on.

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_lint.py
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
    QuadletLint,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        lint = await gather_fact(hosts, QuadletLint)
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
        print(f"== {host.name}: quadlet.QuadletLint ==")
        print(json.dumps(lint[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
