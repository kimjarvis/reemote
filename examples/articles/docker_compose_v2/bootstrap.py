# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install distro Docker packages on Ubuntu 24.04+ without an existing vendor install.

The first ``execute`` pass issues an ``apt.update`` and an ``apt.packages``
request for ``docker.io``, ``docker-compose-v2`` and ``curl``; only under
``--apply`` does a second pass run ``systemd.service`` to start and enable
Docker, because the unit's facts are meaningful only once its package exists.
Every request is ``sudo`` and guarded ``when=is_ubuntu`` so the vendor-less
archive install never touches a non-Ubuntu host.

Run it with::

    uv run python examples/articles/docker_compose_v2/bootstrap.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, op, systemd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import execute, is_ubuntu, parse_args


def packages(host):
    yield op(
        apt.update, name="Refresh Ubuntu package indexes", sudo=True, when=is_ubuntu
    )
    yield op(
        apt.packages,
        name="Install Docker Engine, Compose plugin and curl",
        packages=("docker.io", "docker-compose-v2", "curl"),
        sudo=True,
        when=is_ubuntu,
    )


def service(host):
    yield op(
        systemd.service,
        name="Start and enable Docker",
        service="docker",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu,
    )


async def main(argv=None):
    args = parse_args(__doc__, argv)
    await execute(packages, apply_changes=args.apply)
    if args.apply:
        # The service's facts are meaningful only after its package exists.
        await execute(service, apply_changes=True)
    else:
        print("After package installation, --apply also starts and enables Docker.")


if __name__ == "__main__":
    asyncio.run(main())
