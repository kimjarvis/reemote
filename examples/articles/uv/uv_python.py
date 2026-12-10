# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a managed Python 3.13; optionally select the newest catalogued patch.

After the bootstrap stages, one ``uv.pythons`` request ensures the managed
interpreter; ``--latest`` adds the latest flag to move to the newest catalogued
patch. Both are ``when=is_ubuntu`` and run through the stage-aware ``execute``
so the snap install converges before the Python read.

Run it with::

    uv run python examples/articles/uv/uv_python.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import PYTHON, execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP


def deploy(host):
    yield op(uv.pythons, name="Ensure managed Python", versions=(PYTHON,),
             when=is_ubuntu)


def latest_python(host):
    yield op(uv.pythons, name="Ensure newest Python patch", versions=(PYTHON,),
             latest=True, when=is_ubuntu)


STAGES = (*BOOTSTRAP, ("Python", deploy))


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--latest", action="store_true", help="install the newest catalogued patch")
    args = cli.parse_args(argv)
    stages = (*BOOTSTRAP, ("Python", latest_python if args.latest else deploy))
    return await execute(load_inventory(args.inventory), stages, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
