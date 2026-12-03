# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Incus from the Ubuntu archive and initialize the daemon once."""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, apt, gather_action, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from incus_article_common import execute, is_ubuntu, load_inventory, parser

PACKAGE = "incus"
PROBE_COMMAND = "incus storage list --format json"
INIT_COMMAND = "incus admin init --minimal"


def deploy(host):
    yield op(
        apt.packages,
        name="Install Incus",
        packages=(PACKAGE,),
        sudo=True,
        when=is_ubuntu,
    )


async def initialize(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        probes = await gather_action(hosts, Shell, command=PROBE_COMMAND, sudo=True)
        uninitialized = [
            host
            for host in hosts
            if probes[host.name]["exit_status"] != 0
            or probes[host.name]["stdout"].strip() in ("", "[]")
        ]
        if not uninitialized:
            print("Incus is already initialized on every host")
            return {}
        results = await gather_action(
            uninitialized, Shell, command=INIT_COMMAND, sudo=True
        )
        for host in uninitialized:
            result = results[host.name]
            if result["exit_status"]:
                raise RuntimeError(
                    f"{host.name}: incus admin init failed: {result['stderr'].strip()}"
                )
            print(f"{host.name}: Incus initialized")
        return results
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    report = await execute(inventory, deploy, apply_changes=args.apply)
    if report is not None:
        await initialize(inventory)


if __name__ == "__main__":
    asyncio.run(main())
