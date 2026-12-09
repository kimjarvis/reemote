# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Explicit start, stop or restart; preview unless --apply is supplied.

``service_deploy`` rejects any action outside start/stop/restart and issues one
``fluent_bit.service`` request mapping it to ``running``/``restarted`` with
``enabled=None`` so the boot state is left untouched. The request is
``sudo``/``when=is_ubuntu_or_redhat`` and runs through the shared preview-first
``execute``.

Run it with::

    uv run python examples/articles/fluent_bit/fluent_bit_service.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import fluent_bit, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fluent_bit_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def service_deploy(action="start"):
    if action not in {"start", "stop", "restart"}:
        raise ValueError(f"unsupported service action: {action}")

    def deploy(host):
        yield op(
            fluent_bit.service,
            name=f"Fluent Bit: {action}",
            running=action != "stop",
            restarted=action == "restart",
            enabled=None,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "action",
        nargs="?",
        default="start",
        choices=("start", "stop", "restart"),
    )
    args = cli.parse_args(argv)
    await execute(
        load_inventory(args.inventory),
        service_deploy(args.action),
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
