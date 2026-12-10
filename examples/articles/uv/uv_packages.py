# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install pinned libraries; --requirements demonstrates an always-run file input.

Built on the environment stages, one ``uv.packages`` request installs the
pinned library tuple into the lab venv; with ``--requirements`` it instead
stages a requirements file and installs from it, showing the always-run file-
input form. Every request is ``when=is_ubuntu`` and previewed stage by stage by
``execute``.

Run it with::

    uv run python examples/articles/uv/uv_packages.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    PACKAGES,
    REQUIREMENTS,
    VENV,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from uv_environment import STAGES as ENVIRONMENT


def deploy(host):
    yield op(uv.packages, name="Install application libraries", packages=PACKAGES,
             venv=VENV, when=is_ubuntu)


def requirements_file(host):
    yield op(files.install, name="Stage requirements on the target",
             content="\n".join(PACKAGES) + "\n", dest=REQUIREMENTS,
             mode="0600", when=is_ubuntu)


def requirements_install(host):
    yield op(uv.packages, name="Install requirements", requirements=REQUIREMENTS,
             venv=VENV, when=is_ubuntu)


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--requirements", action="store_true", help="install from a remote requirements file")
    args = cli.parse_args(argv)
    tail = (("libraries", deploy),)
    if args.requirements:
        tail = (("requirements file", requirements_file), ("requirements", requirements_install))
    return await execute(load_inventory(args.inventory), (*ENVIRONMENT, *tail),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
