# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a read-only Redis connectivity check in a new one-off application container.

A single ``docker_compose_v2.service_exec`` request runs a short inline Python
that connects to the ``redis`` service and asserts ``ping()`` succeeds, in a
fresh ``web`` container with ``no_deps=True`` so nothing is started that is not
already up. It is ``sudo`` and guarded ``when=is_docker_host``, and the whole
run is read-only even under ``--apply``.

Run it with::

    uv run python examples/articles/docker_compose_v2/one_off.py
"""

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
    is_docker_host,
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
        when=is_docker_host,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv)
    await execute(deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
