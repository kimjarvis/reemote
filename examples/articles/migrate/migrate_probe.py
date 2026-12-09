# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 2: probe Apache and select version-specific settings from the result.

After the install stream, ``act(Shell, PROBE)`` runs ``apache2 -v`` (raising if
it fails), ``parse_version`` reads the version, and ``select_version_settings``
looks up the frozen ``VERSION_SETTINGS`` table, which ``files.install`` records
to a state file. It runs through ``execute_waves`` so the act barrier resolves
before the dependent write.

Run it with::

    uv run python examples/articles/migrate/migrate_probe.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, Shell, files, op
from reemote.stages import StageItem, act

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute_waves, parse_apply_flag
from migrate_install import deploy as install

__all__ = [
    "PROBE",
    "VERSION_SETTINGS",
    "deploy",
    "main",
    "parse_version",
    "select_version_settings",
]

PROBE = "/usr/sbin/apache2 -v"
VERSION_SETTINGS = {
    "2.2": ("2.2", "000-default"),
    "2.4": ("2.4", "000-default.conf"),
}


def parse_version(stdout: str) -> str:
    """Parse the third banner field's slash-separated version."""
    fields = stdout.split()
    if len(fields) < 3 or "/" not in fields[2]:
        raise ValueError(f"cannot parse Apache version from {stdout!r}")
    return fields[2].split("/")[1]


def select_version_settings(version: str) -> tuple[str, str]:
    """Select the frozen vars table for the probed major.minor version."""
    key = ".".join(version.split(".")[:2])
    try:
        return VERSION_SETTINGS[key]
    except KeyError as exc:
        raise ValueError(f"unsupported Apache version: {version}") from exc


def deploy(host: Host) -> Generator[StageItem]:
    yield from install(host)
    result = yield act(Shell, command=PROBE, name="apache -v")
    if result["exit_status"] != 0:
        raise ValueError(
            f"{host.name}: Apache probe failed: {result['stderr'].strip()}"
        )
    version = parse_version(result["stdout"])
    vhosts_version, default_vhost_filename = select_version_settings(version)
    yield op(
        files.install,
        name="Record Apache version and vars",
        content=f"{version}\n{vhosts_version}\n{default_vhost_filename}\n",
        dest="/var/lib/apache2/migrated-version",
        mode="0644",
        sudo=True,
    )


async def main() -> None:
    await execute_waves(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
