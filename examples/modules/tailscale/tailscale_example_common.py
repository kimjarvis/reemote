# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and reporting helpers for the Tailscale examples."""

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


def load_inventory() -> list[dict[str, Any]]:
    """Read and validate the project-root inventory before connecting."""
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    return inventory


async def run_example(
    deploy: Callable[..., object], *args: object, **kwargs: object
) -> None:
    """Read inventory.json, dry-run the deploy, then apply it."""
    try:
        inventory = load_inventory()

        def requests(host: Host):
            return deploy(host, *args, **kwargs)

        plans, _, _ = await run(inventory, requests, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, requests)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


async def gather_example(fact: type, **kwargs: object) -> None:
    """Gather one read-only fact and print its JSON answer per host."""
    hosts: list[Host] = []
    try:
        inventory = load_inventory()
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, fact, **kwargs)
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
        print(json.dumps(results[host.name], indent=2))
