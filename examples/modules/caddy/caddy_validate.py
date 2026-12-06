# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate the installed Caddyfile with ``caddy.validate``.

This stateless operation always runs the validator and fails the apply phase on
invalid syntax. It is useful as an explicit preflight; ``caddy.config`` also
validates staged content automatically before replacing the live Caddyfile.

The validator runs the ``caddy`` binary, which the demo hosts do not ship, so the
script first awaits ``provision_caddy`` from the sibling ``provision_caddy.py`` --
which installs Caddy per family -- before deploying, so ``caddy validate`` runs
against a real binary instead of exiting 127.

Run it with::

    uv run python examples/modules/caddy/caddy_validate.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, format_log, format_plan, op, run

# The Caddy provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import provision_caddy


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(caddy.validate, name="Validate Caddyfile", sudo=True)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    # Install Caddy first, so ``caddy validate`` runs against a real binary instead
    # of exiting 127 (see provision_caddy.py).
    print("== Provisioning caddy (provision_caddy.py) ==")
    await provision_caddy(inventory)
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
