# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure Tailscale nodes are connected, twice.

The first request runs ``tailscale up`` only for nodes that are not running; the
second is a no-op after the first request applies. This manages connection state
only: the harness first awaits ``provision_tailscale`` from the sibling
``provision_tailscale.py``, which installs the client for each host's family and
starts the daemon but does not authenticate -- on a logged-out node ``tailscale
up`` prints a login URL and waits, so run ``tailscale_ensure_authenticated.py``
with a key for unattended first-time setup. The
elevation is family-aware, with no ``when`` guard: a stock Alpine image ships no
``sudo`` at all -- only a passwordless ``doas`` -- so both requests spread
``privilege_kwargs(host.family)`` from the table below, the spelling
``files_download.py`` establishes.

Run it with::

    uv run python examples/modules/tailscale/tailscale_ensure_connection_state.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, tailscale

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import provision_tailscale
from tailscale_example_common import run_example

# The escalation tool per OS family: ``tailscale up`` needs root, but a stock
# Alpine image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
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
    """Ensure the connected state twice to demonstrate apply idempotence."""
    become = privilege_kwargs(host.family)
    yield op(
        tailscale.ensure_connection_state,
        name="Connect Tailscale node",
        present=True,
        **become,
    )
    yield op(
        tailscale.ensure_connection_state,
        name="Connect Tailscale node again",
        present=True,
        **become,
    )


if __name__ == "__main__":
    asyncio.run(run_example(deploy, provision=provision_tailscale))
