# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read logrotate's version, parsed rules and last-rotation state from real hosts.

A read-only pass gathers ``LogrotateVersion`` and the parsed
``LogrotateConfig`` facts, then, because the root-owned status file returns
empty to an unprivileged read, runs the ``LogrotateStatus`` command through
``host.run_shell_privileged_auto`` and reuses the fact's parser, printing each
section. Nothing is deployed.

Run it with::

    uv run python examples/articles/logrotate/inspect_logrotate.py
"""

import asyncio
import json
import shlex
import sys
from pathlib import Path

from reemote import (
    Host,
    LogrotateConfig,
    LogrotateStatus,
    LogrotateVersion,
    gather_fact,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from logrotate_article_common import INVENTORY

__all__ = ["INVENTORY", "STATUS_SHELL", "main"]

# The status file is root-owned (mode 0640 on Ubuntu and RedHat, and Alpine
# keeps it off-limits too), so the unprivileged fact read comes back empty.
# The script runs the fact's own guarded command elevated and reuses the
# fact's parser; run_shell_privileged_auto picks sudo or doas per host.
STATUS_SHELL = f"sh -c {shlex.quote(LogrotateStatus.COMMAND)}"


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        versions = await gather_fact(hosts, LogrotateVersion)
        configs = await gather_fact(hosts, LogrotateConfig)
        statuses = {}
        for host in hosts:
            stdout = await host.run_shell_privileged_auto(STATUS_SHELL)
            statuses[host.name] = LogrotateStatus.parse(stdout.splitlines())
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: logrotate version ==")
        print(versions[host.name])
        print(f"== {host.name}: parsed rules ==")
        print(json.dumps(configs[host.name], indent=2))
        print(f"== {host.name}: last-rotation status ==")
        print(json.dumps(statuses[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
