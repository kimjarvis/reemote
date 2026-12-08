# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage and inspect a Caddyfile with ``caddy.config`` and ``caddy.CaddyConfig``.

The deploy uploads content to a deterministic spool, validates those exact bytes
and only then installs them at ``/etc/caddy/Caddyfile``. A real content or
metadata change triggers ``systemctl reload-or-restart``. The second read gathers
``CaddyConfig`` directly from the inventory after the dry-run/apply cycle.

The validate step runs the ``caddy`` binary, which the demo hosts do not ship, so
the script first awaits ``provision_caddy`` from the sibling ``provision_caddy.py``
-- which installs Caddy per family -- before deploying, so ``caddy validate`` runs
against a real binary instead of exiting 127.

Elevation is per family too: Ubuntu and RedHat allow passwordless ``sudo``, while
a stock Alpine image ships only a passwordless ``doas``, so the request spreads
``privilege_kwargs(host.family)``; the ``reload`` trigger stays off on Alpine
because it renders a ``systemctl`` call that OpenRC has no equivalent of.

Run it with::

    uv run python examples/modules/caddy/caddy_config.py
"""

import asyncio
import json
import sys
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

# The Caddy provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import provision_caddy

CADDYFILE = ":80 {\n\trespond \"Caddy is running\"\n}\n"

# The escalation tool per OS family: the install writes a root-owned file, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=host.family != "Alpine",
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # Install Caddy on every host first, so ``caddy validate`` runs against a real
    # binary instead of exiting 127 (see provision_caddy.py).
    print("\n== Provisioning caddy (provision_caddy.py) ==")
    await provision_caddy(inventory)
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
