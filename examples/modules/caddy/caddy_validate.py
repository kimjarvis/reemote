# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate the installed Caddyfile with ``caddy.validate``.

This stateless operation always runs the validator and fails the apply phase on
invalid syntax. It is useful as an explicit preflight; ``caddy.config`` also
validates staged content automatically before replacing the live Caddyfile.

Run it with::

    uv run python examples/modules/caddy/caddy_validate.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, format_log, format_plan, op, run


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(caddy.validate, name="Validate Caddyfile", sudo=True)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
