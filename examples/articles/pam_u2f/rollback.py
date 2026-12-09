# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove the article's second-factor rules and restore the sshd options.

Three ``files.transform`` requests undo the article: ``strip_u2f_rules`` drops
the sshd and sudo ``pam_u2f.so`` and exemption lines while keeping everything
else, and ``restore_sshd_options`` resets the authentication methods back to
key-only and disables the interactive prompt. Each elevates with
``privilege_kwargs(host.family)``.

Run it with::

    uv run python examples/articles/pam_u2f/rollback.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from enable_sshd import SSHD_CONFIG_PATH, SSHD_RULE, set_ssh_option
from enable_sudo import SUDO_RULE
from exempt_accounts import SKIP_LINE
from pam_u2f_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["INVENTORY", "PAM_SSHD_PATH", "PAM_SUDO_PATH", "deploy", "main", "strip_u2f_rules"]

PAM_SSHD_PATH = "/etc/pam.d/sshd"
PAM_SUDO_PATH = "/etc/pam.d/sudo"


def strip_u2f_rules(current: str | None) -> str:
    """Drop the article's pam_u2f.so and exemption lines, keep everything else."""
    removed = {SSHD_RULE, SUDO_RULE, SKIP_LINE}
    lines = [line for line in (current or "").splitlines() if line.strip() not in removed]
    return "\n".join(lines) + ("\n" if lines else "")


def restore_sshd_options(current: str | None) -> str:
    text = set_ssh_option(current, "AuthenticationMethods", "publickey")
    return set_ssh_option(text, "KbdInteractiveAuthentication", "no")


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.transform,
        name="Strip U2F rule from sshd PAM stack",
        path=PAM_SSHD_PATH,
        transform=strip_u2f_rules,
        mode="0644",
        **become,
    )
    yield op(
        files.transform,
        name="Strip U2F rule from sudo PAM stack",
        path=PAM_SUDO_PATH,
        transform=strip_u2f_rules,
        mode="0644",
        **become,
    )
    yield op(
        files.transform,
        name="Restore sshd authentication options",
        path=SSHD_CONFIG_PATH,
        transform=restore_sshd_options,
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
