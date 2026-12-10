# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install distribution Podman, rootless identity helpers, user D-Bus and HTTP tooling.

One ``apt.packages`` request installs podman, uidmap, dbus-user-session and
curl with ``sudo`` and ``when=is_ubuntu``, providing the packages rootless
Podman and the lab's HTTP checks need. It runs with ``needs_podman=False``
because the engine is what this script installs, so no preflight should require
it beforehand.

Run it with::

    uv run python examples/articles/podman/podman_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from podman_article_common import execute, is_ubuntu, load_inventory, parser

PACKAGES = ("podman", "uidmap", "dbus-user-session", "curl")


def deploy(host, context):
    yield op(
        apt.packages,
        name="Install rootless container prerequisites",
        packages=PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        deploy,
        apply_changes=args.apply,
        needs_podman=False,
    )


if __name__ == "__main__":
    asyncio.run(main())
