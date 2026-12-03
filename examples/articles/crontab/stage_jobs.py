# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install harmless scripts used by the crontab article jobs."""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crontab_article_common import INVENTORY, execute, is_ubuntu, parse_apply_flag

__all__ = [
    "ARTICLE_DIR",
    "INVENTORY",
    "ROOT_DIR",
    "ROOT_LOG_PATH",
    "ROOT_SCRIPT_PATH",
    "SCRIPTS",
    "SYSTEM_COMMAND",
    "SYSTEM_SCRIPT",
    "deploy",
    "main",
]

ARTICLE_DIR = "/tmp/reemote-crontab-article"
ROOT_DIR = "/usr/local/sbin/reemote-crontab-article"
ROOT_SCRIPT_PATH = f"{ROOT_DIR}/system_backup.sh"
ROOT_LOG_PATH = "/var/log/reemote-crontab-article-system-backup.log"
SYSTEM_COMMAND = f"{ROOT_SCRIPT_PATH} >> {ROOT_LOG_PATH} 2>&1"
SCRIPTS = {
    f"{ARTICLE_DIR}/record.sh": (
        "#!/bin/sh\n"
        "printf '%s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/runs.log\n"
    ),
    f"{ARTICLE_DIR}/backup.sh": (
        "#!/bin/sh\n"
        "printf 'backup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/backup.log\n"
    ),
    f"{ARTICLE_DIR}/startup.sh": (
        "#!/bin/sh\n"
        "printf 'startup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
        f">> {ARTICLE_DIR}/startup.log\n"
    ),
}
SYSTEM_SCRIPT = (
    "#!/bin/sh\n"
    "printf 'system backup %s %s\\n' \"$(date -u +%FT%TZ)\" \"$(hostname)\" "
    f">> {ROOT_LOG_PATH}\n"
)


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        files.directory,
        name="Create root-owned system script directory",
        path=ROOT_DIR,
        user="root",
        group="root",
        mode="0755",
        sudo=True,
        when=is_ubuntu,
    )
    for path, content in SCRIPTS.items():
        yield op(
            files.install,
            name=f"Install {path.rsplit('/', 1)[-1]}",
            content=content,
            dest=path,
            mode="0755",
            when=is_ubuntu,
        )
    yield op(
        files.install,
        name="Install root-owned system backup script",
        content=SYSTEM_SCRIPT,
        dest=ROOT_SCRIPT_PATH,
        mode="0755",
        user="root",
        group="root",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        files.file,
        name="Create root-owned system backup log",
        path=ROOT_LOG_PATH,
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
