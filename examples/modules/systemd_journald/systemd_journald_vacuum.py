# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune archived journals with ``systemd_journald.vacuum``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by ``when=is_supported``.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

**Host prerequisite.** systemd-journald ships in the baseline ``systemd``
package on Ubuntu and RedHat, so there is no supporting software to install:
the standalone ``provision_systemd_journald.py --inventory inventory.json
--present True`` is an explicit no-op. This example does not provision it.
Each request carries ``when=is_supported`` -- the guard admits only the Ubuntu
and RedHat families ``SUPPORTED_FAMILIES`` lists and skips other hosts, such as
the OpenRC Alpine host, which has no systemd-journald.

The example requests a 500 MiB ceiling, a 14-day maximum age and a limit of 20
archived journal files, one request per limit. ``vacuum`` reads
``JournaldDiskUsage`` for the size request and skips the command when current
usage is already within that limit; otherwise it runs
``journalctl --vacuum-size=500M``. The age and count limits are stateless because
the module exposes no archive inventory fact, so their requests always run
``journalctl --vacuum-time=14d`` and ``journalctl --vacuum-files=20``.

Vacuuming deletes eligible archived journal files and requires root, so the
requests are flagged ``sudo=True``. Vacuuming is irreversible -- deleted archive
files cannot be restored -- so the script runs no cleanup deploy; review the
dry-run plan (``--check`` stops after the plan) before applying. The offline
pytest suite imports the script and builds its requests but never connects.

Run it with::

    uv run python examples/modules/systemd_journald/systemd_journald_vacuum.py --inventory inventory.json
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
    format_log,
    format_plan,
    op,
    run,
    systemd_journald,
    validate_inventory,
)

# The systemd_journald provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_systemd_journald`` resolves
# whether the example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_journald import SUPPORTED_FAMILIES, inventory_parser


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same skip decision. These are the families ``provision_systemd_journald.py``
    supports; the OpenRC Alpine host has no systemd-journald, so the driver
    skips the request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Vacuum by size (fact-gated), age and file count."""
    yield op(
        systemd_journald.vacuum,
        name="Trim journald logs above 500M",
        size="500M",
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd_journald.vacuum,
        name="Delete journal archives older than 14 days",
        time="14d",
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd_journald.vacuum,
        name="Keep at most 20 journal archive files",
        files=20,
        sudo=True,
        when=is_supported,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
