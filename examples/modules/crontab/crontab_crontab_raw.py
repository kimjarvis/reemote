# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the raw ``crontab.Crontab`` fact from real hosts.

This is a *usage* example, not part of the library. Like the other fact
examples in this directory it reads a single **fact** directly over the *real
SSH transport* (asyncssh) instead of driving the two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory and gather ``Crontab`` on every host at once
   with ``gather_fact``.
3. Print each host's raw table text as a JSON string.

``Crontab`` is the single read underlying the whole user-table namespace: it
runs ``crontab -l 2>/dev/null || true`` and returns the invoking user's whole
table verbatim, or ``""`` when the login user has no crontab or the host has no
``crontab`` binary. The guarded command means a missing table is an empty
string rather than an error, and because the text is returned raw every
environment assignment, comment and unrelated entry survives a round trip
through ``crontab.crontab``: the operation parses that text itself in Python
rather than reformatting the table through shell edits. The structured
``CrontabEntries`` companion parses the same read without issuing a second
shell.

The fact reads the invoking user's *own* table: which user that is follows the
SSH login, not an operation parameter. This example is therefore unprivileged
and sends no escalation flags, and the read is unguarded on every inventory
host. There are no host changes, so the script is read-only and has no
``--check`` switch.

**Host prerequisite.** The example assumes cron is already provisioned on every
host: run the standalone ``provision_crontab.py --inventory inventory.json
--present True`` first. The helper installs the family's cron package and starts
the daemon (``cron`` on Ubuntu, ``cronie``/``crond`` on RedHat, ``busybox-suid``
plus OpenRC ``crond`` on Alpine); this example does not provision it. Every
opened connection is closed after the gather.

Run it with::

    uv run python examples/modules/crontab/crontab_crontab_raw.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Crontab,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crontab`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_crontab import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front; the read is unguarded
        # because the guarded command degrades to an empty string everywhere.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across all hosts concurrently: gather_fact fans
        # Crontab.process out with asyncio.gather and returns a
        # host-name-keyed mapping of raw table text.
        crontabs = await gather_fact(hosts, Crontab)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: crontab.Crontab ==")
        print(json.dumps(crontabs[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
