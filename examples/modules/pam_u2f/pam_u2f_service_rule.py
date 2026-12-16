# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather ``pam_u2f.PamServiceU2fRule`` for PAM services.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
checks for an active ``auth`` rule naming ``pam_u2f.so`` in the default
``/etc/pam.d/sudo`` stack plus a non-default ``service`` with the default
``pam_dir`` (``/etc/pam.d``), whose service file is absent (which returns
false). Comments and rules for other PAM
module types do not count. Results are printed in inventory order as JSON. It
is read-only: the gather changes nothing and the connections are closed in
``finally``.

This example assumes pam-u2f is already provisioned on its hosts: run the
standalone ``provision_pam_u2f.py --inventory inventory.json --present True``
first. It does not install pam-u2f itself. The fact is elevated per family
through ``privilege_kwargs`` (``sudo`` on Ubuntu and RedHat). The ``service``
argument names the PAM stack to inspect, not the escalation tool. This example
targets the ``Ubuntu`` and ``RedHat`` families only, so hosts outside those
families (including Alpine) are filtered out with ``is_supported``, named on a
``== Skipped (when guard is_supported): ... ==`` line and never connected.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_service_rule.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    PamServiceU2fRule,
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

DEMO_SERVICE = "reemote-example"
PAM_DIR = "/etc/pam.d"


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
        default = await gather_values(inventory, PamServiceU2fRule)
        demo = await gather_values(
            inventory,
            PamServiceU2fRule,
            service=DEMO_SERVICE,
            pam_dir=PAM_DIR,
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
        print(f"== {name}: PamServiceU2fRule ==")
        print(json.dumps(default[name], indent=2))
        print(f"== {name}: PamServiceU2fRule[{DEMO_SERVICE}] ==")
        print(json.dumps(demo[name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
