# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Validate the installed Caddyfile with ``caddy.validate``.

This stateless operation always runs the validator and fails the apply phase on
invalid syntax. It is useful as an explicit preflight; ``caddy.config`` also
validates staged content automatically before replacing the live Caddyfile.

The validator runs the ``caddy`` binary, which the demo hosts do not ship, so the
script first awaits ``provision_caddy`` from the sibling ``provision_caddy.py`` --
which installs Caddy per family -- before deploying, so ``caddy validate`` runs
against a real binary instead of exiting 127. The elevation is family-aware too,
with no ``when`` guard: a stock Alpine image ships no ``sudo`` at all -- only a
passwordless ``doas`` -- so the request spreads ``privilege_kwargs(host.family)``
from the table below, the spelling ``files_download_url.py`` establishes.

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

# The escalation tool per OS family: the validator reads a root-owned Caddyfile,
# but a stock Alpine image ships no sudo at all, only a passwordless doas, so the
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
        caddy.validate,
        name="Validate Caddyfile",
        **privilege_kwargs(host.family),
    )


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
