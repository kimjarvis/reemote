# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: register a CrowdSec remediation bouncer.

``bouncer`` checks ``CrowdSecBouncers`` before adding the registration, so the
second run is a no-op. Set ``CROWDSEC_BOUNCER_API_KEY`` to the key to register;
creation requires a caller-supplied key because CrowdSec's generated key is printed
only once and reemote does not expose apply stdout. The key is uploaded through a
private temporary spool and is absent from plans and logs.

The deploy prints a dry-run plan and then applies against real SSH hosts. Review
the plan before running; CrowdSec must already be installed.

Run it with::

    CROWDSEC_BOUNCER_API_KEY=... uv run python examples/modules/crowdsec/crowdsec_bouncer.py
"""

import asyncio
import json
import os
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

API_KEY = os.environ.get("CROWDSEC_BOUNCER_API_KEY")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example bouncer registration exists."""
    yield op(
        crowdsec.bouncer,
        name="Register firewall bouncer",
        bouncer_name="reemote-firewall",
        api_key=API_KEY,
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
    if not API_KEY:
        raise SystemExit("CROWDSEC_BOUNCER_API_KEY must be set")
    asyncio.run(main())
