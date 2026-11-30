# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``iptables.IptablesRulesOrdered`` fact on every inventory host.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on **every** inventory entry -- there is no ``when`` guard and no
   host-family filter. ``main`` provisions the ``iptables`` (and ``ipset``)
   binaries on all three families first, so the read reaches family-agnostic
   tooling that exists on every host and each contributes a result line.
4. Gather ``IptablesRulesOrdered`` on all hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's numbered rule list
   with ``json.dumps(..., indent=2)``.

Unlike the definition-dict ``IptablesRules`` fact, this one parses the
columnar ``iptables -t filter -L -n -v -x --line-numbers`` listing: each
entry carries the chain, the 1-based ``number`` that ``iptables -I`` and
``-D`` address, and the exact ``packets``/``bytes`` counters (``-x``
defeats the K/M scaling, so "is this DROP rule actually matching?" is
answerable without loss). ``-n`` keeps addresses numeric -- a fact never
blocks on DNS. Pass a table name and/or a chain name to ``gather_fact``
(``gather_fact(hosts, IptablesRulesOrdered, "nat", "PREROUTING")``) to
narrow the listing; the default reads every chain of ``filter``. Reading
the tables needs CAP_NET_ADMIN, so the read is two-tier: the login-user
command, a passwordless ``sudo -n`` retry, and -- when both are refused
-- an elevated re-read through the inventory's configured privilege
(``sudo_user``/``sudo_password``), so a password-sudo host reads the full
list instead of the empty ``[]`` an unprivileged login fell back to.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_iptables_rules_ordered.py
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
    IptablesRulesOrdered,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import provision_iptables


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install iptables (and ipset) on every host before the gather: the
        # read shells out to iptables-save/ip6tables-save (or ipset), a
        # family-agnostic binary the Alpine demo host ships without, so
        # provisioning first keeps the read from raising
        # CommandNotFoundError there.
        await provision_iptables(inventory)
        # No ``when`` guard and no family filter: gather on every inventory
        # host so each family contributes a result line.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every host concurrently: gather_fact
        # fans IptablesRulesOrdered.process out with asyncio.gather and returns
        # a host-name-keyed mapping. The table argument defaults to "filter"
        # and the chain argument to None (every chain); pass "nat" and/or a
        # chain name here to narrow the listing.
        rules = await gather_fact(hosts, IptablesRulesOrdered)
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
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: iptables.IptablesRulesOrdered ==")
        print(json.dumps(rules[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())