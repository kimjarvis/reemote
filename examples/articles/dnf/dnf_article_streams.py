# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable Node.js 20 only on EL8/EL9; refuse implicit stream switches.

The deploy issues ``dnf.module`` for the nodejs ``20`` stream then
``dnf.packages`` for nodejs, both ``sudo`` and guarded ``when=is_redhat``.
Before running, it gathers ``server.LinuxDistribution`` to keep only EL8/EL9
hosts and ``dnf.DnfEnabledModules`` to abort if a different nodejs stream is
already enabled, so the example never silently switches streams.

Run it with::

    uv run python examples/articles/dnf/dnf_article_streams.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import dnf, op, server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dnf_article_common import execute, is_redhat, load_inventory, parser, read_fact

EL_IDS = frozenset({"rhel", "centos", "rocky", "almalinux"})


def deploy(host):
    yield op(
        dnf.module,
        name="Enable the Node.js 20 stream",
        module="nodejs",
        stream="20",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install Node.js from the selected stream",
        packages=("nodejs",),
        sudo=True,
        when=is_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    distributions = await read_fact(inventory, server.LinuxDistribution)
    selected = []
    for entry in inventory:
        info = distributions[entry["host"]]
        if info.get("release_meta", {}).get("ID") in EL_IDS and info.get("major") in (8, 9):
            selected.append(entry)
        else:
            print(f"{entry['host']}: skip module streams (this example requires EL8/EL9)")
    enabled = await read_fact(selected, dnf.DnfEnabledModules)
    for host_name, rows in enabled.items():
        if any(row["name"] == "nodejs" and row["stream"] != "20" for row in rows):
            raise ValueError(f"{host_name}: another Node.js stream is enabled; plan a separate migration")
    return await execute(selected, deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
