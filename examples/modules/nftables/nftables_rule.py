# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Exercise comment-owned, computed and inserted nftables rules.

The deploy creates a dedicated demo table and base chain, then ensures a TCP
port 22 accept rule tagged ``reemote:ssh`` twice; the comment identifies the
rule for idempotent updates and handle-based deletion, and the second request is
a no-op in apply. A harmless rule on port 2525 tagged ``reemote:demo`` is added,
replaced with a drop statement under the same comment (the operation deletes the
matched handle and adds the new rule atomically) and removed with
``present=False``. A rule without a comment is added twice, matched by its
normalized expressions, and removed again; an inserted rule on port 2527
exercises ``position="insert"`` and is removed by expression match. No rule
drops port 22; the drop rules target only high ports or the documentation
source address ``192.0.2.2``.

Explicit ``handle=`` filtering needs a runtime handle, so the example uses the
handle-based deletion the operation performs internally for ``present=False``
instead of deleting an unrelated existing rule. Every mutation is elevated with
the family's own escalator -- ``sudo`` on Ubuntu and RedHat, passwordless
``doas`` on Alpine -- spread from ``privilege_kwargs(host.family)``. All three
reemote families are supported, so every inventory host is managed without a
family guard. The example assumes nftables is already provisioned on its hosts:
run the standalone ``provision_nftables.py --inventory inventory.json --present
True`` first. It does not install nftables itself.

The example undoes its own host changes: a cleanup deploy in a ``finally``
drops the dedicated demo table with ``present=False``. ``--check`` stops after
the dry plan and makes no host changes.

Run it with::

    uv run python examples/modules/nftables/nftables_rule.py --inventory inventory.json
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
SSH_RULE = "tcp dport 22 accept"
SSH_COMMENT = "reemote:ssh"
DEMO_COMMENT = "reemote:demo"
DEMO_RULE_ACCEPT = "tcp dport 2525 accept"
DEMO_RULE_DROP = "tcp dport 2525 drop"
PLAIN_RULE = "ip saddr 192.0.2.1 tcp dport 2526 accept"
INSERT_RULE = "ip saddr 192.0.2.2 tcp dport 2527 drop"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure, replace, insert and remove rules through every matching path."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Ensure demo table",
        table_name=DEMO_TABLE,
        **become,
    )
    yield op(
        nftables.chain,
        name="Ensure input chain",
        chain_name="input",
        table=DEMO_TABLE,
        chain_type="filter",
        hook="input",
        priority="filter",
        policy="accept",
        **become,
    )
    for label in ("Ensure SSH rule", "Ensure SSH rule again"):
        yield op(
            nftables.rule,
            name=label,
            chain="input",
            table=DEMO_TABLE,
            rule=SSH_RULE,
            comment=SSH_COMMENT,
            **become,
        )
    yield op(
        nftables.rule,
        name="Ensure comment-owned demo rule",
        chain="input",
        table=DEMO_TABLE,
        rule=DEMO_RULE_ACCEPT,
        comment=DEMO_COMMENT,
        **become,
    )
    yield op(
        nftables.rule,
        name="Replace comment-owned demo rule",
        chain="input",
        table=DEMO_TABLE,
        rule=DEMO_RULE_DROP,
        comment=DEMO_COMMENT,
        **become,
    )
    yield op(
        nftables.rule,
        name="Ensure replaced demo rule again",
        chain="input",
        table=DEMO_TABLE,
        rule=DEMO_RULE_DROP,
        comment=DEMO_COMMENT,
        **become,
    )
    yield op(
        nftables.rule,
        name="Remove comment-owned demo rule",
        chain="input",
        table=DEMO_TABLE,
        rule=DEMO_RULE_DROP,
        comment=DEMO_COMMENT,
        present=False,
        **become,
    )
    for label in ("Ensure plain rule", "Ensure plain rule again"):
        yield op(
            nftables.rule,
            name=label,
            chain="input",
            table=DEMO_TABLE,
            rule=PLAIN_RULE,
            **become,
        )
    yield op(
        nftables.rule,
        name="Remove plain rule",
        chain="input",
        table=DEMO_TABLE,
        rule=PLAIN_RULE,
        present=False,
        **become,
    )
    yield op(
        nftables.rule,
        name="Insert drop rule at the top of the chain",
        chain="input",
        table=DEMO_TABLE,
        rule=INSERT_RULE,
        position="insert",
        **become,
    )
    yield op(
        nftables.rule,
        name="Remove inserted rule",
        chain="input",
        table=DEMO_TABLE,
        rule=INSERT_RULE,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the dedicated demo table and its chain and rules."""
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
