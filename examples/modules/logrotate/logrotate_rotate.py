# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: force an immediate logrotate run on a real inventory.

The inventory is read from ``inventory.json`` in the current working directory.
``logrotate.rotate`` is intentionally non-idempotent and runs
``logrotate -vf /etc/logrotate.conf``: it rotates eligible logs immediately,
compresses or removes old archives and updates the state file. Use it only on
hosts where an immediate rotation is intended. Privileged execution uses sudo on
ordinary hosts and doas on Alpine. The demo hosts may ship no logrotate, so the
harness first awaits ``provision_logrotate`` from the sibling
``provision_logrotate.py``, which installs the family's own package -- and with
it the ``/etc/logrotate.conf`` this command reads -- before the dry run.

Run it with::

    uv run python examples/modules/logrotate/logrotate_rotate.py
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
    logrotate,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_logrotate import provision_logrotate


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        logrotate.rotate,
        name="Force logrotate now",
        config_file="/etc/logrotate.conf",
        sudo=host.family != "Alpine",
        doas=host.family == "Alpine",
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("\n== Provisioning logrotate (provision_logrotate.py) ==")
        await provision_logrotate(inventory)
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
