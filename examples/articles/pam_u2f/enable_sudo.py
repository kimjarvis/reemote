# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Require a registered key for sudo with ``pam_u2f.enable_pam_u2f_service``.

One ``pam_u2f.enable_pam_u2f_service`` request inserts the article's
``pam_u2f.so`` rule into the sudo PAM stack, elevating through
``privilege_kwargs(host.family)``. It is the sudo companion to the sshd row,
reusing the same ``AUTHFILE`` the mappings script installs.

**Host prerequisite.** The operation refuses to create a missing
``/etc/pam.d/sudo``, and a rule naming a module the host does not have denies
sudo rather than hardening it, so the snapshot probe fills ``when=can_protect_sudo``
ahead of the preview: a host missing either plans ``[skipped: when guard
can_protect_sudo]`` instead of failing the run for the hosts that pass. On a stock
Alpine image that is the expected answer -- no sudo package means no
``/etc/pam.d/sudo`` at all. Run ``install_u2f.py --apply`` first for the module.

Run it with::

    uv run python examples/articles/pam_u2f/enable_sudo.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, op, pam_u2f

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_article_common import (
    INVENTORY,
    can_protect_sudo,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from sync_mappings import AUTHFILE

__all__ = ["INVENTORY", "SUDO_RULE", "deploy", "main"]

SUDO_RULE = f"auth required pam_u2f.so authfile={AUTHFILE} cue"


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        pam_u2f.enable_pam_u2f_service,
        name="Require U2F for sudo",
        service="sudo",
        rule=SUDO_RULE,
        when=can_protect_sudo,
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(
        deploy, apply_changes=parse_apply_flag(__doc__), protects=("sudo",)
    )


if __name__ == "__main__":
    asyncio.run(main())
