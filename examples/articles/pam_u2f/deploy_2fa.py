# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compose the article's individual requests into one two-factor deploy.

Its ``deploy`` chains the article's per-step deploys -- install, configure,
sync mappings, enable sudo, enable sshd and exempt accounts -- in dependency
order into a single generator, showing how the separately reviewable scripts
compose into one role-style run. Every step keeps its own family-aware
escalation, and the combined deploy runs through the shared preview-first
``execute``.

The two PAM steps keep their ``can_protect_*`` guards, so ``execute`` is told that
this row protects both ``sudo`` and ``sshd``: the snapshots behind those guards are
filled before the preview, and a host missing either service file or the module
plans as skipped while the hosts that can carry the rules still run. The guard
reads the state *ahead* of the run, so on a host that still needs the package the
first ``--apply`` installs it and leaves both rules skipped, and the next run
protects them -- the conservative order, since a rule naming a module PAM cannot
load denies login.

Run it with::

    uv run python examples/articles/pam_u2f/deploy_2fa.py
"""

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
    await execute(
        deploy, apply_changes=parse_apply_flag(__doc__), protects=("sudo", "sshd")
    )


if __name__ == "__main__":
    asyncio.run(main())
