# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather structured ``crontab.CronFileEntries`` from real hosts.

Each parsed entry includes the required system-cron ``user`` column. Normal
schedules expose five schedule fields, ``@daily``-style entries expose
``special_time``, environment assignments expose ``env``, and preceding
comments are attached to the following entry.

The elevation is family-aware, with no ``when`` guard: a stock Alpine image
ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the hosts are
gathered family by family, each group with its own escalator from the table
below, the spelling ``files_download_url.py`` establishes.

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

# The escalation tool per OS family: the read needs root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``gather_fact`` forwards its keyword arguments to every host it fans out
    to, so exactly one of ``sudo``/``doas``/``su`` is set per family here. An
    unknown family falls back to ``sudo``; the run-as user and any password
    stay in the inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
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
