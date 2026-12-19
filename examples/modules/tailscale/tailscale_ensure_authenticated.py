# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Authenticate Tailscale nodes using an optional auth key from the environment.

Set ``TAILSCALE_AUTH_KEY`` to enroll nodes that are not running. Optional
``TAILSCALE_HOSTNAME``, ``TAILSCALE_LOGIN_SERVER`` and comma-separated
``TAILSCALE_ADVERTISE_TAGS`` are forwarded as initial-authentication options.
The deploy reads the normalized status and no-ops for already-running nodes.
For any other node a missing key raises the operation's typed ``OperationError``
during the dry plan rather than waiting for an interactive login, so this
example skips nodes that are not ``Running`` when ``TAILSCALE_AUTH_KEY`` is
unset; a supplied key is uploaded to a private temporary file, authenticates,
and is removed without exposing the secret in plans or logs. The elevation is
family-aware, with no ``when`` guard: a stock Alpine image ships no ``sudo`` at
all -- only a passwordless ``doas`` -- so the request spreads
``privilege_kwargs(host.family)`` from the sibling ``provision_tailscale.py``.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validate it up front with ``validate_inventory``. The
script runs a dry plan and then applies it; ``--check`` stops after the plan and
makes no host changes.

This example assumes Tailscale is already provisioned on the hosts: run the
standalone ``provision_tailscale.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
from that script. Enrollment changes the node's membership in the tailnet and is
not undone by this example -- there is no inverse for authentication here.
``provision_tailscale.py --present False`` removes the daemon's local state.

Run it with::

    TAILSCALE_AUTH_KEY=... uv run python examples/modules/tailscale/tailscale_ensure_authenticated.py --inventory inventory.json
"""

import asyncio
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    tailscale,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_tailscale`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import inventory_parser, privilege_kwargs

AUTH_KEY: str | None = os.environ.get("TAILSCALE_AUTH_KEY") or None
HOSTNAME: str | None = os.environ.get("TAILSCALE_HOSTNAME") or None
LOGIN_SERVER: str | None = os.environ.get("TAILSCALE_LOGIN_SERVER") or None
ADVERTISE_TAGS: tuple[str, ...] = tuple(
    tag.strip()
    for tag in os.environ.get("TAILSCALE_ADVERTISE_TAGS", "").split(",")
    if tag.strip()
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Authenticate only when the node is not already running."""
    yield op(
        tailscale.ensure_authenticated,
        name="Authenticate Tailscale node",
        auth_key=AUTH_KEY,
        hostname=HOSTNAME,
        login_server=LOGIN_SERVER,
        advertise_tags=ADVERTISE_TAGS,
        **privilege_kwargs(host.family),
    )


async def snapshot_backend_states(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """Return each host's Tailscale backend state before authenticating it."""
    states: dict[str, str] = {}
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, entries in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results = await gather_fact(
                hosts, tailscale.TailscaleStatus, **privilege_kwargs(family)
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in entries:
            status = results[entry["host"]]
            states[entry["host"]] = str(status.get("backend_state", "Unknown"))
    return states


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        eligible = inventory
        if AUTH_KEY is None:
            states = await snapshot_backend_states(inventory)
            skipped = [
                entry
                for entry in inventory
                if states.get(entry["host"]) != "Running"
            ]
            if skipped:
                print(
                    "\n== Skipping unauthenticated hosts (no TAILSCALE_AUTH_KEY): "
                    + ", ".join(entry["host"] for entry in skipped)
                    + " =="
                )
                skip_names = {entry["host"] for entry in skipped}
                eligible = [
                    entry for entry in inventory if entry["host"] not in skip_names
                ]

        # --dry: prepare phase only. Facts are gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no
        # mutating command is sent.
        plans, _, _hosts = await run(eligible, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(eligible, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (
        CommandError,
        HostConnectionError,
        OperationError,
        PrivilegeError,
    ) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
