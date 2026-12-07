# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install nginx, then batch development packages; optionally remove only tree."""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser


def deploy(host):
    yield op(
        dnf.packages,
        name="Install nginx",
        packages=("nginx",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install development tools in one transaction",
        packages=("git", "gcc", "make", "cmake", "python3-devel", "openssl-devel", "tree"),
        sudo=True,
        when=is_redhat,
    )


def remove_tree(host):
    yield op(
        dnf.packages,
        name="Remove the demonstration tree package",
        packages=("tree",),
        present=False,
        sudo=True,
        when=is_redhat,
    )


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--remove-tree", action="store_true")
    args = cli.parse_args(argv)
    return await execute(
        load_inventory(args.inventory),
        remove_tree if args.remove_tree else deploy,
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
