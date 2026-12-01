# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, output and error handling for the nftables examples."""

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    run,
    validate_inventory,
)


def jsonable(value: Any) -> Any:
    """Convert tuple-keyed fact records into JSON-printable values."""
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def load_inventory() -> list[dict[str, Any]]:
    """Read and validate the project-root inventory before connecting."""
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    return inventory


async def gather(fact: type, *args: Any, **kwargs: Any) -> None:
    """Gather one fact on every inventory host and print deterministic JSON."""
    hosts: list[Host] = []
    try:
        inventory = load_inventory()
        hosts = [Host.from_inventory(entry) for entry in inventory]
        values = await gather_fact(hosts, fact, *args, **kwargs)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(jsonable(values[host.name]), indent=2))


async def run_example(deploy: Callable[[Host], Any]) -> None:
    """Print a dry-run plan, apply it, and print the lockstep apply log."""
    try:
        inventory = load_inventory()
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
