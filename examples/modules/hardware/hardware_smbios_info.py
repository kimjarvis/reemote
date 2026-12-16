# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``hardware.SmbiosInfo`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/hardware/hardware_dmi_info.py``, it reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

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
4. Gather ``SmbiosInfo`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's SMBIOS map with
   ``json.dumps(..., indent=2)``.

``SmbiosInfo`` is a reemote original (the baseline has no counterpart): it
runs ``dmidecode -q`` and maps each SMBIOS section's verbatim title
(``BIOS Information``, ``System Information``, ``Chassis Information``,
...) to its field dict -- manufacturer, product name, serial number,
BIOS version/release date and the decoded chassis ``Type`` label
(``Rack Mount Chassis``, ``Notebook``, ``Other``, ...) for asset tracking
and physical-vs-virtual branching. Note that ``dmidecode`` usually
requires *root*: when the direct read fails the fact retries through
``sudo -n dmidecode -q``, so it returns the full tables for a root login
or a user with passwordless (``NOPASSWD``) sudo for dmidecode. ``sudo -n``
never prompts, and the inventory's ``sudo_password`` is deliberately not
consulted -- any other host degrades to ``{}`` instead of raising. The
unprivileged ``DmiInfo`` sibling reads the same identity fields from
``/sys/class/dmi/id/`` without ``dmidecode``.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

Run it with::

    uv run python examples/modules/hardware/hardware_smbios_info.py --inventory inventory.json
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
    SmbiosInfo,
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
        # fans SmbiosInfo.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time.
        info = await gather_fact(hosts, SmbiosInfo)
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
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: hardware.SmbiosInfo ==")
        print(json.dumps(info[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())