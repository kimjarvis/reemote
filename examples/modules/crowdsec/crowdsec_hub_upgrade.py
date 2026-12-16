# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: upgrade outdated CrowdSec Hub items.

``hub_upgrade`` reads ``CrowdSecHubStatus`` and always yields ``cscli hub update``
so newly published items are discovered. It follows that with ``cscli hub upgrade``
only when at least one installed item already reports ``outdated``. The example
prints a dry-run plan and then applies it during a maintenance window.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. The request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validates it up front with ``validate_inventory``. The
operation is irreversible: the refresh updates the shared Hub index and an
upgrade replaces pre-existing installed items, so there is no restore pass and
the example makes no cleanup run.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/crowdsec/crowdsec_hub_upgrade.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    OperationRequest,
    crowdsec,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crowdsec_example_common import is_supported, run_example
from provision_crowdsec import inventory_parser, privilege_kwargs


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request a Hub refresh and upgrade when needed."""
    yield op(
        crowdsec.hub_upgrade,
        name="Upgrade CrowdSec Hub",
        when=is_supported,
        **privilege_kwargs(host.family),
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    await run_example(inventory, deploy, check=args.check)


if __name__ == "__main__":
    asyncio.run(main())
