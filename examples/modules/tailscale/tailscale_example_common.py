# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and reporting helpers for the Tailscale examples.

This module is imported by the Tailscale example scripts, never run on its own.
It loads and validates the project-root inventory before any connection,
``run_example`` dry-runs a deploy then applies it with optional ``provision``
(install the tailscale binary first so its commands do not exit 127) and
``preflight`` (a state gate that refuses rather than blocking) steps, and
``gather_example`` provisions, reads one fact and prints its JSON per host,
mapping every inventory, command, connection and privilege error to a clean
exit code.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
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
    deploy: Callable[..., object],
    *args: object,
    provision: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    preflight: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    **kwargs: object,
) -> None:
    """Read inventory.json, dry-run the deploy, then apply it.

    ``provision`` is the optional prerequisite step the tailscale examples
    pass (``provision_tailscale``): awaited with the loaded inventory right
    after validation, before the deploy runs, so the ``tailscale`` binary and
    its daemon exist on every host instead of the command exiting 127.

    ``preflight`` is the optional state gate a mutating example passes
    (``refuse_interactive_login`` in the connection-state example): awaited
    with the loaded inventory once the hosts are provisioned and before either
    deploy phase, so a request whose command would block on host state the
    example cannot set refuses there and then instead of waiting out the
    caller's timeout. A gate reports by raising ``SystemExit``, which the
    handlers below deliberately do not catch.
    """
    try:
        inventory = load_inventory()
        if provision is not None:
            print("\n== Provisioning tailscale (provision_tailscale.py) ==")
            await provision(inventory)
        if preflight is not None:
            await preflight(inventory)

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


async def gather_example(
    fact: type,
    *,
    provision: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    **kwargs: object,
) -> None:
    """Gather one read-only fact and print its JSON answer per host.

    ``provision`` is the optional prerequisite step the tailscale fact
    examples pass (``provision_tailscale``): awaited with the loaded inventory
    right after validation, before any host is materialized, so the fact
    command runs against a real ``tailscale`` binary instead of exiting 127.
    """
    hosts: list[Host] = []
    try:
        inventory = load_inventory()
        if provision is not None:
            print("\n== Provisioning tailscale (provision_tailscale.py) ==")
            await provision(inventory)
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
