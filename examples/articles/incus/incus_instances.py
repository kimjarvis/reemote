# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Launch a running web container and create a stopped batch container.

An Incus image is a daemon object rather than a distribution package, so the same
``images:ubuntu/24.04`` alias launches on every family that runs the daemon; the
request carries no family guard and takes its escalation from the host's family.

Run it with::

    uv run python examples/articles/incus/incus_instances.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import incus, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, load_inventory, parser, privilege_kwargs

IMAGE = "images:ubuntu/24.04"
WEB = "web01"
BATCH = "batch01"


def deploy(host):
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_instance,
        name="Ensure web instance",
        instance_name=WEB,
        image=IMAGE,
        profiles=("default", "web"),
        config=(("limits.memory", "1GiB"),),
        running=True,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Ensure batch instance",
        instance_name=BATCH,
        image=IMAGE,
        profiles=("default",),
        config=(("user.note", "created stopped"),),
        running=False,
        **become,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
