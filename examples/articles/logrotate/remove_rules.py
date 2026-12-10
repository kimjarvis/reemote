# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove every drop-in, fixture log and script the article creates.

The deploy loops ``ALL_DROPINS`` (the app, size-based and three per-app rules)
issuing ``logrotate.rule`` with ``present=False``, then ``files.directory``
removes the fixture log dir and ``files.file`` the reload script. It cleans up
only what the article owns, all via ``privilege_kwargs``.

Run it with::

    uv run python examples/articles/logrotate/remove_rules.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, logrotate, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from app_rule import APP_DROPIN
from logrotate_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)
from multi_app import DROPIN_DIR, RULES
from size_based import LARGE_DROPIN
from stage_logs import LOG_DIR, RELOAD_SCRIPT

__all__ = ["ALL_DROPINS", "INVENTORY", "deploy", "main"]

ALL_DROPINS = (
    APP_DROPIN,
    LARGE_DROPIN,
    *(f"{DROPIN_DIR}/{basename}" for basename, *_rest in RULES),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    for config_file in ALL_DROPINS:
        yield op(
            logrotate.rule,
            name=f"Remove {config_file.rsplit('/', 1)[-1]}",
            paths=(),
            config_file=config_file,
            present=False,
            **become,
        )
    yield op(
        files.directory,
        name="Remove fixture log directory",
        path=LOG_DIR,
        present=False,
        **become,
    )
    yield op(
        files.file,
        name="Remove reload script",
        path=RELOAD_SCRIPT,
        present=False,
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
