# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure nftables sets exist, replace changed definitions and remove one.

The deploy creates ``inet reemote_demo`` and an ``ipv4_addr`` interval set named
``trusted``. Repeating the set request is a no-op in apply. It then creates a
timed set named ``expiring`` with ``timeout="1h"`` and re-requests the same set
with ``timeout="30m"``: the definition differs, so the operation atomically
deletes and re-adds only that named set. A third set, ``ephemeral``, is created
and removed with ``present=False``; no whole-ruleset flush is performed.

Every mutation is elevated with the family's own escalator -- ``sudo`` on
Ubuntu and RedHat, passwordless ``doas`` on Alpine -- spread from
``privilege_kwargs(host.family)``. All three reemote families are supported, so
every inventory host is managed without a family guard. The example assumes
nftables is already provisioned on its hosts: run the standalone
``provision_nftables.py --inventory inventory.json --present True`` first. It
does not install nftables itself.

The example undoes its own host changes: a cleanup deploy in a ``finally``
drops the dedicated demo table with ``present=False``. ``--check`` stops after
the dry plan and makes no host changes.

Run it with::

    uv run python examples/modules/nftables/nftables_set.py --inventory inventory.json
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create sets, replace a changed timeout and remove a temporary set."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name=DEMO_TABLE,
        **become,
    )
    for label in ("Ensure trusted set", "Ensure trusted set again"):
        yield op(
            nftables.set,
            name=label,
            set_name="trusted",
            table=DEMO_TABLE,
            set_type="ipv4_addr",
            flags=("interval",),
            **become,
        )
    yield op(
        nftables.set,
        name="Ensure expiring set",
        set_name="expiring",
        table=DEMO_TABLE,
        timeout="1h",
        **become,
    )
    yield op(
        nftables.set,
        name="Replace expiring set with a shorter timeout",
        set_name="expiring",
        table=DEMO_TABLE,
        timeout="30m",
        **become,
    )
    yield op(
        nftables.set,
        name="Ensure ephemeral set",
        set_name="ephemeral",
        table=DEMO_TABLE,
        **become,
    )
    yield op(
        nftables.set,
        name="Remove ephemeral set",
        set_name="ephemeral",
        table=DEMO_TABLE,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the dedicated demo table and the sets it holds."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Remove demo table",
        table_name=DEMO_TABLE,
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
