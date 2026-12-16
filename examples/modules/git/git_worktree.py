# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure linked git worktrees on real hosts of all three families.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON, then validate it up front with
   ``validate_inventory`` so a malformed file fails with an
   ``InventoryError`` naming the offending entry, *before* any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, with no ``when`` guard so every inventory host runs them.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).
4. Remove the linked worktrees and the temporary repository in a ``finally``
   cleanup deploy, so the hosts come back as the sweep found them.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``git.worktree`` mirrors the baseline's ``git.worktree``: it manages a linked
working tree -- creating it from a main repository, pulling it, or removing it
(``present=False``). This script exercises every branch against the public
``https://github.com/octocat/Hello-World.git`` demo repository:

* Clone the main repository into ``/tmp/reemote-app`` on ``master`` with
  ``pull=False``.
* Add the ``hotfix`` worktree at ``/tmp/reemote-app-hotfix`` on a new
  ``hotfix`` branch with ``pull=False``; repeat the same request so the apply
  phase sees the first add and reports ``pull is disabled`` as a no-op.
* Leave the existing ``hotfix`` worktree wanted with the default ``pull=True``:
  it has no tracking branch, so the request reports that it is not linked to
  one and is a no-op.
* Pull the worktree from an explicit ``("origin", "test")`` remote branch with
  ``rebase=True`` -- the local branch still sits at ``master``, so the first
  apply fast-forwards it with ``git pull --rebase origin test``, and the repeat
  converges as an up-to-date no-op.
* Add a detached worktree at ``/tmp/reemote-app-detached`` pinned to
  ``master`` with ``detached=True``, ``force=True`` and ``pull=False``; repeat
  it as a guaranteed no-op. ``assume_repo_exists=True`` skips the
  ``repo/.git`` validity probe (the clone opens the same deploy, so the
  repository is known to be created before the tree is added).

The cleanup deploy removes both worktrees with ``present=False, force=True``
and then deletes ``/tmp/reemote-app`` with ``files.directory(present=False)``.
Every path is under ``/tmp``, writable by whatever account the inventory logs
in as.

Creating or removing a worktree writes metadata under the repository's
``.git/worktrees``; when the login user cannot write there, flag the request
``sudo=True`` so the driver elevates the command -- the run-as user and its
password come from the inventory ``privilege``, never the operation. The
baseline's ``user``/``group`` options and the ``chown`` commands they emit are
deliberately dropped for the same reason.

``run`` is a coroutine (both phases are async), so ``main`` is async and driven
by ``asyncio.run``.

No request carries a ``when`` guard: the deploy and cleanup run on every host
of the inventory -- Alpine, Ubuntu and RedHat alike.

This example assumes git is already provisioned on every host: run the
standalone ``provision_git.py --inventory inventory.json --present True``
first. This example does not provision git itself; it only imports the
``inventory_parser`` utility from the provisioning helper. The inventory is
read from the file named by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines.

Run it with::

    uv run python examples/modules/git/git_worktree.py --inventory inventory.json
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
    files,
    format_log,
    format_plan,
    git,
    op,
    run,
    validate_inventory,
)

# The git provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_git`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_git import inventory_parser

SOURCE = "https://github.com/octocat/Hello-World.git"
REPO = "/tmp/reemote-app"
HOTFIX = "/tmp/reemote-app-hotfix"
DETACHED = "/tmp/reemote-app-detached"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clone the main repository, then add, pull and detach worktrees.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    Every worktree request passes ``assume_repo_exists=True`` because the
    clone opens the same deploy: during prepare the repository does not exist
    yet, while apply lands the clone before the worktree commands run.
    """
    yield op(
        git.repo,
        name="Clone the main app repository",
        src=SOURCE,
        dest=REPO,
        branch="master",
        pull=False,
    )
    yield op(
        git.worktree,
        name="Add the hotfix worktree",
        worktree=HOTFIX,
        repo=REPO,
        new_branch="hotfix",
        assume_repo_exists=True,
        pull=False,
    )
    yield op(
        git.worktree,
        name="Re-add the hotfix worktree (no-op)",
        worktree=HOTFIX,
        repo=REPO,
        new_branch="hotfix",
        assume_repo_exists=True,
        pull=False,
    )
    yield op(
        git.worktree,
        name="Require the hotfix worktree with default pull",
        worktree=HOTFIX,
        repo=REPO,
        assume_repo_exists=True,
    )
    yield op(
        git.worktree,
        name="Pull the hotfix worktree from origin test with rebase",
        worktree=HOTFIX,
        repo=REPO,
        from_remote_branch=("origin", "test"),
        rebase=True,
        assume_repo_exists=True,
    )
    yield op(
        git.worktree,
        name="Re-pull the hotfix worktree (up-to-date no-op)",
        worktree=HOTFIX,
        repo=REPO,
        from_remote_branch=("origin", "test"),
        rebase=True,
        assume_repo_exists=True,
    )
    yield op(
        git.worktree,
        name="Add the detached worktree at master",
        worktree=DETACHED,
        repo=REPO,
        detached=True,
        commitish="master",
        force=True,
        assume_repo_exists=True,
        pull=False,
    )
    yield op(
        git.worktree,
        name="Re-add the detached worktree (no-op)",
        worktree=DETACHED,
        repo=REPO,
        detached=True,
        commitish="master",
        force=True,
        assume_repo_exists=True,
        pull=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both worktrees and the temporary main repository."""
    yield op(
        git.worktree,
        name="Remove the hotfix worktree",
        worktree=HOTFIX,
        present=False,
        force=True,
    )
    yield op(
        git.worktree,
        name="Remove the detached worktree",
        worktree=DETACHED,
        present=False,
        force=True,
    )
    yield op(
        files.directory,
        name="Remove the main app repository",
        path=REPO,
        present=False,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove both worktrees and the repository whatever happened above.
            # A cleanup failure must not replace the deploy's own error: print
            # it and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example worktrees and repository ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
