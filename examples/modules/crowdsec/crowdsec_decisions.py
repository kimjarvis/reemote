# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: add and remove one CrowdSec decision.

The deploy is branch-free: ``decision`` reads ``CrowdSecDecisions`` in both
phases and yields a command only when the requested presence differs. This
example adds a temporary manual ban, prints a dry-run plan, applies it, and
prints the log. Change ``present=False`` in the deploy to remove the decision.
CrowdSec must already be installed and accessible with ``sudo``.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_decisions.py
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request one temporary ban, independent of host state."""
    yield op(
        crowdsec.decision,
        name="Manual CrowdSec ban",
        ip="192.0.2.10",
        duration="4h",
        reason="reemote demonstration",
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
