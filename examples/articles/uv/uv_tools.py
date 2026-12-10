# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install one isolated CLI tool for the SSH login, not in the application venv.

Built on the Python stages, one ``uv.tools`` request installs the pinned tool
for the login on the managed interpreter with the managed-python flag -- an
isolated tool environment, deliberately not a package in the application venv.
Requests are ``when=is_ubuntu`` and previewed stage by stage.

Run it with::

    uv run python examples/articles/uv/uv_tools.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import PYTHON, TOOLS, execute, is_ubuntu, load_inventory, parser
from uv_python import STAGES as PYTHON_STAGES


def deploy(host):
    yield op(uv.tools, name="Install the lab CLI tool", tools=TOOLS,
             python=PYTHON, extra_args="--managed-python", when=is_ubuntu)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory),
                         (*PYTHON_STAGES, ("CLI tool", deploy)), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
