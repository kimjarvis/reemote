# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Upgrade all apk packages with a read-only simulation gate.

This usage example reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it, then runs ``apk.upgrade`` requests on Alpine
hosts. It uses the default ``Host.from_inventory`` factory and therefore opens
real asyncssh connections: point ``--inventory`` at your own file to target
your machines.

Before planning the real command, ``apk.upgrade`` reads the public
``ApkUpgradable`` fact, which runs ``apk upgrade --simulate``. Action rows mean
the upgrade is needed; a successful ``OK:`` footer with no action rows is a
no-op. If the fact returns ``None`` because the simulation has no ``OK`` footer,
the operation runs the real command anyway so apk reports its genuine failure.
The default keeps apk's normal version-selection rules; ``available``
additionally permits replacements, downgrades and removals, while
``no_cache`` and ``no_scripts`` reach both the simulation and the real command.

The script yields the default request twice -- in the prepare phase both plan as
changes, while the apply phase upgrades on the first and reports the second as
a no-op once the fresh per-step simulation sees a converged system -- then
reconciles with ``available=True, no_cache=True, no_scripts=True``, which
exercises all three flags on the simulation (normally a no-op after
convergence). The real upgrade carries ``doas=True`` because it writes the
root-owned apk database. Stock Alpine has no ``sudo``; reemote's passwordless
``doas -n`` needs a ``permit nopass`` rule for the login user in
``/etc/doas.conf``. Every request also carries ``when=is_alpine``, a stable
guard over static inventory data, so non-Alpine hosts skip the command without
materializing the request.

A whole-system upgrade is genuinely irreversible: it replaces installed package
versions and there is no cleanup pass that can restore the prior ones. ``apk``
ships with Alpine, so the standalone ``provision_apk.py --inventory
inventory.json --present True`` prerequisite is an explicit no-op; only
``inventory_parser`` is imported from it. Pass ``--check`` to print the dry plan
and stop without applying it.

Run it with::

    uv run python examples/modules/apk/apk_upgrade.py --inventory inventory.json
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
    """Upgrade twice, then exercise the flagged reconciliation form."""
    yield op(apk.upgrade, name="Upgrade apk packages", doas=True, when=is_alpine)
    yield op(
        apk.upgrade,
        name="Re-run apk upgrade (no-op when converged)",
        doas=True,
        when=is_alpine,
    )
    yield op(
        apk.upgrade,
        name="Reconcile with repositories (flagged simulation)",
        available=True,
        no_cache=True,
        no_scripts=True,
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

        # Prepare only: the read-only simulation runs, but no upgrade is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        # --check: stop after the dry plan; leave every host untouched.
        if args.check:
            return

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
