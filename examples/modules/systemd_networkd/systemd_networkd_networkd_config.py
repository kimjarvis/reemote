# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdConfig`` fact on systemd hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory
   and validate it up front with ``validate_inventory``.
2. Materialize each entry into a plain ``Host`` and keep only the systemd hosts,
   so the OpenRC host that ships no ``networkd.conf`` is skipped instead of
   failing.
3. Gather ``NetworkdConfig`` on the remaining hosts at once and print each host's
   effective settings map as JSON.

``NetworkdConfig`` reports the *effective* manager configuration: the main
``/etc/systemd/networkd.conf`` followed by the sorted
``/etc/systemd/networkd.conf.d/*.conf`` drop-ins, merged into one flat mapping
whose keys are ``Section.Key`` (``Network.WatchdogSec``, ``Resolve.MDNS``).
Because a later file overwrites an earlier one, the answer is what the daemon
actually runs with rather than a per-file breakdown -- the read to check before
writing a drop-in by hand with ``files.put``.

Ubuntu's stock ``networkd.conf`` comments out every row, so a host nobody
configured reads ``{}`` rather than a wall of defaults; an absent main file and
an absent drop-in directory are both normal. The ``systemd-networkd.service``
drop-ins the manager *unit* may carry are a different thing (``systemd.dropin``
manages those), as is ``/run/systemd/resolve``, which belongs to
systemd-resolved.

Every host's connection is closed with ``aclose`` once the facts are gathered.
The read needs no elevation: both paths are world-readable and the walk only
runs ``test`` and ``cat``.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_config.py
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
    NetworkdConfig,
    gather_fact,
    validate_inventory,
)


def is_systemd(host: Host) -> bool:
    """Host-list filter: the host runs systemd rather than OpenRC.

    Reads only static inventory data (``host.family``), never a mutable fact.
    """
    return host.family != "Alpine"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

        config = await gather_fact(hosts, NetworkdConfig)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: systemd_networkd.NetworkdConfig ==")
        print(json.dumps(config[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
