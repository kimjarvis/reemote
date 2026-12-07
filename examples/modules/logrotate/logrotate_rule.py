# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage one logrotate drop-in rule from typed parameters.

The inventory is read from ``inventory.json`` in the current working directory.
The branch-free deploy requests the same rule twice, so the apply log shows the
spool/validate/install sequence followed by a no-op. The rule targets
``/var/log/myapp/*.log``; create that application's log directory and service
before running this example. Writes use sudo on ordinary hosts and doas on Alpine.
The demo hosts may ship no logrotate, so the harness first awaits
``provision_logrotate`` from the sibling ``provision_logrotate.py``, which
installs the family's own package -- and with it ``/etc/logrotate.conf`` --
before the dry run.

Run it with::

    uv run python examples/modules/logrotate/logrotate_rule.py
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
    for label in ("Install myapp logrotate rule", "Ensure myapp rule (again)"):
        yield op(
            logrotate.rule,
            name=label,
            paths=("/var/log/myapp/*.log",),
            config_file="/etc/logrotate.d/myapp",
            frequency="daily",
            rotate=14,
            compress=True,
            delaycompress=True,
            missingok=True,
            notifempty=True,
            sharedscripts=True,
            postrotate="systemctl reload myapp.service >/dev/null 2>&1 || true",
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
