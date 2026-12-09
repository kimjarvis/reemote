# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage the fixture logs and reload script used by the logrotate article rules.

The deploy creates ``LOG_DIR`` owned by root:adm, ``files.install``-s a fixed
number of dated ``_fixture`` lines into the app/api/worker/proxy/large logs,
and installs the ``RELOAD_SCRIPT`` postrotate helper at mode ``0755``. It sets
up only the lab's fixture state, elevating per family with
``privilege_kwargs``; other scripts import its path constants.

Run it with::

    uv run python examples/articles/logrotate/stage_logs.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from logrotate_article_common import (
    INVENTORY,
    execute,
    parse_apply_flag,
    privilege_kwargs,
)

__all__ = [
    "API_LOG",
    "APP_LOG",
    "INVENTORY",
    "LARGE_LOG",
    "LOG_DIR",
    "LOG_FILES",
    "PROXY_LOG",
    "RELOAD_LOG",
    "RELOAD_SCRIPT",
    "RELOAD_SCRIPT_TEXT",
    "WORKER_LOG",
    "deploy",
    "main",
]

LOG_DIR = "/var/log/reemote-logrotate-article"
APP_LOG = f"{LOG_DIR}/app.log"
API_LOG = f"{LOG_DIR}/api.log"
WORKER_LOG = f"{LOG_DIR}/worker.log"
PROXY_LOG = f"{LOG_DIR}/proxy.log"
LARGE_LOG = f"{LOG_DIR}/large.log"
RELOAD_SCRIPT = "/usr/local/sbin/reemote-logrotate-article-reload.sh"
RELOAD_LOG = f"{LOG_DIR}/postrotate.log"
RELOAD_SCRIPT_TEXT = (
    "#!/bin/sh\n"
    f"printf 'reloaded %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
    f">> {RELOAD_LOG}\n"
)


def _fixture(name: str, lines: int) -> str:
    return "".join(
        f"[2026-12-01 {index % 24:02d}:00:00] {name} INFO scheduled entry {index}\n"
        for index in range(lines)
    )


LOG_FILES = {
    APP_LOG: _fixture("app", 6),
    API_LOG: _fixture("api", 6),
    WORKER_LOG: _fixture("worker", 6),
    PROXY_LOG: _fixture("proxy", 6),
    LARGE_LOG: _fixture("large", 24),
}


def deploy(host: Host) -> Generator[OperationRequest]:
    become = privilege_kwargs(host.family)
    yield op(
        files.directory,
        name="Create fixture log directory",
        path=LOG_DIR,
        user="root",
        group="adm",
        mode="0755",
        **become,
    )
    for path, content in LOG_FILES.items():
        yield op(
            files.install,
            name=f"Stage {path.rsplit('/', 1)[-1]}",
            content=content,
            dest=path,
            user="root",
            group="adm",
            mode="0640",
            **become,
        )
    yield op(
        files.install,
        name="Install reload script",
        content=RELOAD_SCRIPT_TEXT,
        dest=RELOAD_SCRIPT,
        user="root",
        group="root",
        mode="0755",
        **become,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
