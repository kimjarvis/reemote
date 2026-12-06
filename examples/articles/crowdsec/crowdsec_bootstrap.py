# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install native CrowdSec and WireGuard; pass a reviewed vendor public signing key."""

import asyncio
import sys
from pathlib import Path

from reemote import apt, files, op, wireguard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    INTERFACE,
    NO_FLEET,
    eligible,
    execute,
    load_inventory,
    parser,
)

REPOSITORY = (
    "deb [signed-by=/etc/apt/keyrings/reemote-crowdsec.asc] "
    "https://packagecloud.io/crowdsec/crowdsec/any any main"
)


def build_deploy(inventory, key_bytes):
    selected = frozenset(entry["host"] for entry in inventory)

    def deploy(host):
        if not eligible(host) or host.name not in selected:
            return
        yield op(
            apt.packages,
            name="Install repository prerequisites",
            packages=("ca-certificates", "gnupg", "apt-transport-https"),
            update=True,
            cache_valid_time=3600,
            sudo=True,
        )
        yield op(
            files.install,
            name="Trust reviewed CrowdSec signing key",
            content=key_bytes.decode("ascii"),
            dest="/etc/apt/keyrings/reemote-crowdsec.asc",
            user="root",
            group="root",
            mode="0644",
            sudo=True,
        )
        yield op(
            apt.repo,
            name="Add CrowdSec repository",
            src=REPOSITORY,
            filename="reemote-crowdsec",
            update_cache=True,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Install native security tools",
            packages=("crowdsec", "wireguard-tools"),
            sudo=True,
        )
        yield op(
            wireguard.ensure_keypair,
            name="Keep target-local WireGuard identity",
            interface=INTERFACE,
            sudo=True,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--repo-key",
        type=Path,
        help="reviewed ASCII-armored public key (required once a fleet is present)",
    )
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    if args.repo_key is None:
        cli.error("--repo-key is required when the inventory has a CrowdSec fleet")
    key = args.repo_key.read_bytes()
    if not key.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----"):
        raise ValueError("--repo-key must contain an ASCII-armored public signing key")
    await execute(inventory, build_deploy(inventory, key), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
