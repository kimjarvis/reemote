# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``firewalld.FirewalldPolicies`` fact on real RedHat hosts.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh); the
operation examples in this directory (e.g.
``examples/modules/firewalld/firewalld_zone.py``) drive the two-phase
execution model instead:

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
4. Gather ``FirewalldPolicies`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's raw records with
   ``json.dumps(..., indent=2)``.

``FirewalldPolicies`` is a reemote original (the baseline ships no firewalld
module): one shell round-trip enumerates ``firewall-cmd --get-policies``
and runs ``--info-policy`` for every name behind echo markers, keeping
each policy's target, ingress and egress zones, services, ports,
protocols, forward ports, masquerade flag and rich rules. Policies are
the modern firewalld object for filtering traffic *between* zones (an
ingress/egress zone pairing), increasingly replacing direct zone rules
for inter-zone flows; this fact is read-only visibility into them.

Version handling is built into the read: a daemon older than 0.9 does
not know ``--get-policies``, the wrapper's failure gate turns that
unclassifiable error into a clean zero, the marker loop never runs and
the fact reads ``{}`` -- so the same script is safe against older
daemons, and an empty mapping beside a running ``FirewalldStatus`` is
how a deploy detects "no policy support" versus "no policies
configured" (check the version field). The read is two-tier (the
module's privilege note): a permission-denied ``--get-policies`` first
retries under ``sudo -n``, then re-reads elevated through the
inventory's configured privilege, so a refused read is no longer
silently reported as "no policies". The ``permanent`` argument selects
the scope; this script reads the **permanent** configuration
(``permanent=True``), where policy objects are authored.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

Run it with::

    uv run python examples/modules/firewalld/firewalld_firewalld_policies.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldPolicies,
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
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans FirewalldPolicies.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. permanent=True selects the on-disk
        # configuration; an old daemon without policy support reads {}.
        policies = await gather_fact(hosts, FirewalldPolicies, permanent=True)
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
        # The library reports an unreachable host, a missing firewall-cmd, or a
        # failed fact command as a typed error whose message already names the
        # host. Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible. (A stopped daemon or an old daemon reads
        # {}; only a refusal the elevation cannot satisfy raises PrivilegeError.)
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: firewalld.FirewalldPolicies (permanent) ==")
        print(json.dumps(policies[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())