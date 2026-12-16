# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamU2fMappings`` without changing the host.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
groups centralized credential lines from the default ``/etc/u2f_mappings`` plus
an absent non-default authfile by username. Credentials contain public
authentication material, never private keys. An absent or unreadable file
produces an empty object; the non-default path exercises the fact's
``authfile`` argument and the empty result together. Results are printed in
inventory order as JSON. It is read-only: the gather changes nothing and the
connections are closed in ``finally``.

This example assumes pam-u2f is already provisioned on its hosts: run the
standalone ``provision_pam_u2f.py --inventory inventory.json --present True``
first. It does not install pam-u2f itself. The fact is elevated per family
through ``privilege_kwargs`` (``sudo`` on Ubuntu and RedHat) because the file
is root-owned. This example targets the ``Ubuntu`` and ``RedHat`` families
only, so hosts outside those families (including Alpine) are filtered out with
``is_supported``, named on a
``== Skipped (when guard is_supported): ... ==`` line and never connected.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_mappings.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    PamU2fMappings,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pam_u2f`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_example_common import gather_values, is_supported
from provision_pam_u2f import inventory_parser

DEFAULT_AUTHFILE = "/etc/u2f_mappings"
DEMO_AUTHFILE = "/etc/reemote-example-u2f_mappings"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        if not any(is_supported(host) for host in all_hosts):
            print(
                "\n== Skipped: no Ubuntu or RedHat host in the inventory, "
                "so no pam-u2f fact reads =="
            )
            return
        default = await gather_values(inventory, PamU2fMappings)
        demo = await gather_values(
            inventory, PamU2fMappings, authfile=DEMO_AUTHFILE
        )
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for name in default:
        print(f"== {name}: PamU2fMappings ==")
        print(json.dumps(default[name], indent=2))
        print(f"== {name}: PamU2fMappings[{DEMO_AUTHFILE}] ==")
        print(json.dumps(demo[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
