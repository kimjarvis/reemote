# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdLinks`` fact on systemd hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory
   and validate it up front with ``validate_inventory``.
2. Await ``provision_systemd_networkd`` from the sibling
   ``provision_systemd_networkd.py``, which installs the client on the family
   that keeps it out of the ``systemd`` package (Enterprise Linux) and contacts
   nothing on the family that already ships it (Ubuntu).
3. Materialize each entry into a plain ``Host`` and keep only the systemd hosts,
   because a host without ``networkctl`` exits 127 and raises
   ``CommandNotFoundError`` rather than reading as an empty table.
4. Gather ``NetworkdLinks`` on the remaining hosts at once and print each host's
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

On Enterprise Linux the provisioning step turns an error into a run that
completes, but not into a populated table: ``networkctl`` declines to emit its
JSON document while ``systemd-networkd.service`` is stopped, the read is an
empty stdout, and the fact is ``{}`` -- which means "networkd owns no links on
this host", not "this host has no interfaces". The daemon is deliberately not
enabled or started -- see the helper's docstring for why a second network
manager beside NetworkManager is a connectivity risk, and why the examples that
*change* links or write unit files skip that family instead of provisioning it.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``networkctl list`` is readable unprivileged, so the gather needs no elevation
(the mutating ``networkctl`` actions do, and their requests carry ``sudo=True``).

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_links.py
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
from provision_systemd_networkd import provision_systemd_networkd


def is_systemd(host: Host) -> bool:
    """Host-list filter: the host runs systemd rather than OpenRC.

    Reads only static inventory data (``host.family``); the ``"Alpine"`` family
    has no ``networkctl`` at all. The ``"RedHat"`` family ships the client in a
    separate package, which the provisioning run above has just placed.
    """
    return host.family != "Alpine"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prerequisite run: NetworkdLinks shells out to `networkctl list`, an
        # unmasked read that exits 127 wherever the client is not installed.
        # Provision it first (idempotent, RedHat only, client only -- the daemon
        # stays stopped) so the gather below reads a real table on every host
        # the filter keeps.
        print("\n== Provisioning networkctl (provision_systemd_networkd.py) ==")
        await provision_systemd_networkd(inventory)

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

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
