# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Clean apk repository residue off the demo hosts after the apk examples.

This is a *usage* example, not part of the library. It is the boundary teardown
of ``examples/modules/apk/``: the directory's scripts install and remove packages
and rewrite ``/etc/apk/repositories``, and every one of those writes is reversible
except the last, which has no package manager to undo it. ``apk_repository.py``
reverses its own edit before it exits -- and ``deprovision_*.py`` scripts are never
run by an example, only at the directory boundary -- so what lands here is what an
*interrupted* run leaves behind, plus the residue older forms of that example wrote
before it pinned its line per host.

What gets stripped is one thing: a **redundant alias line**. A
``https://dl-cdn.alpinelinux.org/alpine/latest-stable/community`` line names
whatever release the CDN alias resolves to *today*, so on a host pinned to a fixed
release it puts a second, newer package set in front of apk, which then prefers the
newer candidate for a shared name and asks for a soname no configured repository
provides. The failure surfaces hundreds of scripts later, in some other directory's
``apk add``. That is why the line is removed -- but only where a versioned line
(``/v3.22/community``) already provides the same repository under the same ``@tag``,
which is the duplicate the alias tempts an example into writing. A host that reaches
a repository *only* through an alias has no versioned twin and keeps its line, because
removing it would leave the host unable to install that repository at all; and no
versioned or ``edge`` line is ever named here, since those are the base image's own
configuration. So the decision is per host and depends on the file's content, which
is exactly what no static ``when`` predicate can express: the pass reads
``ApkRepositories`` as a **barrier** and branches on the answer, and therefore runs
through ``run_waves`` rather than ``run``. One ``apk.update`` follows the removals on a
host that had any, because refreshing the index is out of ``apk.repository``'s scope
and an index still naming a removed repository is residue of its own.

The pass is a no-op by construction on a clean host: no alias line, nothing yielded,
nothing elevated. Non-Alpine entries are never contacted -- the shared inventory
holds five of them, and they have no ``/etc/apk/repositories`` to read. The file is
root-owned and the Alpine image ships no ``sudo``, hence ``doas=True`` (passwordless
``doas -n``, which needs a ``permit nopass`` rule in ``/etc/doas.conf``). The script
is runnable on its own::

    uv run python examples/modules/apk/deprovision_apk.py
"""

import asyncio
import json
import re
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkRepositories,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    StageItem,
    apk,
    fact,
    format_log,
    gather_fact,
    op,
    run_waves,
    validate_inventory,
)

# The CDN's rolling alias, as it appears inside a repository URL.
ALIAS_SEGMENT = "/latest-stable/"

# A versioned line names the release it serves (``/v3.22/main``); an alias or an
# ``edge`` line does not, which is the whole difference between the two.
RELEASE_RE = re.compile(r"/v\d+\.\d+/")

# The last path segment of a repository URL is the repository itself -- the
# ``community`` of ``.../v3.22/community``. Two lines that agree on it and on their
# ``@tag`` configure the same repository, so the alias-only one is the duplicate.
REPOSITORY_NAME_RE = re.compile(r"/([^/]+)/?$")


def _repository_name(url: str) -> str:
    """The repository a URL points at, ignoring the mirror and the release."""
    match = REPOSITORY_NAME_RE.search(url)
    return match.group(1) if match else url


def strip_alias_repositories(host: Host) -> Generator[StageItem, Any]:
    """Drop every alias line a versioned line already covers, then refresh once.

    The fact barrier is the point: which lines may go depends on what the file
    holds, and the answer differs per host. Each surviving alias is reconstructed
    into the ``src`` the operation compares -- ``@tag URL`` when the entry is tagged,
    the bare URL otherwise -- because ``apk.repository`` decides presence on the
    whole ``url``/``tag`` entry. Both requests are ``doas=True`` and gated by this
    loop rather than by a ``when`` predicate, so a clean host sends nothing at all.
    """
    repositories = yield fact(ApkRepositories)
    versioned = {
        (entry["tag"], _repository_name(entry["url"]))
        for entry in repositories
        if RELEASE_RE.search(entry["url"])
    }
    stale = [
        entry
        for entry in repositories
        if ALIAS_SEGMENT in entry["url"]
        and (entry["tag"], _repository_name(entry["url"])) in versioned
    ]
    if not stale:
        return
    for entry in stale:
        src = f"@{entry['tag']} {entry['url']}" if entry["tag"] else entry["url"]
        yield op(
            apk.repository,
            name=f"Drop the alias line {src}",
            src=src,
            present=False,
            doas=True,
        )
    yield op(
        apk.update,
        name="Refresh the apk index after the removal",
        doas=True,
    )


async def deprovision_apk(inventory: list[dict[str, Any]]) -> list[str]:
    """Strip the covered alias lines on every Alpine host, then read the file back.

    Returns the names of the hosts that still report an alias line afterwards. That
    is not a failure: an alias with no versioned twin is the host's own configuration
    and this teardown leaves it in place, so the caller says so instead of claiming a
    clean result it did not get.

    Same error contract as the provisioning helpers: ``HostConnectionError`` /
    ``PrivilegeError`` for transport and escalation failures, ``CommandError`` naming
    the host for a failing install or ``apk update``.
    """
    alpine_entries = [
        entry for entry in inventory if entry.get("family") == "Alpine"
    ]
    if not alpine_entries:
        return []

    report, _hosts = await run_waves(alpine_entries, strip_alias_repositories)
    print(format_log(report.merged()))

    hosts = [Host.from_inventory(entry) for entry in alpine_entries]
    try:
        after = await gather_fact(hosts, ApkRepositories)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return sorted(
        name
        for name, repositories in after.items()
        if any(ALIAS_SEGMENT in entry["url"] for entry in repositories)
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    names = [
        entry["host"] for entry in inventory if entry.get("family") == "Alpine"
    ]
    if not names:
        print("\n== No host in the 'Alpine' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning apk on: {', '.join(names)} ==")
    try:
        aliased = await deprovision_apk(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if aliased:
        print(
            "== Alias lines left in place (no versioned twin) on: "
            + ", ".join(aliased)
            + " =="
        )
        return
    print("== apk repositories clean (no redundant alias line remains) ==")


if __name__ == "__main__":
    asyncio.run(main())
