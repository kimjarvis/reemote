# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``wireguard.WireguardConfig`` on real systemd hosts.

The script reads and validates ``inventory.json``, materializes its entries with
``Host.from_inventory``, filters to Ubuntu and RedHat hosts, and gathers the raw
``/etc/wireguard/wg0.conf`` text concurrently with ``gather_fact``. The read is
elevated because the managed configuration is root-owned mode ``0600``. An
absent file and an empty file remain distinguishable through the printed
``present`` and ``empty`` booleans. The raw text contains private key material
and is deliberately never printed.

Edit ``inventory.json`` to target your own machines and ensure its privilege
settings permit the elevated read. Every opened connection is closed in
``finally``.

Run it with::

    uv run python examples/modules/wireguard/wireguard_config.py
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
    PrivilegeError,
    WireguardConfig,
    gather_fact,
    validate_inventory,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose wg-quick unit uses systemd."""
    return host.family in {"Ubuntu", "RedHat"}


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_systemd_host): " + ", ".join(skipped) + " ==")

        configs = await gather_fact(hosts, WireguardConfig, "wg0", sudo=True)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: wireguard.WireguardConfig ==")
        content = configs[host.name]
        print(json.dumps({"present": content is not None, "empty": content == ""}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
