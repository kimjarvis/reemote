# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd_networkd.NetworkdUnitFile`` fact on Ubuntu hosts.

This is a *usage* example, not part of the library. Like
``examples/modules/sysctl/sysctl_sysctl_file.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is connected.
2. Materialize each entry into a plain ``Host`` and keep only the Ubuntu hosts
   -- the module is supported on the ``"Ubuntu"`` family only, and
   ``gather_fact`` has no ``when`` guard, so the filter happens before the
   fan-out and every skipped host is never connected.
3. Gather ``NetworkdUnitFile`` on the guarded hosts at once, passing the unit
   path as the fact's argument, then print each host's file text verbatim
   (``<absent>`` when the file does not exist).

``NetworkdUnitFile`` returns the **raw text** of one unit file, or ``None`` when
the file is absent. The shell prints a marker line before the ``cat``'d content
only when ``test -e`` passes, so an existing-but-empty file reads as ``""``
rather than being confused with a missing one, and the trailing newline survives
(no line splitting happens on this path). This is the fact ``network_unit``
compares its desired content against byte for byte, and a public read for any
single unit path -- the ``/run/systemd/network`` copy netplan generated is as
reachable as the ``/etc/systemd/network`` file the operations write, which is
exactly how to diff an admin override against its source. For the list of every
managed file with its mode, see the companion
``systemd_networkd_networkd_units.py`` example.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

Every host's connection is closed with ``aclose`` once the facts are gathered.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_networkd_unit_file.py --inventory inventory.json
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
    NetworkdUnitFile,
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

# The volatile unit netplan generated for the primary interface. Any path works
# -- the fact is not restricted to the managed directory.
UNIT_PATH = "/run/systemd/network/10-netplan-eth0.network"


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
            print(
                "\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " =="
            )
        # The path argument is forwarded to ``process`` verbatim and shell-quoted
        # there, so a name carrying a space or a metacharacter stays one token.
        contents = await gather_fact(hosts, NetworkdUnitFile, UNIT_PATH)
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
        print(f"== {host.name}: systemd_networkd.NetworkdUnitFile({UNIT_PATH}) ==")
        content = contents[host.name]
        print("<absent>" if content is None else content, end="")


if __name__ == "__main__":
    asyncio.run(main())
