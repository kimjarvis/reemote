# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pin an operator-selected available VERSION-RELEASE or quoted version glob."""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser


def build_deploy(*, package="tree", version="2.*", allow_downgrade=False):
    def deploy(host):
        yield op(
            dnf.packages,
            name=f"Ensure {package}={version}",
            packages=(f"{package}={version}",),
            allow_downgrade=allow_downgrade,
            sudo=True,
            when=is_redhat,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--package", default="tree")
    cli.add_argument("--version", required=True, help="available VERSION-RELEASE or glob")
    cli.add_argument("--allow-downgrade", action="store_true")
    args = cli.parse_args(argv)
    deploy = build_deploy(
        package=args.package, version=args.version, allow_downgrade=args.allow_downgrade
    )
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
