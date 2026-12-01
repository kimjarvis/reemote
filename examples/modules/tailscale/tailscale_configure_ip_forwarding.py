# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable runtime IP forwarding for Tailscale subnet routing.

The example reconciles IPv4 and IPv6 kernel forwarding, then composes
``sysctl.setting`` to persist the same values in a dedicated drop-in. Both kinds
of requests need root. The routing values are documentation examples; replace
them with the routes managed by your tailnet before applying.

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
from tailscale_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable runtime forwarding and persist both settings."""
    routes = ("192.0.2.0/24",)
    yield op(
        tailscale.configure_ip_forwarding,
        name="Enable Tailscale forwarding",
        advertise_routes=routes,
        sudo=True,
    )
    for key in ("net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding"):
        yield op(
            sysctl.setting,
            name=f"Persist {key}",
            key=key,
            value=1,
            sysctl_file="/etc/sysctl.d/99-tailscale.conf",
            sudo=True,
        )


if __name__ == "__main__":
    asyncio.run(run_example(deploy))
