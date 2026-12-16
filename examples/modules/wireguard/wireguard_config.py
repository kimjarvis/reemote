# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``wireguard.WireguardConfig`` on real Ubuntu, RedHat and Alpine hosts.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
gathers the raw ``/etc/wireguard/wg0.conf`` text from every supported host
concurrently with ``gather_fact``. All three reemote host families are covered:
each family's hosts are gathered with that family's escalation tool (``sudo``
on Ubuntu and RedHat, passwordless ``doas`` on Alpine) because the managed
configuration is root-owned mode ``0600``. An absent file and an empty file
remain distinguishable through the printed ``present`` and ``empty`` booleans.
The raw text contains private key material and is deliberately never printed.

The example is read-only -- it makes no host changes. It assumes WireGuard is
already provisioned on the hosts: run ``provision_wireguard.py --inventory
inventory.json --present True`` first. This example does not provision it.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines and ensure its privilege settings permit the elevated
read. Every opened connection is closed in ``finally``.

Run it with::

    uv run python examples/modules/wireguard/wireguard_config.py --inventory inventory.json
"""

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
    WireguardConfig,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_wireguard`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_wireguard import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs


async def _gather_by_family(
    entries: list[dict[str, Any]], interface: str
) -> dict[str, Any]:
    """Gather the config fact on each family with that family's escalator."""
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results.update(
                await gather_fact(
                    hosts,
                    WireguardConfig,
                    interface=interface,
                    **privilege_kwargs(family),
                )
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to read =="
            )
            return

        configs = await _gather_by_family(supported, "wg0")
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for entry in supported:
        name = entry["host"]
        print(f"== {name}: wireguard.WireguardConfig ==")
        content = configs[name]
        print(
            json.dumps(
                {"present": content is not None, "empty": content == ""}, indent=2
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
