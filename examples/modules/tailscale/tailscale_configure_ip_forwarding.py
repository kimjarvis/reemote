# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable runtime IP forwarding for Tailscale subnet routing.

The example reconciles IPv4 and IPv6 kernel forwarding, then composes
``sysctl.setting`` to persist the same values in a dedicated drop-in. Both kinds
of requests need root, and the elevation is family-aware with no ``when`` guard:
a stock Alpine image ships no ``sudo`` at all -- only a passwordless ``doas`` --
so every request here spreads ``privilege_kwargs(host.family)`` from the table
below, the spelling ``files_download_url.py`` establishes. The routing values are
documentation examples; replace them with the routes managed by your tailnet
before applying. The demo hosts may ship no Tailscale, so the harness first
awaits ``provision_tailscale`` from the sibling ``provision_tailscale.py``,
which installs the client for each host's family and starts the daemon; the
subnet advert itself still needs a node that is connected to its tailnet.

Run it with::

    uv run python examples/modules/tailscale/tailscale_configure_ip_forwarding.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, sysctl, tailscale

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import provision_tailscale
from tailscale_example_common import run_example

# The escalation tool per OS family: both requests need root, but a stock Alpine
# image ships no sudo at all, only a passwordless doas, so the sudo-only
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
    """Enable runtime forwarding and persist both settings."""
    routes = ("192.0.2.0/24",)
    become = privilege_kwargs(host.family)
    yield op(
        tailscale.configure_ip_forwarding,
        name="Enable Tailscale forwarding",
        advertise_routes=routes,
        **become,
    )
    for key in ("net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding"):
        yield op(
            sysctl.setting,
            name=f"Persist {key}",
            key=key,
            value=1,
            sysctl_file="/etc/sysctl.d/99-tailscale.conf",
            **become,
        )


if __name__ == "__main__":
    asyncio.run(run_example(deploy, provision=provision_tailscale))
