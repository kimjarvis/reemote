# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Format ``src`` with Ruff and repeat the request to show idempotence.

The script reads and validates ``inventory.json`` and runs a two-phase deploy.
``ruff.format`` gathers a formatting diff first, yields ``ruff format`` only
when files differ, and reports a no-op once the formatter has converged. The demo
hosts ship no Ruff and no source tree, so the script first awaits
``provision_ruff`` from the sibling ``provision_ruff.py`` -- which makes ``uv``
available, installs Ruff through it and seeds a demo ``src`` tree with a
single-quoted string the formatter rewrites -- before deploying, so ``ruff
format`` runs against a real binary over real sources. Adjust ``PATHS`` for your
application.

Run it with::

    uv run python examples/modules/ruff/ruff_format.py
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
    """Format the source tree, then repeat to show the converged no-op."""
    yield op(ruff.format, name="Format Python sources", paths=PATHS)
    yield op(ruff.format, name="Re-run formatter (no-op)", paths=PATHS)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install uv and Ruff on every host first, so ``ruff format`` runs against
        # a real binary instead of exiting 127 (see provision_ruff.py).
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
