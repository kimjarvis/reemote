# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical two-file example against persistent Ubuntu SSH hosts.

The article's canonical pair of ``files.install`` requests writing a greeting
and the host name under ``/tmp``, each guarded ``when=is_ubuntu``. It uses the
Fail2ban common ``execute`` to preview first and apply only on ``--apply``,
mirroring the CrowdSec hello so the two halves share one visible baseline.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import INVENTORY, argument_parser, execute, is_ubuntu

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_ubuntu,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_ubuntu,
    )


async def main():
    args = argument_parser(__doc__).parse_args()
    await execute(deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
