# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reconcile Smallstep configuration, secrets and data directories.

The inventory is read from ``inventory.json``. ``step_ca.ensure_directories``
sets owner/group and mode 0750. An existing password file is restricted to the
step account and mode 0400; no password is created or printed. The repeated
request demonstrates apply-phase idempotence.

Run it with::

    uv run python examples/modules/step_ca/step_ca_ensure_directories.py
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


def deploy(host: Host) -> Generator[OperationRequest]:
    for label in ("Ensure CA directories", "Ensure CA directories (again)"):
        yield op(
            step_ca.ensure_directories, name=label,
            password_file="/etc/step-ca/secrets/password.txt",
            sudo=host.family != "Alpine", doas=host.family == "Alpine",
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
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
