# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile Tailscale subnet routing and SSH preferences, twice.

The deploy uses ``tailscale set`` for only the requested preferences. The first
request applies any drift; the second is a no-op during apply because the fresh
fact cache sees the first command. Nodes must already be authenticated. Enabling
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
from tailscale_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request documentation routes and Tailscale SSH twice."""
    for name in ("Configure Tailscale node", "Configure Tailscale node again"):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=("192.0.2.0/24",),
            accept_routes=True,
            ssh=True,
            sudo=True,
        )


if __name__ == "__main__":
    asyncio.run(run_example(deploy))
