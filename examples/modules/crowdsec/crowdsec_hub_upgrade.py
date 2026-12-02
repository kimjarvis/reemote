# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: upgrade outdated CrowdSec Hub items.

``hub_upgrade`` reads ``CrowdSecHubStatus`` and always yields ``cscli hub update``
so newly published items are discovered. It follows that with ``cscli hub upgrade``
only when at least one installed item already reports ``outdated``. The example
prints a dry-run plan and then applies it during a maintenance window.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_hub_upgrade.py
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
    """Request a Hub refresh and upgrade when needed."""
    yield op(crowdsec.hub_upgrade, name="Upgrade CrowdSec Hub", sudo=True)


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
