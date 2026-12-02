# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure Tailscale nodes are connected, twice.

The first request runs ``tailscale up`` only for nodes that are not running; the
second is a no-op after the first request applies. This manages connection state
only: install Tailscale and start ``tailscaled`` before running the example.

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
from tailscale_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the connected state twice to demonstrate apply idempotence."""
    yield op(
        tailscale.ensure_connection_state,
        name="Connect Tailscale node",
        present=True,
        sudo=True,
    )
    yield op(
        tailscale.ensure_connection_state,
        name="Connect Tailscale node again",
        present=True,
        sudo=True,
    )


if __name__ == "__main__":
    asyncio.run(run_example(deploy))
