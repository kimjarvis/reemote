# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``iptables.IptablesPersistence`` fact on every inventory host.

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
4. Gather ``IptablesPersistence`` on all hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's synced/drifted bool
   with ``json.dumps(..., indent=2)``.

The fact answers "would the on-disk snapshot reproduce the live rules
after a reboot?": it compares the live ``iptables-save`` output against
the snapshot file (default ``/etc/iptables/rules.v4``, the
iptables-persistent location; pass another path to ``gather_fact``) with
comment lines stripped on both sides -- the save header's timestamp
changes every run, so raw equality would always drift. ``True`` means
synced; an absent file or any difference reads ``False``. The live read is
two-tier like the other table facts (the module's privilege note): a login
denied at both the direct attempt and passwordless ``sudo -n`` re-reads
elevated through the inventory's configured privilege, so a password-sudo
host gets a truthful comparison instead of the ``False`` a masked empty read
used to produce; a refusal the elevation cannot satisfy raises
``PrivilegeError``. ``iptables.save`` reads this same fact to skip the write
when the snapshot already matches.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_iptables_persistence.py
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
    IptablesPersistence,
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
        # fans IptablesPersistence.process out with asyncio.gather and returns
        # a host-name-keyed mapping. The path argument defaults to
        # /etc/iptables/rules.v4; pass another snapshot path here to compare
        # against a different persistence file.
        synced = await gather_fact(hosts, IptablesPersistence)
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
        print(f"== {host.name}: iptables.IptablesPersistence ==")
        print(json.dumps(synced[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())