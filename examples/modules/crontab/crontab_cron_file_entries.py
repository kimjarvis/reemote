# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather structured ``crontab.CronFileEntries`` from real hosts.

Each parsed entry includes the required system-cron ``user`` column. Normal
schedules expose five schedule fields, ``@daily``-style entries expose
``special_time``, environment assignments expose ``env``, and preceding
comments are attached to the following entry.

The elevation is family-aware, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the hosts are
gathered family by family, each group with its own escalator from
``privilege_kwargs`` imported from the sibling provisioning helper.

**Host prerequisite.** The example assumes cron is already provisioned on every
host: run the standalone ``provision_crontab.py --inventory inventory.json
--present True`` first. The helper installs the family's cron package and starts
the daemon (``cron`` on Ubuntu, ``cronie``/``crond`` on RedHat, ``busybox-suid``
plus OpenRC ``crond`` on Alpine); this example does not provision it. There are
no host changes, so the script is read-only and has no ``--check`` switch.
Every opened connection is closed after the gather.

Run it with::

    uv run python examples/modules/crontab/crontab_cron_file_entries.py --inventory inventory.json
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

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crontab`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_crontab import inventory_parser, privilege_kwargs

CRON_FILE = "/etc/cron.d/backup"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather family by family: the escalator comes from the static family,
        # not from a fixed sudo=True that a sudo-less Alpine cannot honor.
        by_family: dict[str, list[Host]] = {}
        for host in hosts:
            by_family.setdefault(host.family, []).append(host)
        entries: dict[str, object] = {}
        for family, group in by_family.items():
            entries.update(
                await gather_fact(
                    group, CronFileEntries, CRON_FILE, **privilege_kwargs(family)
                )
            )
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
