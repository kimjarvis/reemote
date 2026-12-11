# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.HostFqdn`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_hostname.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather the fact on **every** inventory host -- the read needs no ``when``
   guard. ``gather_fact`` takes no ``when`` parameter of its own, so a
   predicate could only ever have narrowed the host list before the fan-out;
   with nothing to exclude, every materialized host is connected and
   gathered. Hosts in the ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"``
   families all answer the same guarded command, and no name appears on a
   ``== Skipped ... ==`` line.
4. Gather ``HostFqdn`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's domain name string with
   ``json.dumps(..., indent=2)``.

``HostFqdn`` is an original reemote fact giving Ansible's ``ansible_fqdn``
parity: it runs ``hostname -f 2>/dev/null || uname -n`` and returns the
fully qualified domain name the machine reports for itself (e.g.
``web1.example.net``). The ``uname -n`` fallback answers on a host without a
resolvable domain -- where ``hostname -f`` exits non-zero, or the
``hostname`` binary is missing -- which is the same answer Ansible's fact
pipeline takes from ``ansible_nodename`` there. It differs from
``server.Hostname``, which mirrors the baseline's plain ``uname -n`` and
therefore answers the *short* name on a host whose FQDN differs.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_host_fqdn.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    HostFqdn,
    InventoryError,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry: the read needs no family guard,
        # so no host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans HostFqdn.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs the guarded probe and
        # returns the qualified name from its first output line.
        fqdn = await gather_fact(hosts, HostFqdn)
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
        print(f"== {host.name}: server.HostFqdn ==")
        print(json.dumps(fqdn[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
