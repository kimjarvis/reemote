# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create a login-owned virtual environment without changing system Python."""

import asyncio
import sys
from pathlib import Path

from reemote import files, op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    LAB,
    PYTHON,
    VENV,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)
from uv_python import STAGES as PYTHON_STAGES


def layout(host):
    yield op(files.directory, name="Create the uv lab", path=LAB,
             mode="0700", when=is_ubuntu)


def deploy(host):
    yield op(uv.venv, name="Create the application environment", path=VENV,
             python=PYTHON, extra_args="--managed-python", when=is_ubuntu)


STAGES = (*PYTHON_STAGES, ("lab directory", layout), ("virtual environment", deploy))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), STAGES, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
