# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure Tailscale nodes are connected, twice.

The first request runs ``tailscale up`` only for nodes that are not running; the
second is a no-op after the first request applies. This manages connection state
only: the harness first awaits ``provision_tailscale`` from the sibling
``provision_tailscale.py``, which installs the client for each host's family and
starts the daemon but does not authenticate -- on a logged-out node ``tailscale
up`` prints a login URL and waits, so run ``tailscale_ensure_authenticated.py``
with a key for unattended first-time setup. That wait is why the harness also
awaits ``refuse_interactive_login`` below: it reads ``TailscaleStatus`` once and
exits naming the nodes that have never enrolled, rather than sending an
``up`` that sits until the caller's budget expires. The
elevation is family-aware, with no ``when`` guard: a stock Alpine image ships no
``sudo`` at all -- only a passwordless ``doas`` -- so both requests spread
``privilege_kwargs(host.family)`` from the table below, the spelling
``files_download_url.py`` establishes.

Run it with::

    uv run python examples/modules/tailscale/tailscale_ensure_connection_state.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import Host, OperationRequest, gather_fact, op, tailscale

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import provision_tailscale
from tailscale_example_common import run_example

# The escalation tool per OS family: ``tailscale up`` needs root, but a stock
# Alpine image ships no sudo at all, only a passwordless doas, so the sudo-only
# spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The one backend state whose ``up`` cannot complete on its own. A node that has
# never joined a tailnet has nothing to bring up: the CLI prints a login URL and
# waits for someone to open it in a browser, which over a non-interactive
# connection means the command neither exits nor returns. ``Stopped`` -- the
# state of a node that authenticated and was taken down -- is deliberately not
# in here: ``tailscale up`` reconnects that node by itself.
INTERACTIVE_LOGIN_STATE = "NeedsLogin"


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


async def refuse_interactive_login(inventory: list[dict[str, Any]]) -> None:
    """Stop before the deploy on a node that has never enrolled in a tailnet.

    The gate the harness awaits between provisioning and the first deploy phase.
    It reads ``TailscaleStatus`` unprivileged -- the same read the sibling
    ``tailscale_tailscale_status.py`` example makes, which answers with the
    logged-out backend state on every supported family -- and refuses when a
    host reports the ``INTERACTIVE_LOGIN_STATE`` backend state above, naming
    those hosts and the example that enrolls them. Without it the request below
    is planned, sent, and blocks in ``tailscale up`` for as long as the caller's
    own budget allows, so the run reports a timeout rather than the absent
    enrolment the row actually needs; a logged-out fleet therefore fails here in
    the time one status read takes, the way ``tailscale_ensure_authenticated.py``
    exits at once when ``TAILSCALE_AUTH_KEY`` is unset.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        statuses = await gather_fact(hosts, tailscale.TailscaleStatus)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    logged_out = sorted(
        name
        for name, status in statuses.items()
        if status.get("backend_state") == INTERACTIVE_LOGIN_STATE
    )
    if logged_out:
        raise SystemExit(
            f"Tailscale state is {INTERACTIVE_LOGIN_STATE!r} on "
            f"{', '.join(logged_out)}; ``tailscale up`` would wait for a browser "
            "login. Set TAILSCALE_AUTH_KEY and run "
            "tailscale_ensure_authenticated.py first, or enroll the node by hand."
        )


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


async def main() -> None:
    await run_example(
        deploy,
        provision=provision_tailscale,
        preflight=refuse_interactive_login,
    )


if __name__ == "__main__":
    asyncio.run(main())
