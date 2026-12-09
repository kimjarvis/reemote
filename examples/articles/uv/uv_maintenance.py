# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Opt-in account-wide tool maintenance; neither action is part of the baseline.

The policy is only demanded by ``--apply``: a bare invocation previews both
account-wide actions, so a reader sees what each of the two would do rather than
the script picking a side of its own.

Run it with::

    uv run python examples/articles/uv/uv_maintenance.py
"""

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
    choice = cli.add_mutually_exclusive_group()
    choice.add_argument("--update-shell", action="store_true", help="may edit login shell configuration")
    choice.add_argument("--upgrade-all", action="store_true", help="affects EVERY uv tool owned by the login")
    args = cli.parse_args(argv)
    if args.apply and not (args.update_shell or args.upgrade_all):
        cli.error("--apply requires --update-shell or --upgrade-all; a preview shows both")
    if args.update_shell or args.upgrade_all:
        policies = (("maintenance", upgrade_tools if args.upgrade_all else update_shell),)
    else:
        policies = (("update shell", update_shell), ("upgrade all", upgrade_tools))
    return await execute(load_inventory(args.inventory), (*BOOTSTRAP, *policies),
                         apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
