# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run Caddy's explicit, read-only Caddyfile validation on Ubuntu/RedHat hosts.

A single ``caddy.validate`` request is the whole deploy. The operation is
deliberately stateless -- it always yields ``caddy validate`` and never infers
convergence from a fact -- so it is shown separate from ``caddy.config``, whose
own reload already validates before swapping. A non-zero validator exit fails
the apply phase without touching the live configuration.

Run it with::

    uv run python examples/articles/caddy/validate.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import (
    INVENTORY,
    execute,
    is_ubuntu_or_redhat,
    parse_apply_flag,
)

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Always run the validator; a non-zero exit fails the apply phase."""
    yield op(
        caddy.validate,
        name="Validate the live Caddyfile",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
