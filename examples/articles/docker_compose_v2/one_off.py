# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a read-only Redis connectivity check in a new one-off application container."""

import asyncio
import sys
from pathlib import Path

from reemote import docker_compose_v2, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import (
    COMPOSE_FILES,
    PROJECT_DIRECTORY,
    PROJECT_NAME,
    execute,
    is_ubuntu,
    parse_args,
)


def deploy(host):
    yield op(
        docker_compose_v2.service_exec,
        name="Check Redis from a one-off application container",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        service="web",
        command=(
            "python",
            "-c",
            (
                "import redis; r = redis.Redis(host='redis', socket_timeout=2, "
                "socket_connect_timeout=2); assert r.ping()"
            ),
        ),
        no_deps=True,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv)
    await execute(deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
