# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Fail2ban and its journal/firewall dependencies; optionally refresh APT.

Ubuntu packages may start the daemon immediately. Keep console access available
and configure your management allowlist next. This does not upgrade the OS.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import INVENTORY, argument_parser, execute, is_ubuntu

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host, refresh=False):
    if refresh:
        yield op(apt.update, name="Refresh APT indexes", sudo=True, when=is_ubuntu)
    yield op(
        apt.packages,
        name="Install Fail2ban dependencies",
        packages=("fail2ban", "python3-systemd", "nftables"),
        sudo=True,
        when=is_ubuntu,
    )


async def main():
    parser = argument_parser(__doc__)
    parser.add_argument("--refresh", action="store_true", help="refresh APT indexes")
    args = parser.parse_args()
    await execute(lambda host: deploy(host, args.refresh), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
