# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy Caddy from its official APT repository on Debian/Ubuntu hosts.

The deploy adds prerequisites, the Cloudsmith key and repository, installs
Caddy, writes a validated Caddyfile and reconciles ``caddy.service``. Configuration
validation runs against the staged bytes before the live file changes; the
service reload is gated on a real content or metadata change. DNS and firewall
configuration remain the operator's responsibility.

Run it with::

    uv run python examples/modules/caddy/deploy_caddy.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, caddy, format_log, format_plan, op, run

CADDYFILE = ":80 {\n\trespond \"Caddy is running\"\n}\n"


def is_debian(host: Host) -> bool:
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        apt.packages,
        name="Install Caddy repository prerequisites",
        packages=("debian-keyring", "debian-archive-keyring", "apt-transport-https", "curl"),
        update=True,
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.key,
        name="Add Caddy signing key",
        src="https://dl.cloudsmith.io/public/caddy/stable/gpg.key",
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.repo,
        name="Add Caddy APT repository",
        src="deb https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main",
        filename="caddy-stable",
        sudo=True,
        when=is_debian,
    )
    yield op(caddy.packages, name="Install Caddy", update=True, sudo=True, when=is_debian)
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_debian,
    )
    yield op(caddy.service, name="Ensure Caddy running and enabled", sudo=True, when=is_debian)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
