# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the canonical greeting deploy against the persistent Ubuntu/RedHat inventory.

The article's baseline pair of ``files.install`` requests writes a greeting and
the host name under ``/tmp``, each guarded ``when=is_docker_host``. It runs
through the shared ``execute``, which previews the plan and applies only on
``--apply``, giving the Compose section the same visible starting point as the
other articles.

Run it with::

    uv run python examples/articles/docker_compose_v2/hello.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import execute, is_docker_host, parse_args


def deploy(host):
    yield op(
        files.install,
        name="Write a greeting",
        content="Hello from reemote!\n",
        dest="/tmp/reemote-hello.txt",
        mode="0644",
        when=is_docker_host,
    )
    yield op(
        files.install,
        name="Record the host name",
        content=f"written on {host.name}\n",
        dest="/tmp/reemote-host.txt",
        mode="0644",
        when=is_docker_host,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv)
    await execute(deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
