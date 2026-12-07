# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``podman.PodmanSystemInfo`` fact from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory
and validated before any host is materialized. ``PodmanSystemInfo`` runs
``podman system info --format=json`` and returns the complete JSON object,
including host, storage and version information.

The demo hosts may ship no Podman, so the script first awaits
``provision_podman`` from the sibling ``provision_podman_runtime.py``,
which installs the package for each host's family, before gathering -- the
fact command itself then runs unprivileged as the inventory user.
Every connection is closed with
``aclose`` in a ``finally`` block, and results are printed in inventory order.

Run it with::

    uv run python examples/modules/podman/podman_podman_system_info.py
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
    PodmanSystemInfo,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman_runtime`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman_runtime import provision_podman


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install podman on every host first, so the fact command runs
        # against a real binary instead of exiting 127 (see
        # provision_podman_runtime.py).
        print("\n== Provisioning podman (provision_podman_runtime.py) ==")
        await provision_podman(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, PodmanSystemInfo)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: podman.PodmanSystemInfo ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
