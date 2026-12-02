# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage and inspect a Caddyfile with ``caddy.config`` and ``caddy.CaddyConfig``.

The deploy uploads content to a deterministic spool, validates those exact bytes
and only then installs them at ``/etc/caddy/Caddyfile``. A real content or
metadata change triggers ``systemctl reload-or-restart``. The second read gathers
``CaddyConfig`` directly from the inventory after the dry-run/apply cycle.

Run it with::

    uv run python examples/modules/caddy/caddy_config.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CaddyConfig,
    Host,
    OperationRequest,
    caddy,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

CADDYFILE = ":80 {\n\trespond \"Caddy is running\"\n}\n"


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
    )


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, hosts = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))
    contents = await gather_fact(hosts, CaddyConfig)
    for host in hosts:
        print(f"== {host.name} ==")
        print(contents[host.name])


if __name__ == "__main__":
    asyncio.run(main())
