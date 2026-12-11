# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage, build, reconcile and health-check the counter application.

The deploy composes ``compose_stage`` (which writes the build context and
overlays), then ``docker_compose_v2.pull_or_build`` with ``build=True`` to bake
the image, then ``docker_compose_v2.compose`` with ``pull="missing"`` and
``remove_orphans=True`` to reconcile the running stack, and finally
``server.wait_url`` polls ``HEALTH_URL`` for the selected ``"release"`` string.
All requests are ``sudo``/guarded ``when=is_docker_host`` and ``--release
v1|v2`` picks the release.

Run it with::

    uv run python examples/articles/docker_compose_v2/compose_deploy.py
"""

import asyncio
import sys
from functools import partial
from pathlib import Path

from reemote import docker_compose_v2, op, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import (
    COMPOSE_FILES,
    HEALTH_URL,
    PROJECT_DIRECTORY,
    PROJECT_NAME,
    execute,
    is_docker_host,
    parse_args,
)
from compose_stage import deploy as stage_files


def deploy(host, *, release="v1"):
    yield from stage_files(host, release=release)
    yield op(
        docker_compose_v2.pull_or_build,
        name="Build the application image",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        pull=False,
        build=True,
        sudo=True,
        when=is_docker_host,
    )
    yield op(
        docker_compose_v2.compose,
        name="Reconcile the application stack",
        project_directory=PROJECT_DIRECTORY,
        project_name=PROJECT_NAME,
        files=COMPOSE_FILES,
        pull="missing",
        remove_orphans=True,
        sudo=True,
        when=is_docker_host,
    )
    yield op(
        server.wait_url,
        name="Verify the release through the reverse proxy",
        url=HEALTH_URL,
        contains=f'"release": "{release}"',
        status=(200,),
        timeout=120,
        interval=2,
        when=is_docker_host,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv, releases=True)
    await execute(partial(deploy, release=args.release), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
