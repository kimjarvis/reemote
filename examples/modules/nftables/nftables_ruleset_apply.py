# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate and atomically load inline and host-side nftables rulesets.

``nftables.ruleset`` first yields ``nft -c -f -`` and then ``nft -f -`` for an
inline ruleset. The default ``flush=False`` adds the declared demo table without
replacing tables, chains or rules managed by Docker, Podman, libvirt or
fail2ban. This operation is intentionally non-idempotent: every request
validates and loads the ruleset, so the deploy starts by removing any residue of
its three dedicated tables and uses a distinct table name for each ruleset.

The deploy exercises three paths: an inline ruleset validated before loading, a
host-side ``src=`` file staged with ``files.install`` and loaded with
``validate=True``, and an inline ruleset loaded with ``validate=False``.
``flush=True`` is deliberately not demonstrated: it prepends ``flush ruleset``
and would wipe every table on the host, including other software's firewall
state.

Every mutation is elevated with the family's own escalator -- ``sudo`` on
Ubuntu and RedHat, passwordless ``doas`` on Alpine -- spread from
``privilege_kwargs(host.family)``. All three reemote families are supported, so
every inventory host is managed without a family guard. The example assumes
nftables is already provisioned on its hosts: run the standalone
``provision_nftables.py --inventory inventory.json --present True`` first. It
does not install nftables itself.

The example undoes its own host changes: a cleanup deploy in a ``finally``
removes the three dedicated tables and the staged ruleset file with
``present=False``. ``--check`` stops after the dry plan and makes no host
changes.

Run it with::

    uv run python examples/modules/nftables/nftables_ruleset_apply.py --inventory inventory.json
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
    files,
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
SRC_TABLE = "reemote_src_demo"
NO_VALIDATE_TABLE = "reemote_nv_demo"
SRC_PATH = "/tmp/reemote-nftables-src.nft"

RULESET = """
table inet reemote_demo {
    chain input {
        type filter hook input priority filter; policy accept;
    }
}
"""

SRC_RULESET = """
table inet reemote_src_demo {
    chain src_input {
        type filter hook input priority filter; policy accept;
    }
}
"""

NO_VALIDATE_RULESET = """
table inet reemote_nv_demo {
    chain nv_input {
        type filter hook input priority filter; policy accept;
    }
}
"""


def deploy(host: Host) -> Generator[OperationRequest]:
    """Validate and load inline, host-side and unvalidated demo rulesets."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Remove any demo table residue before loading",
        table_name=DEMO_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove any source-table residue before loading",
        table_name=SRC_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove any unvalidated-table residue before loading",
        table_name=NO_VALIDATE_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.ruleset,
        name="Validate and load inline demo ruleset",
        ruleset=RULESET,
        flush=False,
        validate=True,
        **become,
    )
    yield op(
        files.install,
        name="Stage host-side ruleset file",
        content=SRC_RULESET,
        dest=SRC_PATH,
        mode="0644",
        **become,
    )
    yield op(
        nftables.ruleset,
        name="Validate and load host-side ruleset file",
        src=SRC_PATH,
        flush=False,
        validate=True,
        **become,
    )
    yield op(
        nftables.ruleset,
        name="Load inline demo ruleset without pre-validation",
        ruleset=NO_VALIDATE_RULESET,
        flush=False,
        validate=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the three demo tables and the staged host-side ruleset file."""
    become = privilege_kwargs(host.family)
    yield op(
        nftables.table,
        name="Remove inline demo ruleset table",
        table_name=DEMO_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove host-side ruleset table",
        table_name=SRC_TABLE,
        present=False,
        **become,
    )
    yield op(
        nftables.table,
        name="Remove unvalidated ruleset table",
        table_name=NO_VALIDATE_TABLE,
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove staged host-side ruleset file",
        path=SRC_PATH,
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
