# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyServiceEnabled`` from the systemd hosts in ``inventory.json``.

Read the boot-enabled state of ``caddy.service`` through the shared systemd fact,
print results in inventory order and close every connection in a finally block.

The fact runs ``systemctl show``, which the ``Alpine`` hosts do not ship: they
boot OpenRC, where the unit has no boot state. ``gather_fact`` takes no ``when``
guard, so those hosts are filtered out of the host list before the gather and
reported as skipped, rather than failing the run with ``systemctl: not found``.

Run it with::

    uv run python examples/modules/caddy/caddy_service_enabled.py
"""

import asyncio
import json
from pathlib import Path

from reemote import CaddyServiceEnabled, Host, gather_fact, validate_inventory


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families whose Caddy unit is managed by systemd.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, where ``systemctl`` is absent.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main() -> None:
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print("== Skipped (when guard is_systemd_host): " + ", ".join(skipped) + " ==")
        results = await gather_fact(hosts, CaddyServiceEnabled)
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))
    for host in hosts:
        print(json.dumps({host.name: results[host.name]}))


if __name__ == "__main__":
    asyncio.run(main())
