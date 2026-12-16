# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Refresh apk repository indexes as a standalone, stateless operation.

This usage example reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it, then runs ``apk.update`` on Alpine hosts. It
uses the default ``Host.from_inventory`` factory and therefore opens real
asyncssh connections: point ``--inventory`` at your own file to target your
machines.

Unlike ``apk.packages`` or the simulation-gated ``apk.upgrade``, ``apk.update``
has no idempotence gate. Every invocation yields ``apk update`` (or
``apk update --no-cache``) and reports a change, so a repeat also refreshes the
indexes. The first request exercises the default ``no_cache=False`` form, the
second ``no_cache=True`` bypassing ``/var/cache/apk``, and the third repeats the
``no_cache=True`` form to demonstrate that stateless behavior rather than
convergence. Sequence a refresh before package operations when newly published
repository metadata is required; it is not an implicit prefix of either
operation.

The requests carry ``doas=True`` because apk writes the root-owned package
cache. Stock Alpine has no ``sudo``; reemote's passwordless ``doas -n`` needs a
``permit nopass`` rule for the login user in ``/etc/doas.conf``. Every request
also carries ``when=is_alpine``, a stable guard over static inventory data, so
non-Alpine hosts skip the command without materializing the request. There is
no prior state to restore and no cleanup pass: the refresh only updates the
repository indexes. ``apk`` ships with Alpine, so the standalone
``provision_apk.py --inventory inventory.json --present True`` prerequisite is
an explicit no-op; only ``inventory_parser`` is imported from it. Pass
``--check`` to print the dry plan and stop without applying it.

Run it with::

    uv run python examples/modules/apk/apk_update.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The apk provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apk`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apk import inventory_parser


def is_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Alpine``."""
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Refresh indexes with default flags, with ``--no-cache``, then repeat."""
    yield op(
        apk.update,
        name="Refresh apk indexes",
        doas=True,
        when=is_alpine,
    )
    yield op(
        apk.update,
        name="Refresh apk indexes without cache",
        no_cache=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        apk.update,
        name="Refresh apk indexes again (always runs)",
        no_cache=True,
        doas=True,
        when=is_alpine,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Check, dry run",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prepare only: no command is sent, but the plan shows the refresh.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        # --check: stop after the dry plan; leave every host untouched.
        if args.check:
            return

        # Real run: all three refresh requests execute on eligible hosts.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
