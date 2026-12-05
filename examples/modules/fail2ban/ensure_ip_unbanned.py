# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an IP address is not banned in the sshd fail2ban jail, twice.

The first request unbans ``192.0.2.1`` only when it is present; the second
is a no-op after the first request applies.

Unbanning still needs a jail to ask, so ``main`` first awaits
``provision_fail2ban`` from the sibling ``provision_fail2ban.py``: that helper
installs fail2ban with the family's package manager, enables the ``sshd`` jail,
and starts and enables the service. Every request also carries
``when=is_ubuntu_or_redhat``, the two families it installs for, so an Alpine host
is skipped rather than sent a command it cannot elevate to run.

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
from fail2ban_example_common import is_ubuntu_or_redhat, load_inventory, run_example
from provision_fail2ban import provision_fail2ban


def deploy(host: Host) -> Generator[OperationRequest]:
    """Describe the fail2ban runtime changes for one host."""
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="ensure_ip_unbanned",
        jail="sshd",
        ip="192.0.2.1",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="ensure_ip_unbanned again",
        jail="sshd",
        ip="192.0.2.1",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    """Provision fail2ban, then unban the same address twice."""
    inventory = load_inventory()
    await run_example(inventory, deploy, provision=provision_fail2ban)


if __name__ == "__main__":
    asyncio.run(main())
