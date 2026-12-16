# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``firewalld.FirewalldZones`` fact on real RedHat hosts.

This is a *usage* example, not part of the library. Where
``examples/modules/firewalld/firewalld_zone.py`` drives reemote's two-phase
execution model (a deploy generator of operations run through ``run``),
this one reads a single **fact** directly over the same *real SSH
transport* (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_redhat`` reads only
   **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. Hosts outside the
   ``\"RedHat\"`` family are named on a
   ``== Skipped (when guard is_redhat): ... ==`` line and never connected.
4. Gather ``FirewalldZones`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's raw records with
   ``json.dumps(..., indent=2)``.

``FirewalldZones`` is a reemote original (the baseline ships no firewalld
module): it parses ``firewall-cmd --list-all-zones`` into a mapping of
zone name to the zone's *complete* configuration -- target, display text,
interfaces, sources, services, ports, protocols, masquerade, forward
ports, source ports, ICMP blocks and the rich rules verbatim (the
tab-indented rule lines real daemons print survive). This is the fact
every zone-membership operation compares against, so a deploy can read
exactly what the operations see.

The ``permanent`` argument is the point of this example: firewalld keeps
two configurations, and the script gathers **both** -- the runtime
(default, what the kernel is enforcing right now, where the ``(active)``
marker is meaningful) and the permanent (``permanent=True``, what the
next reload or reboot will apply). A zone present in only one scope, or
a port open at runtime but missing on disk, is drift; reading the two
mappings side by side is how a deploy spots it before ``firewalld.reload``
either persists or discards it. The reads are two-tier (the module's
privilege note): a passwordless ``sudo -n`` retry, then an elevated
re-read through the inventory's configured privilege when the login is
denied, so a refusal no longer reads as the empty ``{}``; a stopped
daemon still reads ``{}`` (real state, not a refusal).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

Run it with::

    uv run python examples/modules/firewalld/firewalld_firewalld_zones.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldZones,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_firewalld import SUPPORTED_FAMILIES, inventory_parser


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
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

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        # Two fan-outs, one per configuration scope: the runtime listing first
        # (the default), then the permanent listing with permanent=True. Each
        # gather_fact call overlaps the SSH round-trips across hosts; the two
        # calls share the already-open connections.
        runtime = await gather_fact(hosts, FirewalldZones)
        permanent = await gather_fact(hosts, FirewalldZones, permanent=True)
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible. (A stopped daemon reads {}; only a refusal the
        # elevation cannot satisfy raises PrivilegeError.)
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: firewalld.FirewalldZones (runtime) ==")
        print(json.dumps(runtime[host.name], indent=2))
        print(f"== {host.name}: firewalld.FirewalldZones (permanent) ==")
        print(json.dumps(permanent[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())