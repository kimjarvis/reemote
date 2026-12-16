# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create base and regular chains, reconcile them and remove them.

The deploy ensures ``inet reemote_demo`` exists, then creates an ``input`` base
chain with the standard filter hook and yields the same request twice to show
apply-phase idempotence. It also creates a regular ``helper`` chain (no hook
binding) and removes it with ``present=False``.

A ``forward_demo`` base chain exercises the three reconciliation paths: the
chain is created with ``policy="accept"``, its policy is changed in place to
``drop`` and back to ``accept`` with ``nft chain ... '{ policy ...; }'`` (so the
chain and its rules are not recreated), and its priority is then changed to
``mangle``, which forces the atomic delete-and-add replacement. The forward hook
is chosen deliberately: a brief drop policy there cannot cut the SSH session,
whereas an input-hook drop would lock the example out of the host.

Every mutation is elevated with the family's own escalator -- ``sudo`` on
Ubuntu and RedHat, passwordless ``doas`` on Alpine -- spread from
``privilege_kwargs(host.family)``. All three reemote families are supported, so
every inventory host is managed without a family guard. The example assumes
nftables is already provisioned on its hosts: run the standalone
``provision_nftables.py --inventory inventory.json --present True`` first. It
does not install nftables itself.

The deploy removes ``forward_demo`` and ``helper`` itself, and a cleanup deploy
in a ``finally`` drops the dedicated demo table with ``present=False`` so the
whole example is undone. ``--check`` stops after the dry plan and makes no host
changes.

Run it with::

    uv run python examples/modules/nftables/nftables_chain.py --inventory inventory.json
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
    """Create the chains, reconcile policy and binding, then remove them."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name=DEMO_TABLE,
        **become,
    )
    for label in ("Ensure input chain", "Ensure input chain again"):
        yield op(
            nftables.chain,
            name=label,
            chain_name="input",
            table=DEMO_TABLE,
            chain_type="filter",
            hook="input",
            priority="filter",
            policy="accept",
            **become,
        )
    for label in ("Ensure regular helper chain", "Ensure regular helper chain again"):
        yield op(
            nftables.chain,
            name=label,
            chain_name="helper",
            table=DEMO_TABLE,
            **become,
        )
    yield op(
        nftables.chain,
        name="Ensure forward demo chain",
        chain_name="forward_demo",
        table=DEMO_TABLE,
        chain_type="filter",
        hook="forward",
        priority="filter",
        policy="accept",
        **become,
    )
    yield op(
        nftables.chain,
        name="Drop forward demo policy in place",
        chain_name="forward_demo",
        table=DEMO_TABLE,
        chain_type="filter",
        hook="forward",
        priority="filter",
        policy="drop",
        **become,
    )
    yield op(
        nftables.chain,
        name="Restore forward demo policy in place",
        chain_name="forward_demo",
        table=DEMO_TABLE,
        chain_type="filter",
        hook="forward",
        priority="filter",
        policy="accept",
        **become,
    )
    yield op(
        nftables.chain,
        name="Change forward demo priority with atomic replace",
        chain_name="forward_demo",
        table=DEMO_TABLE,
        chain_type="filter",
        hook="forward",
        priority="mangle",
        policy="accept",
        **become,
    )
    yield op(
        nftables.chain,
        name="Remove forward demo chain",
        chain_name="forward_demo",
        table=DEMO_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.chain,
        name="Remove regular helper chain",
        chain_name="helper",
        table=DEMO_TABLE,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the dedicated demo table and every chain it still contains."""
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
