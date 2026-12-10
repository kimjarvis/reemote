# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a named DNF group, with an explicit package-erasing removal switch.

A single ``dnf.group`` request installs the group's mandatory and default
packages, or forgets the group record under ``--remove``; ``--remove-packages``
additionally erases the member packages and is rejected unless ``--remove`` is
also given. The operation is ``sudo``-elevated and guarded ``when=is_redhat``
so it only lands on Enterprise Linux hosts.

Run it with::

    uv run python examples/articles/dnf/dnf_article_groups.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser


def build_deploy(*, group="Development Tools", remove=False, remove_packages=False):
    def deploy(host):
        yield op(
            dnf.group,
            name=f"{'Remove' if remove else 'Install'} {group}",
            group=group,
            groups=("mandatory", "default"),
            present=not remove,
            remove_packages=remove_packages,
            sudo=True,
            when=is_redhat,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--group", default="Development Tools")
    cli.add_argument("--remove", action="store_true", help="forget the group record")
    cli.add_argument("--remove-packages", action="store_true", help="also erase group packages")
    args = cli.parse_args(argv)
    if args.remove_packages and not args.remove:
        cli.error("--remove-packages requires --remove")
    deploy = build_deploy(
        group=args.group, remove=args.remove, remove_packages=args.remove_packages
    )
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
