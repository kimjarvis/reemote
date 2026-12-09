# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``pnpm.PnpmModulesUpToDate`` for one project on the demo hosts.

The inventory comes from ``inventory.json`` in the current working directory.
The fact compares ``pnpm-lock.yaml`` with the copy pnpm installed at
``node_modules/.pnpm/lock.yaml``. A true answer means the installed packages came
from the current lockfile; it does not prove package.json agrees with it.

The shared provisioner stages ``PROJECT_DIRECTORY`` and its manifest, so a fresh
host answers false -- nothing has been installed yet -- and the answer turns true
once the install example has written the lockfile copy. The example provisions the
pnpm client for consistency with the other pnpm examples, although this particular
fact only needs the POSIX ``cmp`` tool.

Ubuntu 22.04 never reaches the gather: its archive Node cannot install pnpm, so
the shared provisioner gates that release out and the example drops the host with
a ``== Skipped`` line first.

Run it with::

    uv run python examples/modules/pnpm/pnpm_modules_up_to_date.py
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
    PnpmModulesUpToDate,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import PROJECT_DIRECTORY, drop_blocked, provision_pnpm


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Keep the gather on the families where the example provisions pnpm."""
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        blocked = await provision_pnpm(inventory)
        inventory = drop_blocked(inventory, blocked)
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("== Skipped: " + ", ".join(skipped) + " ==")
        answers = await gather_fact(
            hosts, PnpmModulesUpToDate, PROJECT_DIRECTORY
        )
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: pnpm.PnpmModulesUpToDate ==")
        print(json.dumps(answers[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
