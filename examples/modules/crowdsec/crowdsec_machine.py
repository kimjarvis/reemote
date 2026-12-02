# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enroll a CrowdSec Log Processor with its Local API.

``machine`` checks ``CrowdSecMachines`` before registration. On creation it sends
the password through a private temporary spool, reads it inside the remote
command, and removes the spool afterward; the password is absent from rendered
plans and logs. The generated credentials file is suppressed from stdout.

The example uses a demonstration password. Replace it with a value from your
secret manager before targeting real hosts. The deploy prints a dry-run plan and
then applies it.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_machine.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    crowdsec,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

DEMO_PASSWORD = "replace-this-demonstration-password"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the worker machine enrollment exists."""
    yield op(
        crowdsec.machine,
        name="Enroll Log Processor",
        machine_name="reemote-worker",
        password=DEMO_PASSWORD,
        sudo=True,
    )


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    _, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
