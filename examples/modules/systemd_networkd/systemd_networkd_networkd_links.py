# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdLinks`` fact on Ubuntu hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Materialize each entry into a plain ``Host`` and keep only the Ubuntu hosts,
   because the module is supported on the ``"Ubuntu"`` family only: Alpine runs
   OpenRC and has no ``networkctl``, and Enterprise Linux splits networkd into
   a separate RPM and renders networking with NetworkManager. Every other
   family is skipped and never contacted.
3. Gather ``NetworkdLinks`` on the remaining hosts at once and print each host's
   interface table as JSON.

``NetworkdLinks`` runs ``networkctl list --json=short`` and maps each interface
name to a ``NetworkdLinkInfo`` record: ``index``, ``type``, the daemon's
``administrative_state`` and the carrier-level ``operational_state``, the kernel
``up`` flag, the ``mac`` address, every ``addresses`` entry in CIDR form and the
``network_file`` the link matched. systemd encodes the hardware and protocol
addresses as octet arrays, so the fact renders them with the standard library
(``bc:24:11:ee:3a:04``, ``192.168.0.127/24``). A link whose ``NetworkFile`` points
under ``/run/systemd/network`` is configured by a netplan-generated unit rather
than one of the ``/etc/systemd/network`` files ``network_unit`` manages -- the
differences between the two reads are what a migration has to reconcile.

The ``up`` flag is what ``link_state`` reconciles against, so this is also the
fact to inspect before taking a link down over the session's own interface.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``networkctl list`` is readable unprivileged, so the gather needs no elevation
(the mutating ``networkctl`` actions do, and their requests carry ``sudo=True``).

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_links.py --inventory inventory.json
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
    NetworkdLinks,
    PrivilegeError,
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

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(f"== Skipping non-Ubuntu hosts: {', '.join(skipped)} ==")

        links = await gather_fact(hosts, NetworkdLinks)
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
        print(f"== {host.name}: systemd_networkd.NetworkdLinks ==")
        print(json.dumps(links[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
