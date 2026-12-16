# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``hardware.DefaultIpv4Address`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/hardware/hardware_network_devices.py``, it reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of driving
the two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather the fact on **every** inventory host -- no ``when`` guard filters the
   list. ``gather_fact`` takes no ``when`` parameter of its own, and with every
   host eligible there is nothing to skip: the read is family-neutral shell
   text (or a plain ``/proc``/``/sys`` file), so hosts in the ``\"Alpine\"``,
   ``\"Ubuntu\"`` and ``\"RedHat\"`` families all answer it and no host is
   named on a ``== Skipped ... ==`` line.
4. Gather ``DefaultIpv4Address`` on every inventory host at once with the
   driver's ``gather_fact`` helper -- it fans the fact's ``process``
   coroutine out across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's record with
   ``json.dumps(..., indent=2)``.

``DefaultIpv4Address`` is a reemote original, the ``ansible_default_ipv4``
counterpart a ``/etc/hosts`` entry naming "this machine's own address" needs.
``Ipv4Addrs`` and ``NetworkDevices`` list every interface but carry no
routing semantics, so on a multi-homed host a control-side heuristic over
their listings can name the wrong one; this fact asks the kernel instead. It
runs
``ip -j route show default 2> /dev/null || ip route show default 2> /dev/null || route -n 2> /dev/null || true``
to find the interface carrying the default route and its gateway, then reads
the sibling ``NetworkDevices`` inventory to look that interface's own primary
IPv4 address up, and returns a ``DefaultIpv4AddressInfo`` record
``{address, mask_bits, interface, gateway}``. A default route whose interface
carries no IPv4 address still resolves with ``address`` ``None`` (the
interface and gateway are routing-table facts that survive an unrelated
address-lookup miss), and a host with no default route at all -- or with
neither ``ip`` nor ``route`` installed, every branch guarded -- reads as
``None``. An unreachable host or a failed command is a typed
``CommandError``/``HostConnectionError``, caught below.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

Run it with::

    uv run python examples/modules/hardware/hardware_default_ipv4_address.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    DefaultIpv4Address,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_hardware`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_hardware import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Gather every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out and none is skipped. Hosts in the
        # "Alpine", "Ubuntu" and "RedHat" families all answer the command with
        # their own machine's state.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans DefaultIpv4Address.process out with asyncio.gather and returns
        # a host-name-keyed mapping, so the routing-table and interface
        # reads on every host overlap instead of running one host at a time.
        default_ipv4 = await gather_fact(hosts, DefaultIpv4Address)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name). A
    # host with no default route prints as ``null`` -- the fact's documented
    # absent-record reading.
    for host in hosts:
        print(f"== {host.name}: hardware.DefaultIpv4Address ==")
        print(json.dumps(default_ipv4[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
