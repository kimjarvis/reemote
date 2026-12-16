# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.Users`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_user.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an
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
   families all answer the same command, and no name appears on a
   ``== Skipped ... ==`` line.
4. Gather ``Users`` on every inventory host at once with the driver's ``gather_fact``
   helper -- it fans the fact's ``process`` coroutine out across the
   inventory with ``asyncio.gather`` and returns a host-name-keyed mapping
   -- then print each host's user list with ``json.dumps(..., indent=2)``.

``Users`` mirrors the baseline's ``server.Users``: a shell loop joins each
``/etc/passwd`` entry with ``id``'s primary and secondary groups, the
``lastlog`` (``lastlogin`` on BSD) row and the shadow password hash, so a
deploy can audit who exists on a machine -- home, shell, groups, last
login -- before touching accounts. Each user's ``login_time`` is a
``datetime`` parsed from the raw ``lastlog`` timestamp (``None`` when the
user never logged in or the layout is unknown); ``datetime`` is not
JSON-serializable, so the print step renders it with ``isoformat()``.
Reading the password hash needs root -- as an unprivileged login user the
``password`` fields come back as ``""``.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_users.py --inventory inventory.json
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
    Users,
    gather_fact,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry: the read needs no family guard,
        # so no host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans Users.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs the passwd/id/lastlog/shadow
        # loop and parses each row into a username-keyed details dict.
        users = await gather_fact(hosts, Users)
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
    # Each login_time is a datetime, which is not JSON-serializable, so
    # render it as an ISO 8601 string.
    for host in hosts:
        print(f"== {host.name}: server.Users ==")
        printable = {
            name: {
                key: value.isoformat()
                if key == "login_time" and value is not None
                else value
                for key, value in info.items()
            }
            for name, info in users[host.name].items()
        }
        print(json.dumps(printable, indent=2))


if __name__ == "__main__":
    asyncio.run(main())