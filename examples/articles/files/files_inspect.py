# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read typed file facts; --check requires the lab files and protected-file policy.

Built with ``mutating=False``, ``collect`` gathers ``files.FileExists`` for
every managed path plus ``File``, ``FileContents``, ``Directory``,
``Sha256File``, ``FileLink`` and ``SameFile`` facts, printing the combined rows
as JSON. Protected paths are read unprivileged first and retried with the
host's own escalation tool, so a mixed-family fleet needs no branching;
``--check`` exits non-zero when the lab is incomplete.

Run it with::

    uv run python examples/articles/files/files_inspect.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, files, gather_fact

sys.path.insert(0, str(Path(__file__).resolve().parent))
from files_article_common import (
    HARD_LINK,
    LINKS,
    MANAGED_FILES,
    RELEASE_FILE,
    ROOT_CONFIG,
    ROOT_DIR,
    SCRIPT_FILE,
    load_inventory,
    parser,
)


async def collect(hosts):
    # Every read is a fact: the protected paths are read unprivileged first and
    # retried with whatever escalation tool the host ships, so a mixed-family
    # fleet needs no per-host branching here.
    presence = {}
    for path in MANAGED_FILES:
        presence[path] = await gather_fact(hosts, files.FileExists, path)
    metadata = await gather_fact(hosts, files.File, ROOT_CONFIG)
    content = await gather_fact(hosts, files.FileContents, ROOT_CONFIG)
    directory = await gather_fact(hosts, files.Directory, ROOT_DIR)
    digest = await gather_fact(hosts, files.Sha256File, SCRIPT_FILE)
    targets = {}
    for path in LINKS:
        targets[path] = await gather_fact(hosts, files.FileLink, path)
    same = await gather_fact(hosts, files.SameFile, RELEASE_FILE, HARD_LINK)
    return {
        host.name: {
            "present": {path: values[host.name] for path, values in presence.items()},
            "metadata": metadata[host.name], "content": content[host.name],
            "directory": directory[host.name], "sha256": digest[host.name],
            "links": {path: values[host.name] for path, values in targets.items()},
            "same_inode": same[host.name],
        }
        for host in hosts
    }


def lab_is_ready(rows):
    for row in rows.values():
        metadata = row["metadata"]
        if not all(row["present"].values()) or not isinstance(metadata, dict):
            return False
        if (metadata["user"], metadata["group"], metadata["mode"]) != ("root", "root", 600):
            return False
        if "workers = 4" not in (row["content"] or "").splitlines():
            return False
        if not row["same_inode"] or not all(
            target == RELEASE_FILE for target in row["links"].values()
        ):
            return False
    return bool(rows)


async def main(argv=None):
    cli = parser(__doc__, mutating=False)
    cli.add_argument("--check", action="store_true", help="fail when the lab is incomplete")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print("No hosts in the inventory; nothing to do.")
        return {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        rows = await collect(hosts)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    print(json.dumps(rows, indent=2, default=str))
    if args.check and not lab_is_ready(rows):
        raise SystemExit(1)
    return rows


if __name__ == "__main__":
    asyncio.run(main())
