# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure the Smallstep service account and group exist.

The inventory is read from ``inventory.json``. The branch-free deploy requests
``step_ca.ensure_user`` twice, so the apply log shows creation followed by a
no-op. Account changes use the inventory's sudo or doas escalation method. The
demo hosts may ship no Smallstep binaries, so the harness first awaits
``provision_step_ca`` from the sibling ``provision_step_ca.py``, which installs
the pinned ``step`` and ``step-ca`` release assets before the dry run; the
account itself is this example's own subject and is never pre-created.

Run it with::

    uv run python examples/modules/step_ca/step_ca_ensure_user.py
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
    step_ca,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import provision_step_ca


def deploy(host: Host) -> Generator[OperationRequest]:
    for label in ("Ensure step account", "Ensure step account (again)"):
        yield op(
            step_ca.ensure_user, name=label,
            sudo=host.family != "Alpine", doas=host.family == "Alpine",
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("\n== Provisioning step_ca (provision_step_ca.py) ==")
        await provision_step_ca(inventory)
        plans, report, _ = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        assert report is None
        _, report, _ = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
