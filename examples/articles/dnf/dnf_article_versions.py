# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pin an operator-selected available VERSION-RELEASE or quoted version glob.

``--version`` is only demanded by ``--apply``: a bare invocation previews the
article's own demo pin, ``DEMO_VERSION``, so a sweep that runs the example with
no arguments still shows the plan instead of stopping in ``argparse``.

Run it with::

    uv run python examples/articles/dnf/dnf_article_versions.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser

DEMO_VERSION = "2.*"


def build_deploy(*, package="tree", version=DEMO_VERSION, allow_downgrade=False):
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
    cli.add_argument("--version", help="available VERSION-RELEASE or glob")
    cli.add_argument("--allow-downgrade", action="store_true")
    args = cli.parse_args(argv)
    if args.apply and not args.version:
        cli.error("--apply requires --version; a preview falls back to the demo pin")
    deploy = build_deploy(
        package=args.package, version=args.version or DEMO_VERSION,
        allow_downgrade=args.allow_downgrade,
    )
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
