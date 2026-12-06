# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enforce a read-only Ruff lint gate for ``src``.

The script reads and validates ``inventory.json`` and runs a two-phase deploy
containing ``ruff.check``. The operation gathers diagnostics and raises
``OperationError`` during preparation when any remain; a clean tree yields no
commands and reports ``ruff check passed``. The demo hosts ship no Ruff and no
source tree, so the script first awaits ``provision_ruff`` from the sibling
``provision_ruff.py`` -- which makes ``uv`` available, installs Ruff through it
and seeds a deliberately lint-clean ``src`` demo tree under the login home --
before deploying, so ``ruff check`` runs against a real binary over real sources
instead of exiting 127 or reporting an ``E902`` for a missing path.

Adjust ``PATHS`` for your application.

Run it with::

    uv run python examples/modules/ruff/ruff_check.py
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

PATHS = ("src",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Fail preparation if Ruff reports any remaining diagnostic."""
    yield op(ruff.check, name="Enforce Ruff lint gate", paths=PATHS)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``ruff check`` runs against a
        # real binary instead of exiting 127 (see provision_ruff.py).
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
