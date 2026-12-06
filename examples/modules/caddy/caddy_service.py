# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile ``caddy.service`` with ``caddy.service``.

The operation compares the shared systemd state and enabled facts, yielding only
needed start/stop and enable/disable commands. It is safe to repeat: the dry-run
plan shows the expected state and the apply log shows convergence on later runs.

The unit is owned by the Caddy package, which the demo hosts do not ship, so the
script first awaits ``provision_caddy`` from the sibling ``provision_caddy.py`` --
which installs Caddy per family -- before reconciling the service, so
``caddy.service`` names a unit that exists rather than failing to start a missing
one.

Run it with::

    uv run python examples/modules/caddy/caddy_service.py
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
    yield op(caddy.service, name="Ensure Caddy running and enabled", sudo=True)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    # Install Caddy first so its unit exists, then reconcile it (see provision_caddy.py).
    print("== Provisioning caddy (provision_caddy.py) ==")
    await provision_caddy(inventory)
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
