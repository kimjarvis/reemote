# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the nftables demo state after the nftables examples.

This is a *usage* example, not part of the library. It is the boundary teardown
twin of ``provision_nftables.py``, the script the sweep runs when it leaves
``examples/modules/nftables/``. What that directory's examples actually leave
behind is one ruleset object, not a package: every mutating script here creates
and reconciles ``inet reemote_demo`` -- its ``input`` base chain, the
``reemote:ssh`` rule, the ``trusted`` set and its elements -- and none of them
deletes it, so the table stays live in the kernel until something takes it down.
One fact-gated removal request reverses the whole transaction, because deleting
an nftables table drops the chains, sets and rules contained in it with it::

    nft delete table inet reemote_demo    # only if that table exists

The package needs no step, and this is the base-image rule of the sweep
contract: both demo families' baselines already ship ``nftables`` (the
provisioner's own install is a fact-gated no-op there, see
``provision_nftables.NFTABLES_PACKAGES``), so purging it would remove
image-owned tooling the host had before this directory ever ran -- and other
namespaces (the fail2ban nftables actions, the articles' firewall demos) expect
``nft`` to be present. Nothing was ever persisted either: the examples only
issue ``nft`` commands and never write ``/etc/nftables.conf`` or a services
file, so there is no config to hand back. A converged host with no demo table
plans no change and sends no command.

Like the provisioner's table, there is no ``"Alpine"`` entry: that family is
guarded out of this namespace by ``is_nftables_host``, so its hosts are neither
connected nor sent an ``nft`` command by anything here.

The module is runnable on its own::

    uv run python examples/modules/nftables/deprovision_nftables.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    nftables,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import NFTABLES_FAMILIES, privilege_kwargs

# The one table every script in this directory owns. The fact examples only
# read; the operation examples all create or mutate inside this inet table
# (``nftables.table``'s default family), so removing it hands the ruleset state
# back exactly.
DEMO_TABLE = "reemote_demo"


def remove_demo_table(host: Host) -> Generator[OperationRequest]:
    """Delete ``inet reemote_demo`` and everything inside it (fact-gated)."""
    yield op(
        nftables.table,
        name="Remove demo table",
        table_name=DEMO_TABLE,
        present=False,
        **privilege_kwargs(host.family),
    )


async def deprovision_nftables(inventory: list[dict[str, Any]]) -> None:
    """Take the demo ruleset state back down on every supported host.

    The mirror of the directory's mutations: one ``run`` over the entries whose
    family ``provision_nftables`` knows, driving the table removal above.
    Unknown families are never contacted. Same error contract as the
    provisioner: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing ``nft``
    command. Prints nothing -- the caller owns the output.
    """
    supported = [entry for entry in inventory if entry.get("family") in NFTABLES_FAMILIES]
    if not supported:
        return
    await run(supported, remove_demo_table)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in NFTABLES_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning nftables demo state on: {', '.join(hosts)} ==")
    try:
        await deprovision_nftables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        "== demo table removed (ruleset back to its pre-example state, "
        "nftables package kept) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
