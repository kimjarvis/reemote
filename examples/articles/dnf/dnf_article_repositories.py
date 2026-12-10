# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Configure EPEL on the demo EL hosts, or manage a disabled vendor repo file.

``--mode epel`` installs ``epel-release`` then a monitoring pair with
``enable_repos=("epel", "crb")`` and an ``exclude`` debuginfo entry, while
``--mode vendor`` (and ``remove-vendor``) writes or removes a ``dnf.repo`` file
for a disabled, gpg-checked Docker CE repository. Everything is ``sudo`` and
guarded ``when=is_redhat``.

Run it with::

    uv run python examples/articles/dnf/dnf_article_repositories.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser

VENDOR_ID = "reemote-article-docker"


def deploy(host):
    yield op(
        dnf.packages,
        name="Install the EPEL repository definition",
        packages=("epel-release",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install monitoring tools with EPEL and CRB available",
        packages=("htop", "sysstat"),
        enable_repos=("epel", "crb"),
        exclude=("htop-debuginfo",),
        sudo=True,
        when=is_redhat,
    )


def build_vendor(*, present=True):
    def deploy(host):
        yield op(
            dnf.repo,
            name="Manage the disabled article vendor repository",
            src=VENDOR_ID,
            baseurl="https://download.docker.com/linux/centos/$releasever/$basearch/stable",
            description="Reemote article Docker CE example (disabled)",
            enabled=False,
            gpgcheck=True,
            gpgkey="https://download.docker.com/linux/centos/gpg",
            present=present,
            sudo=True,
            when=is_redhat,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--mode", choices=("epel", "vendor", "remove-vendor"), default="epel")
    args = cli.parse_args(argv)
    selected = deploy if args.mode == "epel" else build_vendor(present=args.mode == "vendor")
    return await execute(load_inventory(args.inventory), selected, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
