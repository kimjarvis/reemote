# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage the complete build context, Compose overlays and protected environment.

After rejecting any release other than ``v1``/``v2``, it writes the project
directory with ``files.directory`` (mode ``0750``), installs each controller-
frozen asset from ``ASSETS`` (the Compose overlays, nginx config and Dockerfile
context) via ``files.install``, and stages a ``0600`` ``.env`` carrying
``APP_RELEASE``/``APP_ENV``. The assets are read once at import so prepare and
apply replay the same bytes; every request is ``sudo``/``when=is_docker_host``.

Run it with::

    uv run python examples/articles/docker_compose_v2/compose_stage.py
"""

import asyncio
import sys
from functools import partial
from pathlib import Path

from reemote import files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import (
    PROJECT_DIRECTORY,
    execute,
    is_docker_host,
    parse_args,
)

ASSET_DIRECTORY = _HERE / "assets"
ASSET_NAMES = (
    "compose.yaml",
    "compose.production.yaml",
    "nginx.conf",
    "app/Dockerfile",
    "app/requirements.txt",
    "app/.dockerignore",
    "app/app_runtime.py",
)
# Freeze controller-side input once, before prepare and apply replay the deploy.
ASSETS = tuple(
    (name, (ASSET_DIRECTORY / name).read_text(encoding="utf-8")) for name in ASSET_NAMES
)


def deploy(host, *, release="v1"):
    if release not in ("v1", "v2"):
        raise ValueError("release must be v1 or v2")
    yield op(
        files.directory,
        name="Create protected Compose project directory",
        path=PROJECT_DIRECTORY,
        user="root",
        group="root",
        mode="0750",
        sudo=True,
        when=is_docker_host,
    )
    for name, content in ASSETS:
        yield op(
            files.install,
            name=f"Stage {name}",
            content=content,
            dest=f"{PROJECT_DIRECTORY}/{name}",
            user="root",
            group="root",
            mode="0644",
            sudo=True,
            when=is_docker_host,
        )
    yield op(
        files.install,
        name="Stage protected application environment",
        content=f"APP_RELEASE={release}\nAPP_ENV=production\n",
        dest=f"{PROJECT_DIRECTORY}/.env",
        user="root",
        group="root",
        mode="0600",
        sudo=True,
        when=is_docker_host,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv, releases=True)
    await execute(partial(deploy, release=args.release), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
