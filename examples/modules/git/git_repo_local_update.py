# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: require an existing git checkout without remote updates.

This script drives reemote's two-phase execution model over a **real SSH
transport** on inventory hosts of all three families:

1. Install ``git`` with each host's own package manager.
2. Bootstrap ``/tmp/reemote-local-update`` from the public
   ``https://github.com/octocat/Hello-World.git`` repository on ``master``.
3. Run a deploy that yields the same ``git.repo`` request twice with
   ``clone=False`` and ``update=False``.

``clone=False`` means the destination must already be a repository: a missing
checkout raises ``OperationError`` during prepare instead of being created.
``update=False`` means an existing checkout is not reconciled with ``src``,
fetched or pulled. Local branch and tag inspection still runs, so an
already-local branch or tag can be checked out without contacting the remote.
An explicitly requested ``update_submodules`` remains independent of both flags.

The bootstrap is a separate run so the guarded deploy always starts from an
existing ``master`` checkout. Its two identical requests therefore plan and
apply as no-ops: neither reclones the repository nor contacts its origin. This
also makes repeated executions safe when the bootstrap checkout already exists.

A demo host may ship without ``git``, so the install deploy uses ``apt`` on
Ubuntu, ``dnf`` on RedHat and ``apk`` with ``doas`` on the sudo-less Alpine host.
No request carries a ``when`` guard; the install deploy selects its package
manager from the host's static inventory ``family``.

The inventory is read from ``inventory.json`` in the current working directory.
Run it with::

    uv run python examples/modules/git/git_repo_local_update.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    apk,
    apt,
    dnf,
    format_log,
    format_plan,
    git,
    op,
    run,
    validate_inventory,
)

SOURCE = "https://github.com/octocat/Hello-World.git"
DEST = "/tmp/reemote-local-update"


def install(host: Host) -> Generator[OperationRequest]:
    """Install ``git`` using the host family's manager and escalator."""
    if host.family == "Alpine":
        yield op(
            apk.packages,
            name="Install git",
            packages=("git",),
            doas=True,
        )
    elif host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Install git",
            packages=("git",),
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Install git",
            packages=("git",),
            sudo=True,
        )


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the checkout that the guarded deploy will require."""
    yield op(
        git.repo,
        name="Bootstrap the local checkout",
        src=SOURCE,
        dest=DEST,
        branch="master",
        pull=False,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Require the checkout and inspect it without any remote update."""
    yield op(
        git.repo,
        name="Require the checkout without updating it",
        src=SOURCE,
        dest=DEST,
        branch="master",
        clone=False,
        update=False,
    )
    yield op(
        git.repo,
        name="Require the checkout without updating it",
        src=SOURCE,
        dest=DEST,
        branch="master",
        clone=False,
        update=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        await run(inventory, install)
        await run(inventory, bootstrap)

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Guarded plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Guarded run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
