# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage /etc/security/pam_u2f.conf with ``pam_u2f.configure_pam_u2f``."""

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
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["INVENTORY", "SETTINGS", "deploy", "main"]

SETTINGS = (
    ("authfile", "/etc/u2f_mappings"),
    ("cue", ""),
    ("origin", "pam://reemote-u2f-demo"),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        pam_u2f.configure_pam_u2f,
        name="Configure pam-u2f globally",
        settings=SETTINGS,
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
