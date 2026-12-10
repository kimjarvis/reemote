# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy one SSH host at a time, stopping on the first failure.

Rather than a single fleet-wide run, ``rollout`` iterates ``INVENTORY`` and
calls the shared ``execute`` with a one-entry inventory for each host, reusing
``compose_deploy``'s deploy. Because a raised error aborts the loop, an
unhealthy host halts the rollout before the next one is touched, demonstrating
a sequential rolling update; ``--release`` selects the target release.

Run it with::

    uv run python examples/articles/docker_compose_v2/rolling.py
"""

import asyncio
import sys
from functools import partial
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import INVENTORY, execute, parse_args
from compose_deploy import deploy


async def rollout(*, release="v1", apply_changes=False):
    deployment = partial(deploy, release=release)
    for entry in INVENTORY:
        await execute(deployment, inventory=[entry], apply_changes=apply_changes)


async def main(argv=None):
    args = parse_args(__doc__, argv, releases=True)
    await rollout(release=args.release, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
