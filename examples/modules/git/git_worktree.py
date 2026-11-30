# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a linked git worktree on real hosts of all three families.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, with no ``when`` guard so every inventory host runs them.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``git.worktree`` mirrors the baseline's ``git.worktree``: it manages a linked
working tree -- creating it from a main repository, pulling it, or removing it
(``present=False``). This script ensures a ``hotfix`` worktree checked out on
a new ``hotfix`` branch from the ``/tmp/reemote-app`` repository
into ``/tmp/reemote-app-hotfix`` -- /tmp paths, writable by whatever
account the inventory logs in as. A demo host may ship neither ``git`` nor
that repository, so ``main`` first drives a tiny *install deploy*
(idempotent, and each host's own package manager: ``apt.packages`` on
Ubuntu, ``dnf.packages`` on RedHat, ``apk.packages`` on the sudo-less Alpine
host through ``doas``), and the deploy itself
opens with a ``git.repo`` request cloning the public
``https://github.com/octocat/Hello-World.git`` demo repository into
``/tmp/reemote-app`` -- the worktree's main repository. The operation
branches on the tree's existence, read through the git-local
``_DirectoryExists`` fact, so an absent tree yields one
``cd <repo> && git worktree add -b hotfix <worktree>`` command
while an already-present tree does nothing. ``assume_repo_exists=True`` skips
the ``repo/.git`` validity probe (the repository is known to be there);
``new_branch`` creates the branch alongside the tree.

The deploy yields the *same* request twice, with ``pull=False``. In the prepare
phase (where nothing is sent) both plan as the add, while in the apply phase
the first add is visible to the second through the fresh per-step fact cache:
the tree now exists, and with pulling disabled the second reports ``pull is
disabled`` -- a guaranteed no-op. This is the idempotence the existence
comparison provides. (Left at the default ``pull=True``, the second request
would instead try to update the tree from its tracking branch, short-circuiting
only when the local commit already equals the remote tip.)

Creating a worktree writes metadata under the repository's ``.git/worktrees``;
when the login user cannot write there, flag the request ``sudo=True`` so the
driver elevates the command -- the run-as user and its password come from the
inventory ``privilege``, never the operation. The baseline's ``user``/``group``
options and the ``chown`` commands they emit are deliberately dropped for the
same reason.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

No request carries a ``when`` guard: both deploys run on every host of the
inventory -- Alpine, Ubuntu and RedHat alike. The one family-dependent choice
is the install deploy's package manager, read from the host's static
``family`` (set by the ``"family"`` key of the inventory entry) in the deploy
body; it is never a mutable fact, so the prepare and apply phases reach the
same decision and the determinism guard holds. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target
your machines.

Run it with::

    uv run python examples/modules/git/git_worktree.py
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


def install(host: Host) -> Generator[OperationRequest]:
    """Install the ``git`` binary the worktree deploy needs.

    The package name is ``git`` on all three families; only the manager and
    the escalator differ, read from the host's static ``family``: ``apt`` and
    ``dnf`` elevate through ``sudo``, while the Alpine demo host ships no
    ``sudo`` binary at all, so its ``apk`` request elevates through the
    driver's passwordless ``doas -n``. Branch-free over facts and
    idempotent: an already-installed package plans and applies as no change.
    """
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clone the main repository, then ensure the ``hotfix`` worktree.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The worktree request is yielded twice: the apply phase's fresh per-step
    fact cache sees the first add, so with ``pull=False`` the second
    converges to a no-op.
    """
    yield op(
        git.repo,
        name="Clone the main app repository",
        src="https://github.com/octocat/Hello-World.git",
        dest="/tmp/reemote-app",
        branch="master",
        pull=False,
    )
    yield op(
        git.worktree,
        name="Add the hotfix worktree",
        worktree="/tmp/reemote-app-hotfix",
        repo="/tmp/reemote-app",
        new_branch="hotfix",
        assume_repo_exists=True,
        pull=False,
    )
    yield op(
        git.worktree,
        name="Add the hotfix worktree",
        worktree="/tmp/reemote-app-hotfix",
        repo="/tmp/reemote-app",
        new_branch="hotfix",
        assume_repo_exists=True,
        pull=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prerequisite run: put git on every host before the worktree deploy
        # clones the main repository or shells out to the binary.
        await run(inventory, install)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
