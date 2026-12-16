# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage a repository-local git config item on real hosts of all three families.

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
4. Remove the example repository again in a ``finally`` cleanup deploy, so the
   hosts come back as the sweep found them.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``git.config`` mirrors the baseline's ``git.config``: it ensures a configuration
item at the repository, user or system level. This script clones the public
``https://github.com/octocat/Hello-World.git`` demo repository into
``/tmp/reemote-git-config-repo`` with ``pull=False``, then works on that
checkout's ``--local`` scope: it sets ``user.name`` to ``Kim Jarvis`` twice (the
second is an apply-phase no-op), rewrites it to ``Reemote Example`` (exercising
the differing-value branch), and adds the checkout path to ``safe.directory``
with ``multi_value=True`` twice (the second is a no-op because the value is
already present). The global (default) and ``system=True`` scopes are documented
options; the read-only ``git_git_config.py`` example gathers all three scopes,
while this mutating example stays inside its own temporary repository so it can
undo every change by deleting that directory.

The repo-scoped config writes are unprivileged because the clone lives under
the login user's own ``/tmp``; a ``repo``-scoped write into a root-owned
checkout, or a ``system=True`` write into the machine-wide config, would
instead be flagged ``sudo=True`` so the driver elevates the command.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

No request carries a ``when`` guard: the deploy and its cleanup run on every
host of the inventory -- Alpine, Ubuntu and RedHat alike.

This example assumes git is already provisioned on every host: run the
standalone ``provision_git.py --inventory inventory.json --present True``
first. This example does not provision git itself; it only imports the
``inventory_parser`` utility from the provisioning helper. The inventory is
read from the file named by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines.

Run it with::

    uv run python examples/modules/git/git_config.py --inventory inventory.json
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
REPO = "/tmp/reemote-git-config-repo"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clone the temporary repository and manage its local config items.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The clone request opens the repository; the following config requests
    set a single-valued key twice (second no-op), rewrite it to a differing
    value, and add a multi-valued key twice (second no-op), exercising the
    single-value, differing-value and multi-value branches of ``git.config``.
    """
    yield op(
        git.repo,
        name="Clone the temporary config repository",
        src=SOURCE,
        dest=REPO,
        branch="master",
        pull=False,
    )
    yield op(
        git.config,
        name="Set the local user name",
        key="user.name",
        value="Kim Jarvis",
        repo=REPO,
    )
    yield op(
        git.config,
        name="Set the local user name (no-op)",
        key="user.name",
        value="Kim Jarvis",
        repo=REPO,
    )
    yield op(
        git.config,
        name="Update the local user name",
        key="user.name",
        value="Reemote Example",
        repo=REPO,
    )
    yield op(
        git.config,
        name="Add the repository to safe.directory",
        key="safe.directory",
        value=REPO,
        multi_value=True,
        repo=REPO,
    )
    yield op(
        git.config,
        name="Add the repository to safe.directory (no-op)",
        key="safe.directory",
        value=REPO,
        multi_value=True,
        repo=REPO,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the temporary repository, and with it its local config."""
    yield op(
        files.directory,
        name="Remove the example repository",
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
            # Remove the temporary repository whatever happened above. A
            # cleanup failure must not replace the deploy's own error: print
            # it and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example repository ==")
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
