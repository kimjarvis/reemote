# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile ``caddy.service`` with ``caddy.service``.

The operation compares the shared systemd state and enabled facts, yielding only
needed start/stop and enable/disable commands. It is safe to repeat: the dry-run
plan shows the expected state and the apply log shows convergence on later runs.

Run it with::

    uv run python examples/modules/caddy/caddy_service.py
"""

import asyncio
import json
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, format_log, format_plan, op, run


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(caddy.service, name="Ensure Caddy running and enabled", sudo=True)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
