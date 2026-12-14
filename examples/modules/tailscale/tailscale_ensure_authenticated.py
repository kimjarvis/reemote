# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Authenticate Tailscale nodes using an auth key from the controller environment.

Set ``TAILSCALE_AUTH_KEY`` before running. The deploy reads the normalized status
and no-ops for already-running nodes. Otherwise it uploads the key to a private
temporary file, authenticates, and removes that file without exposing the secret
in plans or logs. The harness first awaits ``provision_tailscale`` from the
sibling ``provision_tailscale.py``, which installs the client for each host's
family and starts ``tailscaled``; authentication itself stays this example's
job. The elevation is family-aware, with no ``when`` guard: a stock Alpine
image ships no ``sudo`` at all -- only a passwordless ``doas`` -- so the
request spreads ``privilege_kwargs(host.family)`` from the table below, the
spelling ``files_download_url.py`` establishes.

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


AUTH_KEY = os.environ.get("TAILSCALE_AUTH_KEY")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Authenticate only when the node is not already running."""
    yield op(
        tailscale.ensure_authenticated,
        name="Authenticate Tailscale node",
        auth_key=AUTH_KEY,
        **privilege_kwargs(host.family),
    )


if __name__ == "__main__":
    if not AUTH_KEY:
        raise SystemExit("TAILSCALE_AUTH_KEY must be set")
    asyncio.run(run_example(deploy, provision=provision_tailscale))
