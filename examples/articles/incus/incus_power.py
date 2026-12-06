# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Start or stop the lab web instance as a deliberate maintenance action."""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, is_ubuntu, load_inventory, parser

IMAGE = "images:ubuntu/24.04"
WEB = "web01"


def build_deploy(action="start"):
    if action not in ("start", "stop"):
        raise ValueError(f"unsupported action {action!r}; expected start or stop")
    running = action == "start"

    def deploy(host):
        yield op(
            incus.ensure_instance,
            name=f"Ensure web01 {'running' if running else 'stopped'}",
            instance_name=WEB,
            image=IMAGE,
            running=running,
            sudo=True,
            when=is_ubuntu,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "action", nargs="?", default="start", help="start or stop the web instance"
    )
    args = cli.parse_args(argv)
    deploy = build_deploy(args.action)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
