# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile the members of an nftables interval set.

The deploy ensures the demo table and ``trusted`` set exist, then adds two RFC
5737 documentation ranges with ``exclusive=True`` and repeats the same request,
which is a no-op during apply. It then exercises both reconciliation branches:
shrinking the exclusive request to ``192.0.2.0/24`` deletes ``10.0.0.0/8``; a
non-exclusive request for ``198.51.100.0/24`` adds that range while keeping the
existing member; and a final exclusive request for ``10.0.0.0/8`` and
``192.0.2.0/24`` adds ``10.0.0.0/8`` and deletes ``198.51.100.0/24`` in one
batched transaction while keeping ``192.0.2.0/24``. Tuple arguments keep
requests hashable and the set definition is never replaced.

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

    uv run python examples/modules/nftables/nftables_set_elements.py --inventory inventory.json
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
    """Add, shrink, add-only and batched add/delete set membership."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name=DEMO_TABLE,
        **become,
    )
    yield op(
        nftables.set,
        name="Ensure trusted set",
        set_name="trusted",
        table=DEMO_TABLE,
        set_type="ipv4_addr",
        flags=("interval",),
        **become,
    )
    for label in ("Reconcile trusted members", "Reconcile trusted members again"):
        yield op(
            nftables.set_elements,
            name=label,
            set_name="trusted",
            table=DEMO_TABLE,
            elements=("10.0.0.0/8", "192.0.2.0/24"),
            exclusive=True,
            **become,
        )
    yield op(
        nftables.set_elements,
        name="Shrink trusted members exclusively",
        set_name="trusted",
        table=DEMO_TABLE,
        elements=("192.0.2.0/24",),
        exclusive=True,
        **become,
    )
    yield op(
        nftables.set_elements,
        name="Add a member without removing existing ones",
        set_name="trusted",
        table=DEMO_TABLE,
        elements=("198.51.100.0/24",),
        exclusive=False,
        **become,
    )
    yield op(
        nftables.set_elements,
        name="Add and delete trusted members in one transaction",
        set_name="trusted",
        table=DEMO_TABLE,
        elements=("10.0.0.0/8", "192.0.2.0/24"),
        exclusive=True,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the dedicated demo table and its set membership."""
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
