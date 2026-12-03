# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compose the article's individual requests into one two-factor deploy."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from configure_global import deploy as configure_deploy
from enable_sshd import deploy as enable_sshd_deploy
from enable_sudo import deploy as enable_sudo_deploy
from exempt_accounts import deploy as exempt_deploy
from install_u2f import deploy as install_deploy
from pam_u2f_article_common import INVENTORY, execute, parse_apply_flag
from sync_mappings import deploy as sync_deploy

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield the article's requests in dependency order: install, configure,
    enroll, then protect each service."""
    yield from install_deploy(host)
    yield from configure_deploy(host)
    yield from sync_deploy(host)
    yield from enable_sudo_deploy(host)
    yield from enable_sshd_deploy(host)
    yield from exempt_deploy(host)


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
