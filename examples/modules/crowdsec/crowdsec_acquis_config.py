# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install CrowdSec acquisition YAML with spool-and-install.

``acquis_config`` reads the current raw file through
``CrowdSecAcquisConfigFile`` and yields nothing when it already matches. A change
uploads the complete YAML to a destination-derived temporary spool as the login
user, then installs it under ``sudo`` and reloads CrowdSec. The transfer never
elevates; the install and reload do.

The IO stream is a module-level constant so it is rewound and identical in the
prepare and apply phases. The deploy prints a dry-run plan and then applies it.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_acquis_config.py
"""

import asyncio
import io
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

ACQUIS_CONTENT = io.BytesIO(b"filenames:\n  - /var/log/auth.log\n  - /var/log/syslog\n")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request the acquisition configuration and reload on change."""
    yield op(
        crowdsec.acquis_config,
        name="Install acquisition configuration",
        content=ACQUIS_CONTENT,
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
