# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Caddy version, validation and service facts from the Ubuntu hosts."""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CaddyConfigValidation,
    CaddyServiceEnabled,
    CaddyServiceState,
    CaddyVersion,
    Host,
    gather_fact,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import INVENTORY

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        versions = await gather_fact(hosts, CaddyVersion)
        validations = await gather_fact(hosts, CaddyConfigValidation)
        states = await gather_fact(hosts, CaddyServiceState)
        enabled = await gather_fact(hosts, CaddyServiceEnabled)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(
            json.dumps(
                {
                    "host": host.name,
                    "version": versions[host.name],
                    "validation": validations[host.name],
                    "state": states[host.name],
                    "enabled": enabled[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
