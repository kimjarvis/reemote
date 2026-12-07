# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicitly allow this login's user services to survive logout and start at boot."""

import asyncio
import shlex
import sys
from pathlib import Path

from reemote import Shell, act, fact, quadlet

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import checked, execute, is_ubuntu, load_inventory, parser


def deploy(host, context):
    if not is_ubuntu(host):
        return
    enabled = yield fact(
        quadlet.UserLingerEnabled, context["user"], name="Read lingering policy"
    )
    if not enabled:
        result = yield act(
            Shell,
            name="Enable lingering for the login account",
            command=f"loginctl enable-linger {shlex.quote(context['user'])}",
            sudo=True,
        )
        checked(result, host.name, "enabling linger failed")


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        deploy,
        apply_changes=args.apply,
        needs_quadlet=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
