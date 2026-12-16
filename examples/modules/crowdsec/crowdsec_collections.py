# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reconcile CrowdSec collections with both operations.

``collections`` compares its desired tuple with ``CrowdSecCollections``. When
the sets differ it refreshes the Hub, installs missing collections, and removes
unrelated collections. ``collection`` is the singular companion: it changes only
the named collection and leaves unrelated ones untouched. This example requests
the SSH collection through ``collections`` -- an exact-set reconciliation -- and
then exercises both branches of ``collection`` by installing and removing a
second demo collection in the same deploy.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots the installed collection names from ``CrowdSecCollections`` before
planning so it can undo its own change. The restore pass runs from a ``finally``
after the apply attempt and reconciles the host back to its original exact set
-- reinstalling every collection the plural request removed and removing every
collection the demo added. Because the snapshot is the full original tuple,
unrelated collections are restored rather than left removed.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/crowdsec/crowdsec_collections.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CrowdSecCollections,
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
from crowdsec_example_common import gather_values, is_supported, run_example
from provision_crowdsec import inventory_parser, privilege_kwargs

# The plural operation's exact desired set, and the separate collection that the
# singular operation installs and then removes to exercise both branches.
COLLECTIONS = ("crowdsecurity/sshd",)
DEMO_COLLECTION = "crowdsecurity/nginx"

# The complete pre-demo collection name tuple per host, filled by ``main``.
# ``restore_deploy`` reads only this static snapshot, so its two phases agree,
# and offline it is empty -- the restore requests an empty collection set.
PREEXISTING_COLLECTIONS: dict[str, tuple[str, ...]] = {}


def _original_collections(host_name: str) -> tuple[str, ...]:
    """The pre-demo collection tuple for *host_name*, empty offline."""
    return PREEXISTING_COLLECTIONS.get(host_name, ())


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reconcile the exact set, then install and remove the demo collection.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first request replaces the installed set with ``COLLECTIONS``;
    the next two exercise ``collection(present=True)`` and
    ``collection(present=False)`` on a collection outside that set.
    """
    yield op(
        crowdsec.collections,
        name="Reconcile CrowdSec collections",
        names=COLLECTIONS,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        crowdsec.collection,
        name="Install the demo collection",
        collection_name=DEMO_COLLECTION,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        crowdsec.collection,
        name="Remove the demo collection",
        collection_name=DEMO_COLLECTION,
        present=False,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Reconcile each host back to its captured exact collection set.

    Branches only on ``PREEXISTING_COLLECTIONS`` -- the pre-demo snapshot of
    ``CrowdSecCollections`` -- so the restore pass stays deterministic across
    its phases. The plural operation computes the delta against the host's
    current set and is a fact-gated no-op once the set matches, so a host whose
    demo failed midway is still restored.
    """
    yield op(
        crowdsec.collections,
        name="Restore the original collection set",
        names=_original_collections(host.name),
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

    global PREEXISTING_COLLECTIONS
    installed = await gather_values(inventory, CrowdSecCollections)
    PREEXISTING_COLLECTIONS = {
        host: tuple(sorted(rows)) for host, rows in installed.items()
    }
    print("\n== Original collections (captured for the restore pass) ==")
    print(json.dumps(PREEXISTING_COLLECTIONS, indent=2, sort_keys=True))

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
