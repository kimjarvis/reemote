# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather WireGuard service state on real Ubuntu, RedHat and Alpine hosts.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
gathers the runtime and boot state of the wireguard service for ``wg0`` from
every supported host concurrently with ``gather_fact``. On Ubuntu and RedHat it
reads ``wireguard.WireguardServiceState`` for the systemd
``wg-quick@wg0.service`` unit. On Alpine the module's systemd-only fact is not
used; the script layers reemote's ``openrc`` facts instead, reading the
``wg-quick.wg0`` service from the ``default`` runlevel through
``OpenrcServices`` and ``OpenrcEnabled`` (the Alpine provisioning helper
installs ``wireguard-tools-openrc``, which supplies the shared
``/etc/init.d/wg-quick`` init script that the interface service name is linked
to).

Every host is printed in the same normalized JSON shape with three fields:
``active`` reports whether the interface is up, ``enabled`` reports whether it
is enabled at boot, and ``enablement`` carries the raw backend state word --
systemd's enablement answer (for example ``enabled`` or ``disabled``) on
Ubuntu and RedHat, or OpenRC's raw service state word (for example
``started``, ``stopped`` or ``absent``) on Alpine. The read is unprivileged and
read-only, and an absent service reports both booleans as false.

The example makes no host changes and assumes WireGuard is already
provisioned: run ``provision_wireguard.py --inventory inventory.json --present
True`` first. This example does not provision it.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running this example. Every opened connection
is closed in ``finally``.

Run it with::

    uv run python examples/modules/wireguard/wireguard_service_state.py --inventory inventory.json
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
    OpenrcEnabled,
    OpenrcServices,
    PrivilegeError,
    WireguardServiceState,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_wireguard`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_wireguard import SUPPORTED_FAMILIES, inventory_parser

ALPINE_SERVICE = "wg-quick.wg0"


async def _gather_plain(
    entries: list[dict[str, Any]],
    fact: Any,
    *,
    interface: str | None = None,
    runlevel: str | None = None,
) -> dict[str, Any]:
    """Gather one unprivileged fact on fresh hosts, closed in ``finally``."""
    if not entries:
        return {}
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        if interface is not None:
            return await gather_fact(hosts, fact, interface=interface)
        if runlevel is not None:
            return await gather_fact(hosts, fact, runlevel=runlevel)
        return await gather_fact(hosts, fact)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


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

        systemd_entries = [
            entry
            for entry in supported
            if entry.get("family") in ("Ubuntu", "RedHat")
        ]
        alpine_entries = [
            entry for entry in supported if entry.get("family") == "Alpine"
        ]
        states: dict[str, dict[str, Any]] = {}
        if systemd_entries:
            systemd_states = await _gather_plain(
                systemd_entries, WireguardServiceState, interface="wg0"
            )
            for entry in systemd_entries:
                states[entry["host"]] = dict(systemd_states[entry["host"]])
        if alpine_entries:
            raw_services = await _gather_plain(
                alpine_entries, OpenrcServices, runlevel="default"
            )
            enabled_services = await _gather_plain(
                alpine_entries, OpenrcEnabled, runlevel="default"
            )
            for entry in alpine_entries:
                name = entry["host"]
                raw = raw_services.get(name, {}).get(ALPINE_SERVICE, "absent")
                states[name] = {
                    "active": raw == "started",
                    "enabled": bool(
                        enabled_services.get(name, {}).get(ALPINE_SERVICE, False)
                    ),
                    "enablement": raw,
                }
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
        print(f"== {name}: wireguard.WireguardServiceState ==")
        print(json.dumps(states[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
