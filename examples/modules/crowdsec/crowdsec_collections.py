# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reconcile the complete CrowdSec collection set.

``collections`` compares its desired tuple with ``CrowdSecCollections``. When
the sets differ it refreshes the Hub, installs missing collections, and removes
unrelated collections. Use ``collection`` instead when unrelated collections
must be left untouched. This example requests the SSH collection, prints a
dry-run plan, and applies it.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_collections.py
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

COLLECTIONS = ("crowdsecurity/sshd",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request the desired exact collection set."""
    yield op(
        crowdsec.collections,
        name="Reconcile CrowdSec collections",
        names=COLLECTIONS,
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
