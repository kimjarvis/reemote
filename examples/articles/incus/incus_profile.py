# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an Incus profile with limits and a NIC on the private bridge.

Profiles are daemon records rather than files on the host, so the same request
converges on every family; only the escalation tool behind it differs.

Run it with::

    uv run python examples/articles/incus/incus_profile.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, load_inventory, parser, privilege_kwargs

PROFILE = "web"
CONFIG = (("limits.cpu", "2"), ("user.managed_by", "reemote"))
DEVICES = (("eth0", (("type", "nic"), ("network", "labbr0"))),)


def deploy(host):
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_profile,
        name="Ensure web profile",
        profile_name=PROFILE,
        config=CONFIG,
        devices=DEVICES,
        **become,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
