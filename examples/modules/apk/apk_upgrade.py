# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Upgrade all apk packages with a read-only simulation gate.

This usage example reads ``inventory.json`` from the current working directory,
validates it, then runs the same ``apk.upgrade`` request twice on Alpine hosts.
It uses the default ``Host.from_inventory`` factory and therefore opens real
asyncssh connections: edit the inventory to target your machines.

Before planning the real command, ``apk.upgrade`` reads the public
``ApkUpgradable`` fact, which runs ``apk upgrade --simulate``. Action rows mean
the upgrade is needed; a successful ``OK:`` footer with no action rows is a
no-op. If the fact returns ``None`` because the simulation has no ``OK`` footer,
the operation runs the real command anyway so apk reports its genuine failure.
The default keeps apk's normal version-selection rules; ``available`` would
additionally permit replacements, downgrades and removals.

The script yields the same request twice: in the prepare phase both plan as
changes, while the apply phase upgrades on the first and reports the second as
a no-op once the fresh per-step simulation sees a converged system. The real
upgrade carries ``doas=True`` because it writes the root-owned apk database.
Stock Alpine has no ``sudo``; reemote's passwordless ``doas -n`` needs a
``permit nopass`` rule for the login user in ``/etc/doas.conf``. Every request
also carries ``when=is_alpine``, a stable guard over static inventory data, so
non-Alpine hosts skip the command without materializing the request.

Run it with::

    uv run python examples/modules/apk/apk_upgrade.py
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
    """Upgrade twice, so the second apply-phase request converges to a no-op."""
    yield op(apk.upgrade, name="Upgrade apk packages", doas=True, when=is_alpine)
    yield op(
        apk.upgrade,
        name="Re-run apk upgrade (no-op when converged)",
        doas=True,
        when=is_alpine,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prepare only: the read-only simulation runs, but no upgrade is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: the first request upgrades, the second re-simulates.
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
