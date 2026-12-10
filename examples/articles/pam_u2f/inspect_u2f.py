# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read pam-u2f facts from real hosts without changing anything.

A read-only pass gathers ``PamU2fInstalled``, ``PamU2fConfig``,
``PamU2fMappings`` and a ``PamServiceU2fRule`` per service (sshd and sudo),
printing each host's results. No explicit escalation flag is passed: each fact
reads unprivileged first and, only on a denial, re-reads through the host's own
tool, so one call covers every family; every host is closed in a ``finally``.

Run it with::

    uv run python examples/articles/pam_u2f/inspect_u2f.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    PamServiceU2fRule,
    PamU2fConfig,
    PamU2fInstalled,
    PamU2fMappings,
    gather_fact,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from pam_u2f_article_common import INVENTORY
from sync_mappings import AUTHFILE

__all__ = ["AUTHFILE", "INVENTORY", "SERVICES", "main"]

SERVICES = ("sshd", "sudo")


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        installed = await gather_fact(hosts, PamU2fInstalled)
        # No explicit escalation flag: each fact reads unprivileged first and,
        # only on a denial, re-reads through the host's own tool -- sudo on
        # Ubuntu/RedHat, doas on Alpine -- so one call covers every family.
        configs = await gather_fact(hosts, PamU2fConfig)
        mappings = await gather_fact(hosts, PamU2fMappings, AUTHFILE)
        rules = {
            service: await gather_fact(hosts, PamServiceU2fRule, service)
            for service in SERVICES
        }
        for host in hosts:
            print(f"== {host.name} ==")
            print("installed:", installed[host.name])
            print("config:", json.dumps(configs[host.name], indent=2))
            print("mappings:", json.dumps(mappings[host.name], indent=2))
            for service in SERVICES:
                print(f"rule {service}:", rules[service][host.name])
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
