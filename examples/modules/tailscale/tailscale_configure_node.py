# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile Tailscale subnet routing and SSH preferences, twice.

The deploy uses ``tailscale set`` for only the requested preferences. The first
request applies any drift; the second is a no-op during apply because the fresh
fact cache sees the first command. The harness first awaits
``provision_tailscale`` from the sibling ``provision_tailscale.py``, which
installs the client for each host's family and starts the daemon, but does not
authenticate -- nodes must already be members of the tailnet (see
``tailscale_ensure_authenticated.py``). Enabling
Tailscale SSH can interrupt a management connection carried over Tailscale.

Run it with::

    uv run python examples/modules/tailscale/tailscale_configure_node.py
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

# The escalation tool per OS family: ``tailscale set`` needs root, but a stock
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
    """Request documentation routes and Tailscale SSH twice."""
    become = privilege_kwargs(host.family)
    for name in ("Configure Tailscale node", "Configure Tailscale node again"):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=("192.0.2.0/24",),
            accept_routes=True,
            ssh=True,
            **become,
        )


if __name__ == "__main__":
    asyncio.run(run_example(deploy, provision=provision_tailscale))
