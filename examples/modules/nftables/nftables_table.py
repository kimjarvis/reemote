# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure dedicated nftables tables exist, converge and are removed.

The deploy creates ``inet reemote_demo`` and repeats the same request, so the
second is a no-op during apply. It also creates ``inet reemote_demo_extra`` and
removes it with ``present=False``, then creates ``ip reemote_demo_ip`` in the
non-default IPv4 family before removing that table again; together the requests
cover creation, idempotence, removal and a non-default family. No existing
table or rule is flushed.

Every mutation is elevated with the family's own escalator -- ``sudo`` on
Ubuntu and RedHat, passwordless ``doas`` on Alpine, which ships no ``sudo`` --
spread from ``privilege_kwargs(host.family)``. All three reemote families are
supported, so every inventory host is managed without a family guard. The
example assumes nftables is already provisioned on its hosts: run the
standalone ``provision_nftables.py --inventory inventory.json --present True``
first. It does not install nftables itself.

The example undoes its own host changes: a cleanup deploy in a ``finally``
removes the three dedicated tables with ``present=False`` (a table the deploy
already removed is a fact-gated no-op). Run the prepare phase to get a plan;
``--check`` stops after the plan and makes no host changes.

Run it with::

    uv run python examples/modules/nftables/nftables_table.py --inventory inventory.json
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
    nftables,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_nftables`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import run_example
from provision_nftables import inventory_parser, privilege_kwargs

DEMO_TABLE = "reemote_demo"
EXTRA_TABLE = "reemote_demo_extra"
IP_TABLE = "reemote_demo_ip"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise table creation, convergence, removal and a non-default family."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name=DEMO_TABLE,
        **become,
    )
    yield op(
        nftables.table,
        name="Ensure demo table again",
        table_name=DEMO_TABLE,
        **become,
    )
    yield op(
        nftables.table,
        name="Ensure temporary extra table",
        table_name=EXTRA_TABLE,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove temporary extra table",
        table_name=EXTRA_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Ensure IPv4-family demo table",
        table_name=IP_TABLE,
        family="ip",
        **become,
    )
    yield op(
        nftables.table,
        name="Remove IPv4-family demo table",
        table_name=IP_TABLE,
        family="ip",
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the dedicated tables this example can leave behind."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Remove demo table",
        table_name=DEMO_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove extra table if left behind",
        table_name=EXTRA_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove IPv4-family demo table if left behind",
        table_name=IP_TABLE,
        family="ip",
        present=False,
        **become,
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

    await run_example(inventory, deploy, check=args.check, cleanup=cleanup)


if __name__ == "__main__":
    asyncio.run(main())
