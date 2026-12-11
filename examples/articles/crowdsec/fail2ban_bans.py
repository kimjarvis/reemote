# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ban or unban only the documentation test address 192.0.2.123 in sshd.

This is an opt-in firewall change, not a simulated login attack. Run the
configure example first. Finish a live test with the unban command.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_bans.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import fail2ban, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import (
    INSTALL_STEP,
    INVENTORY,
    argument_parser,
    checked_action,
    execute,
    is_ubuntu,
)

__all__ = ["INVENTORY", "deploy", "main"]
TEST_IP = "192.0.2.123"


def deploy(host, banned=False):
    operation = fail2ban.ensure_ip_banned if banned else fail2ban.ensure_ip_unbanned
    yield op(
        operation,
        name="Set test address ban state",
        jail="sshd",
        ip=TEST_IP,
        sudo=True,
        when=is_ubuntu,
    )


async def main():
    parser = argument_parser(__doc__)
    parser.add_argument(
        "state", nargs="?", default="unban", choices=("ban", "unban")
    )
    args = parser.parse_args()
    await checked_action("fail2ban-client status sshd", needs=INSTALL_STEP)
    await execute(
        lambda host: deploy(host, args.state == "ban"), apply_changes=args.apply
    )


if __name__ == "__main__":
    asyncio.run(main())
