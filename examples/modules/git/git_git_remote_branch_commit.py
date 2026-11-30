# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``git.GitRemoteBranchCommit`` fact on real hosts of all three families.

This is a *usage* example, not part of the library. Like
``examples/modules/hardware/hardware_block_devices.py``, it reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather ``GitRemoteBranchCommit`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather``, forwarding the repository
   path, remote name and branch arguments verbatim, and returns a
   host-name-keyed mapping -- then print each host's tip SHA.

``GitRemoteBranchCommit`` mirrors the baseline's ``git.GitRemoteBranchCommit``:
it runs ``! test -d <repo> || (cd <repo> && git ls-remote <remote>
<branch> 2>/dev/null | head -n1)`` and keeps the first row's first
tab-separated column under the full-SHA gate. A missing repository, an
unreachable remote or an unknown branch reads as ``None``, so the read
never fails. Comparing this remote tip against the ``GitLocalCommit``
sibling's local SHA is the classic "is this checkout up to date?" check.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/git/git_git_remote_branch_commit.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GitRemoteBranchCommit,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The repository, remote and branch to inspect on each host: the command
# guards on the directory and swallows ls-remote failures, so a host
# without the repo or the remote answers None rather than raising.
REPO = "/tmp/reemote-app"
REMOTE = "origin"
BRANCH = "main"

async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: no ``when`` guard
        # filters the host list, so every host of the inventory -- Alpine,
        # Ubuntu and RedHat alike -- has its fact gathered.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across all inventory hosts concurrently:
        # gather_fact fans GitRemoteBranchCommit.process out with
        # asyncio.gather -- forwarding REPO, REMOTE and BRANCH to every
        # host -- and returns a host-name-keyed mapping, so both SSH
        # round-trips overlap instead of running one host at a time.
        commits = await gather_fact(
            hosts, GitRemoteBranchCommit, REPO, REMOTE, BRANCH
        )
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command
        # as a typed error whose message already names the host. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: git.GitRemoteBranchCommit({REPO}) ==")
        print(json.dumps(commits[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
