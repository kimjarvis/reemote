# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: require an existing git checkout without remote updates.

This script drives reemote's two-phase execution model over a **real SSH
transport** on inventory hosts of all three families:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON, then validate it up front with
   ``validate_inventory`` so a malformed file fails with an
   ``InventoryError`` before any host is materialized or connected.
2. Bootstrap ``/tmp/reemote-local-update`` from the public
   ``https://github.com/octocat/Hello-World.git`` repository on ``master``
   with a full clone and ``pull=False``.
3. Run a guarded deploy that yields ``git.repo`` requests with
   ``clone=False`` and ``update=False``: the same ``master`` request twice
   (no-ops), a switch to the already-fetched local ``test`` branch and its
   repeat, a switch back to ``master``, and a recursive submodule update.
4. Remove the example checkout in a ``finally`` cleanup deploy, so the hosts
   come back as the sweep found them.

``clone=False`` means the destination must already be a repository: a missing
checkout raises ``OperationError`` during prepare instead of being created.
``update=False`` means an existing checkout is not reconciled with ``src``,
fetched or pulled. Local branch and tag inspection still runs, so an
already-local branch or tag can be checked out without contacting the remote.
An explicitly requested ``update_submodules`` remains independent of both flags
and still yields ``git submodule update --init [--recursive]``.

The bootstrap is a separate run so the guarded deploy always starts from an
existing ``master`` checkout with the full clone's remote-tracking refs. Its
guarded requests therefore plan and apply without recloning or contacting the
remote, and repeated executions converge as no-ops.

The ``--check`` switch is read-only: it probes the bootstrap setup with a dry
plan, reports any host where the checkout is not ready and skips the guarded
plan, and never creates or removes the checkout.

A demo host may ship without ``git``. This example assumes git is already
provisioned on every host: run the standalone
``provision_git.py --inventory inventory.json --present True`` first. This
example does not provision git itself; it only imports the
``inventory_parser`` utility from the provisioning helper. No request carries a
``when`` guard: the deploy and cleanup run on every host of the inventory --
Alpine, Ubuntu and RedHat alike.

Run it with::

    uv run python examples/modules/git/git_repo_local_update.py --inventory inventory.json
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
DEST = "/tmp/reemote-local-update"


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the full checkout that the guarded deploy will require."""
    yield op(
        git.repo,
        name="Bootstrap the local checkout",
        src=SOURCE,
        dest=DEST,
        branch="master",
        pull=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example checkout again."""
    yield op(
        files.directory,
        name="Remove the guarded checkout",
        path=DEST,
        present=False,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Require the checkout and inspect local refs without remote updates."""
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
    yield op(
        git.repo,
        name="Switch to the local test branch without remote updates",
        src=SOURCE,
        dest=DEST,
        branch="test",
        clone=False,
        update=False,
    )
    yield op(
        git.repo,
        name="Re-require the local test branch (no-op)",
        src=SOURCE,
        dest=DEST,
        branch="test",
        clone=False,
        update=False,
    )
    yield op(
        git.repo,
        name="Switch back to the local master branch",
        src=SOURCE,
        dest=DEST,
        branch="master",
        clone=False,
        update=False,
    )
    yield op(
        git.repo,
        name="Update submodules without remote updates",
        src=SOURCE,
        dest=DEST,
        branch="master",
        clone=False,
        update=False,
        update_submodules=True,
        recursive_submodules=True,
        pull=False,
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

        if args.check:
            # Read-only preview: the checkout existence probe gathers facts for
            # real, but no clone, checkout, submodule update or removal command
            # is sent. A guarded plan needs the checkout to exist already, so
            # report any host without it instead of bootstrapping.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample checkout is not present at master on "
                    + ", ".join(missing)
                    + "; skipping the guarded plan (run without --check to create it)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create the checkout before the guarded deploy can require it:
            # ``clone=False`` raises when ``DEST`` is absent during prepare.
            print("\n== Bootstrapping the example checkout ==")
            await run(inventory, bootstrap)

            # --dry: prepare phase only. Facts are gathered over SSH (read-only)
            # so the plan reflects the real pre-deployment state; no command
            # that mutates a host is sent.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Guarded run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the checkout whatever happened above. A cleanup failure
            # must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the guarded checkout ==")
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
