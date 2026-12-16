# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdConfig`` fact on Ubuntu hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Materialize each entry into a plain ``Host`` and keep only the Ubuntu hosts,
   because the module is supported on the ``"Ubuntu"`` family only: Alpine runs
   OpenRC and has no ``networkd.conf``, and Enterprise Linux splits networkd
   into a separate RPM and renders networking with NetworkManager. Every other
   family is skipped and never contacted.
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

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

Every host's connection is closed with ``aclose`` once the facts are gathered.
The read needs no elevation: both paths are world-readable and the walk only
runs ``test`` and ``cat``.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_config.py --inventory inventory.json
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

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd_networkd`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_networkd import SUPPORTED_FAMILIES, inventory_parser


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact.
    The module is supported on Ubuntu only: Alpine runs OpenRC with no
    networkd, and Enterprise Linux splits networkd into a separate RPM and
    renders networking with NetworkManager.
    """
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(f"== Skipping non-Ubuntu hosts: {', '.join(skipped)} ==")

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
