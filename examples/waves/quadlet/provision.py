# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Podman and the ``admin`` Quadlet user through the ``quadlet.provision`` wave.

This is the wave-based drop-in replacement for
``examples/modules/quadlet/provision_quadlet.py``. It accepts the same
``--inventory`` and ``--present`` parameters and prints the same user-facing
messages, but resolves the wave's ``present`` role variable and delegates the
per-host work to :func:`reemote.provision.quadlet.provision` through
:func:`reemote.run_waves`::

    uv run python examples/waves/quadlet/provision.py --inventory inventory.json --present True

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
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    QuadletGeneratorPath,
    gather_fact,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.provision import quadlet

# Families the quadlet examples cover; an inventory entry of any other family
# is left alone entirely. Quadlet is a systemd generator, so OpenRC Alpine is
# neither provisioned nor contacted.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The rootless Quadlet principal the rootless examples manage.
QUADLET_USER = "admin"

#: Inventory ``roles`` key and resolve_vars role name for the wave's variables.
QUADLET_PROVISION_ROLE = "quadlet.provision"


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
    """Build the parser shared by the quadlet examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


async def gather_generator_paths(
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    """Read :class:`QuadletGeneratorPath` on ``entries`` without provisioning.

    The read-only report the module example prints after provisioning: a host
    whose installed Podman predates the 4.4 vendoring (e.g. Ubuntu 22.04's
    3.4.4) carries no generator, so the capability is read back rather than
    inferred from the family. Fresh ``Host`` objects are built and closed in
    ``finally``.
    """
    if not entries:
        return {}
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        return await gather_fact(hosts, QuadletGeneratorPath)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def _resolved_vars(inventory: list[dict[str, Any]], present: bool):
    """Resolve the wave's role variables with the CLI flag as the override."""
    return resolve_vars(
        quadlet.QuadletProvisionVars,
        QUADLET_PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


async def provision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Install Podman and create the ``admin`` user with lingering enabled."""
    await run_waves(inventory, quadlet.provision(_resolved_vars(inventory, True)))


async def deprovision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Remove Podman and the ``admin`` user, then clean runtime storage."""
    await run_waves(inventory, quadlet.provision(_resolved_vars(inventory, False)))


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether podman should be present (True) or absent (False)",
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

    entries = [
        entry
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    hosts = [entry["host"] for entry in entries]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    skipped = [
        entry["host"]
        for entry in inventory
        if entry.get("family") not in SUPPORTED_FAMILIES
    ]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} podman and "
        f"the '{QUADLET_USER}' quadlet user on: {', '.join(hosts)} =="
    )
    paths: dict[str, Any] = {}
    try:
        if args.present:
            await provision_quadlet(inventory)
            paths = await gather_generator_paths(entries)
        else:
            await deprovision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        located = {name: path for name, path in paths.items() if path}
        missing = sorted(name for name in paths if not paths[name])
        if located:
            print("\n== Quadlet generator located ==")
            for name, path in located.items():
                print(f"{name}: {path}")
        if missing:
            print(
                "\n== Installed, but no Quadlet generator to run (generator-"
                "dependent examples skip these hosts): "
                + ", ".join(missing)
                + " =="
            )
        print(
            f"\n== podman installed, '{QUADLET_USER}' ready "
            "(home exists, linger enabled) =="
        )
    else:
        print(
            "== podman and the admin user removed, linger disabled, Podman "
            "runtime storage cleared =="
        )


if __name__ == "__main__":
    asyncio.run(main())
