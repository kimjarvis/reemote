# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Caddy Debian package with ``caddy.packages``.

Read hosts from ``inventory.json``, print a dry-run plan and then apply it.
``update=True`` intentionally refreshes apt indexes on every run; installation
itself is fact-gated and becomes a no-op once the package is present. Configure
Caddy's official signing key and repository with ``apt.key`` and ``apt.repo``
before this operation when the distro package is not desired.

Run it with::

    uv run python examples/modules/caddy/caddy_packages.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, format_log, format_plan, op, run


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(caddy.packages, name="Install Caddy", update=True, sudo=True)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
