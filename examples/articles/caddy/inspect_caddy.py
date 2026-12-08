# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Caddy version, validation and service facts from the Ubuntu/RedHat hosts.

Materialize lazy SSH hosts, gather each fact concurrently and print one JSON
record per host. A freshly reprovisioned Ubuntu or RedHat host may ship no
``caddy``, so the read-only gather -- not any deploy -- is what fails first; the
script first awaits ``provision_caddy`` from ``examples/modules/caddy/``, which
installs the archive package idempotently (apt or dnf by family, EPEL first on
Enterprise Linux). Missing executables report None; all connections are closed
in a finally block, and pytest never runs this against a real host.

Run it with::

    uv run python examples/articles/caddy/inspect_caddy.py
"""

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
_MODULES_DIR = _HERE.parents[1] / "modules" / "caddy"
for _dir in (_HERE, _MODULES_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
from caddy_article_common import INVENTORY
from provision_caddy import provision_caddy

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    # Install Caddy first, so the four fact reads below run against a real binary
    # instead of exiting 127 (see provision_caddy.py). The ``caddy`` binary is not
    # installed by any fact here and every read runs over SSH, so a host with no
    # ``caddy`` would exit 127 in the gather; the prerequisite lives with the tool.
    print("\n== Provisioning caddy (provision_caddy.py) ==")
    await provision_caddy(INVENTORY)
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
