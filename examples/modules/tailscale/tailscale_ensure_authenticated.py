# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Authenticate Tailscale nodes using an auth key from the controller environment.

Set ``TAILSCALE_AUTH_KEY`` before running. The deploy reads the normalized status
and no-ops for already-running nodes. Otherwise it uploads the key to a private
temporary file, authenticates, and removes that file without exposing the secret
in plans or logs. The inventory must already have Tailscale installed and
``tailscaled`` running; this example does not manage either.

Run it with::

    TAILSCALE_AUTH_KEY=... uv run python examples/modules/tailscale/tailscale_ensure_authenticated.py
"""

import asyncio
import os
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, tailscale

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from tailscale_example_common import run_example

AUTH_KEY = os.environ.get("TAILSCALE_AUTH_KEY")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Authenticate only when the node is not already running."""
    yield op(
        tailscale.ensure_authenticated,
        name="Authenticate Tailscale node",
        auth_key=AUTH_KEY,
        sudo=True,
    )


if __name__ == "__main__":
    if not AUTH_KEY:
        raise SystemExit("TAILSCALE_AUTH_KEY must be set")
    asyncio.run(run_example(deploy))
