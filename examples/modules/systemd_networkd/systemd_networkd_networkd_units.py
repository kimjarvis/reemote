# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdUnits`` fact on Ubuntu hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Materialize each entry into a plain ``Host`` and keep only the Ubuntu hosts
   -- the module is supported on the ``"Ubuntu"`` family only, and
   ``gather_fact`` has no ``when`` guard, so every other family (Alpine's OpenRC
   has no networkd; Enterprise Linux splits networkd into a separate RPM and
   renders networking with NetworkManager) is filtered out before gathering.
3. Gather ``NetworkdUnits`` on every remaining host at once -- it fans the fact's
   ``process`` coroutine out with ``asyncio.gather`` and returns a host-name-keyed
   mapping -- then print each host's unit map with ``json.dumps``.

``NetworkdUnits`` inventories the admin-owned unit files systemd-networkd loads,
as filename -> ``NetworkdUnitInfo`` (``kind``, ``path``, ``mode``). One shell
walks the three glob groups in ``systemd.network``'s order (``.network`` matching
files, ``.netdev`` virtual-device definitions, ``.link`` device properties) and
prints a marker row per file with ``stat -c %a``'s octal mode, so an operation
can spot a stale or unexpected file without transferring any content. Vendor
(``/usr/lib/systemd/network``) and volatile (``/run/systemd/network``) units are
out of scope -- what netplan generates on Ubuntu lives under ``/run``, so a
stock host reads ``{}`` here even though its links are configured. For the
bytes of one file, see the companion ``systemd_networkd_networkd_unit_file.py``
example.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

Every host's connection is closed with ``aclose`` once the facts are gathered.
The read needs no elevation: ``/etc/systemd/network`` is world-readable, and the
walk only runs ``test``, ``stat`` and ``printf``.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_units.py --inventory inventory.json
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
    NetworkdUnits,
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
    ``networkctl``, and Enterprise Linux splits networkd into a separate RPM
    and renders networking with NetworkManager.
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

        hosts = [Host.from_inventory(entry) for entry in inventory]
        ubuntu_hosts = [host for host in hosts if is_supported(host)]
        skipped = [host.name for host in hosts if not is_supported(host)]
        if skipped:
            print(f"== Skipping non-Ubuntu hosts: {', '.join(skipped)} ==")

        units = await gather_fact(ubuntu_hosts, NetworkdUnits)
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

    for host in ubuntu_hosts:
        print(f"== {host.name}: systemd_networkd.NetworkdUnits ==")
        print(json.dumps(units[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
