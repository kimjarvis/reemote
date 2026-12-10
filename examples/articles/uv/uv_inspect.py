# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read all five uv facts; --check requires the Python, package and tool baseline.

It applies the idempotent bootstrap stages first (a missing uv binary makes the
gather itself fail, and a read-only script has no later stage to install it),
then gathers the uv Info, Pythons, AvailablePythons, Tools and Packages facts,
printing JSON. ``--check`` exits non-zero until the managed Python, pinned
packages and tool baseline are all present.

Run it with::

    uv run python examples/articles/uv/uv_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, files, gather_fact, uv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uv_article_common import (
    PACKAGES,
    PYTHON,
    TOOLS,
    VENV,
    execute,
    load_inventory,
    parser,
)
from uv_bootstrap import STAGES as BOOTSTRAP

# All five uv facts below shell out to ``uv``, and the module reports a missing
# executable as an error rather than an empty answer, so on a host that never ran
# the bootstrap the *gather* is what fails -- a read-only script has no later
# stage to install the tool in. The article's own bootstrap stages are therefore
# applied here first, ahead of any read; each is idempotent, so a host that
# already carries uv plans no change and sends nothing.


async def collect(hosts):
    info = await gather_fact(hosts, uv.Info)
    pythons = await gather_fact(hosts, uv.Pythons)
    available = await gather_fact(hosts, uv.AvailablePythons)
    tools = await gather_fact(hosts, uv.Tools)
    present = await gather_fact(hosts, files.FileExists, f"{VENV}/bin/activate")
    environments = [host for host in hosts if present[host.name]]
    packages = await gather_fact(environments, uv.Packages, VENV)
    return {
        host.name: {
            "info": info[host.name], "pythons": pythons[host.name],
            "available_pythons": available[host.name], "tools": tools[host.name],
            "venv_present": present[host.name], "packages": packages.get(host.name, []),
        }
        for host in hosts
    }


def lab_is_ready(rows):
    for row in rows.values():
        if not row["info"]["version"] or not row["venv_present"]:
            return False
        if not any(p["managed"] and (p["version"] == PYTHON or p["version"].startswith(PYTHON + "."))
                   for p in row["pythons"]):
            return False
        for wanted, entries in ((PACKAGES, row["packages"]), (TOOLS, row["tools"])):
            installed = {entry["name"]: entry["version"] for entry in entries}
            if any(installed.get(name) != version for name, version in
                   (spec.split("==", 1) for spec in wanted)):
                return False
    return bool(rows)


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check", action="store_true", help="fail when the lab is incomplete")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No Ubuntu hosts in the inventory; nothing to do.")
        return {}
    await execute(inventory, BOOTSTRAP, apply_changes=True)
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    print(json.dumps(rows, indent=2))
    if args.check and not lab_is_ready(rows):
        raise SystemExit(1)
    return rows


if __name__ == "__main__":
    asyncio.run(main())
