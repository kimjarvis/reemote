# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``podman.PodmanQuadlets`` fact from a real inventory.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is contacted. This example
assumes Podman is already provisioned on the hosts: run the standalone
``provision_podman_runtime.py --inventory inventory.json --present True``
first. This example does not provision Podman itself and only imports utility
functions from that script.

``PodmanQuadlets`` runs ``podman quadlet list --format=json`` and returns each
quadlet's name, unit, path, status and application. The fact is read rootful,
escalated per family with ``sudo`` on Ubuntu/RedHat and passwordless ``doas`` on
Alpine; connections are closed after the gather and results are printed in
inventory order. Quadlet listing requires Podman 5.6.0 or newer and a systemd
host; an older CLI or the systemd-less Alpine image reports its own command
error.

Run it with::

    uv run python examples/modules/podman/podman_podman_quadlets.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PodmanQuadlets,
    PrivilegeError,
    validate_inventory,
)

# The podman provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_podman_runtime`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_podman_runtime import gather_podman_fact, inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    results: dict[str, object] = {}
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        results = await gather_podman_fact(inventory, PodmanQuadlets)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for entry in inventory:
        name = entry["host"]
        if name not in results:
            continue
        print(f"== {name}: podman.PodmanQuadlets ==")
        print(json.dumps(results[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
