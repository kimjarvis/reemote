# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the reserved lab and pycowsay tool; retain uv and managed interpreters."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import LAB, VENV, execute, is_ubuntu, load_inventory, parser


def remove_tool(host):
    yield op(uv.tools, name="Remove the lab CLI tool", tools=("pycowsay",),
             present=False, when=is_ubuntu)


def deploy(host):
    yield op(uv.venv, name="Remove the application environment", path=VENV,
             present=False, when=is_ubuntu)
    yield op(files.directory, name="Remove the reserved uv lab", path=LAB,
             present=False, when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         (("lab tool", remove_tool), ("lab files", deploy)),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
