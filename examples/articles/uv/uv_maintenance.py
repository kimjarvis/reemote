# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Opt-in account-wide tool maintenance; neither action is part of the baseline."""

import asyncio
import sys
from pathlib import Path

from reemote import op, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import execute, is_ubuntu, load_inventory, parser
from uv_bootstrap import STAGES as BOOTSTRAP


def update_shell(host):
    yield op(uv.tools_update_shell, name="Expose uv tools in future shells", when=is_ubuntu)


def upgrade_tools(host):
    yield op(uv.tools_upgrade_all, name="Upgrade all account tools", when=is_ubuntu)


async def main(argv=None):
    cli = parser(__doc__)
    choice = cli.add_mutually_exclusive_group(required=True)
    choice.add_argument("--update-shell", action="store_true", help="may edit login shell configuration")
    choice.add_argument("--upgrade-all", action="store_true", help="affects EVERY uv tool owned by the login")
    args = cli.parse_args(argv)
    deploy = update_shell if args.update_shell else upgrade_tools
    return await execute(load_inventory(args.inventory), (*BOOTSTRAP, ("maintenance", deploy)),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
