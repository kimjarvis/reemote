# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather structured ``crontab.CronFileEntries`` from real hosts.

Each parsed entry includes the required system-cron ``user`` column. Normal
schedules expose five schedule fields, ``@daily``-style entries expose
``special_time``, environment assignments expose ``env``, and preceding
comments are attached to the following entry.

The inventory is read from ``inventory.json`` in the current working directory.
Every opened connection is closed after the gather.

Run it with::

    uv run python examples/modules/crontab/crontab_cron_file_entries.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    CronFileEntries,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

CRON_FILE = "/etc/cron.d/backup"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]
        entries = await gather_fact(hosts, CronFileEntries, CRON_FILE, sudo=True)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: crontab.CronFileEntries {CRON_FILE} ==")
        print(json.dumps(entries[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
