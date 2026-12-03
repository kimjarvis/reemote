# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve a plaintext HTTP response with Caddy on the Ubuntu inventory hosts."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import INVENTORY, execute, is_ubuntu, parse_apply_flag

__all__ = ["CADDYFILE", "INVENTORY", "deploy", "main"]

CADDYFILE = ':80 {\n    respond "Hello from Caddy and Reemote!"\n}\n'


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install Caddy, publish a validated Caddyfile and reconcile the service."""
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        caddy.config,
        name="Publish the hello Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        caddy.service,
        name="Ensure Caddy running and enabled",
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
