# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision docker_compose_v2 through the ``docker_compose_v2.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/docker_compose_v2/provision_docker_compose_v2.py``. It
accepts the same ``--inventory`` and ``--present`` parameters and prints the
same user-facing messages, but resolves the wave's ``present`` role variable and
delegates the per-host work to
:func:`reemote.provision.docker_compose_v2.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/docker_compose_v2/provision.py --inventory inventory.json --present True

Use ``--present False`` to deprovision.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.provision import docker_compose_v2

# Families the docker_compose_v2 examples cover; an inventory entry of any
# other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
DOCKER_COMPOSE_V2_PROVISION_ROLE = "docker_compose_v2.provision"


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the Compose examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        docker_compose_v2.DockerComposeV2ProvisionVars,
        DOCKER_COMPOSE_V2_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Install Docker, Compose v2 and seed the demo project on supported hosts."""
    await run_waves(
        inventory,
        docker_compose_v2.provision(_resolved_vars(inventory, True)),
    )


async def deprovision_docker_compose_v2(inventory: list[dict[str, Any]]) -> None:
    """Remove Docker, Compose v2 and helper state on supported hosts."""
    await run_waves(
        inventory,
        docker_compose_v2.provision(_resolved_vars(inventory, False)),
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether docker compose should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} "
        f"docker_compose_v2 on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_docker_compose_v2(inventory)
        else:
            await deprovision_docker_compose_v2(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== docker compose ready (docker compose v2 runs against /srv/app) =="
        )
    else:
        print(
            "== docker compose removed (Docker, Compose, helper files and "
            "the demo project removed) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
