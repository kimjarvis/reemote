# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Exempt a service-account group from the second factor without a custom module.

Three requests create the exemption: ``server.group`` ensures the exempt group,
``server.user`` appends the monitoring service account to it, and a
``files.transform`` inserts a ``pam_succeed_if`` ingroup skip line immediately
before the article's ``pam_u2f.so`` rule in the sshd PAM stack. No custom PAM
module is needed, and every request elevates per family.

Run it with::

    uv run python examples/articles/pam_u2f/exempt_accounts.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op, server

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from enable_sshd import SSHD_RULE
from pam_u2f_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["EXEMPT_GROUP", "INVENTORY", "PAM_SSHD_PATH", "deploy", "main", "skip_exempt_group"]

EXEMPT_GROUP = "nou2f"
PAM_SSHD_PATH = "/etc/pam.d/sshd"
EXEMPT_SERVICE_ACCOUNT = "monitoring"
SKIP_LINE = (
    f"auth [success=1 default=ignore] pam_succeed_if.so user ingroup {EXEMPT_GROUP}"
)


def skip_exempt_group(current: str | None) -> str:
    """Insert the exemption rule immediately before the article's pam_u2f.so rule."""
    lines = (current or "").splitlines()
    if SKIP_LINE in lines:
        return "\n".join(lines) + "\n"
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped == SSHD_RULE:
            lines.insert(index, SKIP_LINE)
            break
    else:
        return "\n".join(lines) + ("\n" if lines else "")
    return "\n".join(lines) + "\n"


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        server.group,
        name="Ensure the U2F exempt group",
        group=EXEMPT_GROUP,
        **become,
    )
    yield op(
        server.user,
        name=f"Add {EXEMPT_SERVICE_ACCOUNT} to {EXEMPT_GROUP}",
        user=EXEMPT_SERVICE_ACCOUNT,
        groups=(EXEMPT_GROUP,),
        append=True,
        **become,
    )
    yield op(
        files.transform,
        name="Skip the second factor for exempt accounts",
        path=PAM_SSHD_PATH,
        transform=skip_exempt_group,
        mode="0644",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
