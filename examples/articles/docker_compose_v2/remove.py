# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove only this article's containers and network, retaining its named volume.

One ``docker_compose_v2.compose`` request with ``present=False``,
``remove_volumes=False`` and ``remove_orphans=True`` brings the project's
containers and network down while deliberately keeping its named data volume,
so the stack can be redeployed without losing state. It is ``sudo`` and
guarded ``when=is_docker_host``.

Run it with::

    uv run python examples/articles/docker_compose_v2/remove.py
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
        docker_compose_v2.compose,
        name="Remove the article stack but retain its data",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        present=False,
        remove_volumes=False,
        remove_orphans=True,
        sudo=True,
        when=is_docker_host,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv)
    await execute(deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
