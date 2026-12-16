# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: clone, switch, reconcile and update a git repository on real hosts of all three families.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, with no ``when`` guard so every inventory host runs them.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).
4. Remove the temporary repositories in a ``finally`` cleanup deploy, so the
   hosts come back as the sweep found them.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``git.repo`` mirrors the baseline's ``git.repo``: it clones a fresh repository
or reconciles an existing one. This script exercises every reconcile branch
against the public, anonymously cloneable
``https://github.com/octocat/Hello-World.git`` demo repository:

* Clone a full checkout into ``/tmp/reemote-deploy`` on ``master`` with
  ``pull=False``, then repeat the request with the default ``pull=True`` so
  the apply phase compares the local and remote tips and reports an
  up-to-date no-op.
* Switch to the ``test`` branch with ``fetch_tags=True`` and ``force=True``,
  yielding one ``git fetch --tags --force`` and one ``git checkout test
  --force``; its pull comparison also converges as a no-op.
* Re-point ``origin`` to ``https://github.com/octocat/Hello-World`` (without
  ``.git``) and pull with ``depth=1``, ``rebase=True`` and ``force=True`` --
  the changed remote URL yields ``git remote set-url origin <src>`` and
  always pulls (``git pull --depth 1 --rebase --force``) because the cached
  remote tip was gathered against the old origin; repeating the same
  request then converges as a no-op.
* Run submodule updates with ``recursive_submodules=True`` and then with the
  default non-recursive form (``update_submodules=True``, ``pull=False``),
  yielding the stateless ``git submodule update --init [--recursive]``
  commands.
* Clone a second checkout into ``/tmp/reemote-deploy-shallow`` with
  ``depth=1`` and no ``branch`` (the remote default branch), then repeat it
  with default ``pull=True`` to show the shallow clone's skip-pull no-op.

Every command writes under ``dest``, which is often owned by another user;
flag the request ``sudo=True`` when the login user cannot write there -- the
run-as user and its password come from the inventory ``privilege``, never the
operation. The baseline's ``user``/``group`` options, its ``ssh_keyscan``
preflight and its leading ``files.directory`` ensure-directory step are
deliberately dropped: reemote has no ``chown`` primitive or ``ssh``
namespace, so the clone names ``dest`` itself instead of cloning into ``.``
from inside a pre-created directory.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

No request carries a ``when`` guard: the deploy and cleanup run on every host
of the inventory -- Alpine, Ubuntu and RedHat alike.

This example assumes git is already provisioned on every host: run the
standalone ``provision_git.py --inventory inventory.json --present True``
first. This example does not provision git itself; it only imports the
``inventory_parser`` utility from the provisioning helper. The inventory is
read from the file named by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines.

Run it with::

    uv run python examples/modules/git/git_repo.py --inventory inventory.json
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
ALT_SOURCE = "https://github.com/octocat/Hello-World"
DEST = "/tmp/reemote-deploy"
SHALLOW_DEST = "/tmp/reemote-deploy-shallow"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clone, switch, reconcile, pull and sync submodules in a /tmp checkout.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The full clone gives the remote a wildcard fetch refspec so the branch
    switch to ``test`` can fetch it; the shallow clone exercises ``depth``
    with the default branch. The repeated requests converge to no-ops in the
    apply phase against the fresh per-step fact cache.
    """
    yield op(
        git.repo,
        name="Clone the deploy repository",
        src=SOURCE,
        dest=DEST,
        branch="master",
        pull=False,
    )
    yield op(
        git.repo,
        name="Re-run clone (up-to-date no-op)",
        src=SOURCE,
        dest=DEST,
        branch="master",
    )
    yield op(
        git.repo,
        name="Switch to the test branch",
        src=SOURCE,
        dest=DEST,
        branch="test",
        fetch_tags=True,
        force=True,
    )
    yield op(
        git.repo,
        name="Reconcile origin and pull with depth, rebase and force",
        src=ALT_SOURCE,
        dest=DEST,
        branch="test",
        depth=1,
        rebase=True,
        fetch_tags=True,
        force=True,
    )
    yield op(
        git.repo,
        name="Re-run reconciled update (no-op)",
        src=ALT_SOURCE,
        dest=DEST,
        branch="test",
        depth=1,
        rebase=True,
        fetch_tags=True,
        force=True,
    )
    yield op(
        git.repo,
        name="Update submodules recursively",
        src=ALT_SOURCE,
        dest=DEST,
        branch="test",
        update_submodules=True,
        recursive_submodules=True,
        pull=False,
    )
    yield op(
        git.repo,
        name="Update submodules",
        src=ALT_SOURCE,
        dest=DEST,
        branch="test",
        update_submodules=True,
        pull=False,
    )
    yield op(
        git.repo,
        name="Clone a shallow checkout without a branch",
        src=SOURCE,
        dest=SHALLOW_DEST,
        depth=1,
        pull=False,
    )
    yield op(
        git.repo,
        name="Re-run shallow checkout (no-op)",
        src=SOURCE,
        dest=SHALLOW_DEST,
        depth=1,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both temporary checkouts."""
    yield op(
        files.directory,
        name="Remove the deploy repository",
        path=DEST,
        present=False,
    )
    yield op(
        files.directory,
        name="Remove the shallow checkout",
        path=SHALLOW_DEST,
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
            # Remove both temporary checkouts whatever happened above. A
            # cleanup failure must not replace the deploy's own error: print
            # it and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example repositories ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
