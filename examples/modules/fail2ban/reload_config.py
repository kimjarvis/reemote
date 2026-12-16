# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload the sshd jail and then every fail2ban jail configuration.

The script dry-runs and then applies two stateless ``reload_config`` requests:
the first scopes the reload to ``jail="sshd"``, the second omits ``jail`` so
``fail2ban-client reload`` reloads every jail. Both requests carry
``when=is_supported``, the three families fail2ban serves (``Ubuntu``,
``RedHat`` and ``Alpine``), and elevate with the family's own tool -- ``sudo``
on Ubuntu and RedHat, passwordless ``doas`` on Alpine -- spread from
``privilege_kwargs(host.family)``.

This example assumes fail2ban is already provisioned on its hosts: run the
standalone ``provision_fail2ban.py --inventory inventory.json --present True``
first. It does not install fail2ban, enable the ``sshd`` jail or start the
service itself.

Apply configuration changes with the files module first: the reload is the
unconditional half an operator sends after editing a filter or a jail by hand.
Reloading changes no persistent host state, so there is no undo pass.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/fail2ban/reload_config.py --inventory inventory.json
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
    fail2ban,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fail2ban`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import is_supported, run_example
from provision_fail2ban import inventory_parser, privilege_kwargs

# The jail the provisioner enables; the second request omits the jail to cover
# the global reload branch too.
JAIL_NAME = "sshd"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Describe the fail2ban runtime changes for one host."""
    yield op(
        fail2ban.reload_config,
        name="Reload sshd jail",
        jail=JAIL_NAME,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        fail2ban.reload_config,
        name="Reload all jails",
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
