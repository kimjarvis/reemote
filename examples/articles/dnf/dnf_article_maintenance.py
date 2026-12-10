# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Separate named-package upgrades from cache work and whole-system updates.

Four ``--mode`` variants each yield one ``sudo`` DNF request guarded
``when=is_redhat``: ``latest`` upgrades named TLS packages with
``latest=True``, ``refresh`` rebuilds only the BaseOS and AppStream metadata
via ``dnf.makecache``, ``clean`` clears cached packages with ``dnf.clean``, and
``upgrade`` runs a full ``dnf.update``. Applying ``--mode upgrade``
additionally demands ``--confirm-system-upgrade`` so a whole-system bump is
never accidental.

Run it with::

    uv run python examples/articles/dnf/dnf_article_maintenance.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser


def latest(host):
    yield op(
        dnf.packages,
        name="Update selected TLS packages",
        packages=("openssl", "ca-certificates"),
        latest=True,
        sudo=True,
        when=is_redhat,
    )


def refresh(host):
    yield op(
        dnf.makecache,
        name="Refresh only BaseOS and AppStream metadata",
        repos=("baseos", "appstream"),
        sudo=True,
        when=is_redhat,
    )


def clean(host):
    yield op(dnf.clean, name="Clean cached packages", what="packages", sudo=True, when=is_redhat)


def upgrade(host):
    yield op(dnf.update, name="Update the entire system", sudo=True, when=is_redhat)


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--mode", choices=("latest", "refresh", "clean", "upgrade"), default="latest")
    cli.add_argument("--confirm-system-upgrade", action="store_true")
    args = cli.parse_args(argv)
    if args.mode == "upgrade" and args.apply and not args.confirm_system_upgrade:
        cli.error("--apply --mode upgrade requires --confirm-system-upgrade")
    deploy = {"latest": latest, "refresh": refresh, "clean": clean, "upgrade": upgrade}[args.mode]
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
