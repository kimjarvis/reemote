# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Refresh apk repository indexes as a standalone, stateless operation.

This usage example reads ``inventory.json`` from the current working directory,
validates it, then runs ``apk.update`` twice with ``no_cache=True`` on Alpine
hosts. It uses the default ``Host.from_inventory`` factory and therefore opens
real asyncssh connections: edit the inventory to target your machines.

Unlike ``apk.packages`` or the simulation-gated ``apk.upgrade``, ``apk.update``
has no idempotence gate. Every invocation yields ``apk update --no-cache`` and
reports a change, so the second request also refreshes the indexes. Sequence a
refresh before package operations when newly published repository metadata is
required; it is not an implicit prefix of either operation.

The requests carry ``doas=True`` because apk writes the root-owned package
cache. Stock Alpine has no ``sudo``; reemote's passwordless ``doas -n`` needs a
``permit nopass`` rule for the login user in ``/etc/doas.conf``. Every request
also carries ``when=is_alpine``, a stable guard over static inventory data, so
non-Alpine hosts skip the command without materializing the request.

Run it with::

    uv run python examples/modules/apk/apk_update.py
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


def is_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Alpine``."""
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Refresh indexes twice, demonstrating the stateless change contract."""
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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prepare only: no command is sent, but the plan shows the refresh.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: both refresh requests execute on eligible hosts.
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
