# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Apply Ruff's safe automatic lint fixes to ``src_demo``.

The script reads and validates ``inventory.json`` and runs a two-phase deploy.
``ruff.fix`` gathers JSON diagnostics first and emits ``ruff check --fix`` only
when a safe fix is applicable. Repeating the request demonstrates that the
second apply pass is a no-op after the first pass removes the fixable findings.
Unsafe fixes remain disabled.

The demo hosts ship no Ruff and no source tree, so the script first awaits
``provision_ruff`` from the sibling ``provision_ruff.py`` -- which makes ``uv``
available, installs Ruff through it and seeds a demo ``src_demo`` tree carrying
fixable ``F401`` and ``I001`` findings (an unused import and an unsorted import
block) -- before deploying, so ``ruff check --fix`` runs against a real binary
over real sources. The fixable tree is kept separate from the ``src`` tree the
read-only check gate reads, because Ruff's default rules already flag ``I001``.
Adjust ``PATHS`` for your application.

Run it with::

    uv run python examples/modules/ruff/ruff_fix.py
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    ruff,
    run,
    validate_inventory,
)

# The Ruff provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ruff`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import provision_ruff

PATHS = ("src_demo",)
SELECT = ("F401", "I001")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Apply safe fixes, then repeat to show the converged no-op."""
    yield op(
        ruff.fix,
        name="Apply safe Ruff fixes",
        paths=PATHS,
        select=SELECT,
    )
    yield op(
        ruff.fix,
        name="Re-run Ruff fixes (no-op)",
        paths=PATHS,
        select=SELECT,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``ruff check --fix`` runs
        # against a real binary instead of exiting 127 (see provision_ruff.py).
        print("\n== Provisioning ruff (provision_ruff.py) ==")
        await provision_ruff(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
