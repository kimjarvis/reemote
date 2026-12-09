# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the pam-u2f package with ``pam_u2f.install_pam_u2f``.

One ``pam_u2f.install_pam_u2f`` request ensures the distro pam-u2f package is
present, elevating through ``privilege_kwargs(host.family)`` so the sudo-less
Alpine image uses doas. It is the first step the other rows depend on and
converges to a no-op once installed.

Run it with::

    uv run python examples/articles/pam_u2f/install_u2f.py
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
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        pam_u2f.install_pam_u2f,
        name="Install pam-u2f",
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
