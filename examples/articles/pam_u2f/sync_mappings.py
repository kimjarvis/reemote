# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Synchronize manually enrolled credentials with ``pam_u2f.sync_u2f_mappings``.

One ``pam_u2f.sync_u2f_mappings`` request writes the ``MAPPINGS`` table of
keyhandle, userkey, cosetype and option lines -- the output of running
``pamu2fcfg`` beside a physical authenticator, never a private key -- into the
demo ``AUTHFILE`` at mode ``0600``, elevating per family. Multiple credentials
for one user render colon-joined on a single line.

Run it with::

    uv run python examples/articles/pam_u2f/sync_mappings.py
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

__all__ = ["AUTHFILE", "INVENTORY", "MAPPINGS", "deploy", "main"]

AUTHFILE = "/etc/u2f_mappings"
# Replace with the ``keyhandle,userkey,cosetype,options`` output of running
# ``pamu2fcfg -u <name>`` beside a physical authenticator. Never a private key.
MAPPINGS = (
    ("alice", ("8a2f...c41d,04b3...7f9e,1,",)),
    ("bob", ("51c7...9ab0,048f...22d1,1,", "77e0...14c2,0441...b908,1,")),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        pam_u2f.sync_u2f_mappings,
        name="Install enrolled U2F credentials",
        user_mappings=MAPPINGS,
        authfile=AUTHFILE,
        mode="0600",
        **privilege_kwargs(host.family),
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
