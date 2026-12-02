# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an IP address is not banned in the sshd fail2ban jail, twice.

The first request unbans ``192.0.2.1`` only when it is present; the second
is a no-op after the first request applies. Install fail2ban, configure the
``sshd`` jail and start its service before running this example.

Run it with::

    uv run python examples/modules/fail2ban/ensure_ip_unbanned.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, fail2ban, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Describe the fail2ban runtime changes for one host."""
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="ensure_ip_unbanned",
        jail="sshd",
        ip="192.0.2.1",
        sudo=True,
    )
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="ensure_ip_unbanned again",
        jail="sshd",
        ip="192.0.2.1",
        sudo=True,
    )


if __name__ == "__main__":
    asyncio.run(run_example(deploy))
