# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: move a remote file to a new name with files.move.

This is a *usage* example, not part of the library. It shows ``files.move``
with the issue #22 rename/metadata parity: ``src`` is a remote path, ``dest``
is either an existing remote *directory* (the moved path becomes
``dest/basename(src)``) or -- as here -- a full file path, so the move
**renames**. ``mode``/``user``/``group`` are applied to the moved path in
the same request. With ``overwrite=True`` an existing target is removed
first (``rm -rf``) before the ``mv``; without it an existing target raises
``ValueError``.

Two properties shape the script:

* ``files.move`` is **stateless** like the baseline: a valid move always yields a
  command, there is no idempotent no-op branch (for an idempotent
  remote-to-remote install use ``files.copy`` with ``overwrite=True``, whose
  overwrite is sha1-gated). Re-running a move whose source is gone fails
  fail-fast (here ``overwrite=True`` keeps the *target* side re-runnable;
  the source is re-staged by run 1 each time).
* An absent source or an absent/non-directory rename parent raises
  ``ValueError`` in **both** phases -- reemote operations are phase-unaware,
  so the baseline's soft plan-time logging of those cases is deliberately dropped.
  A "create the file then move it" flow therefore cannot share one deploy:
  the prepare phase would raise on the not-yet-created source. That is why
  this script spans two complete runs, the sanctioned split also shown in
  ``examples/demonstrations/composition/two_deploy_split.py``.

Run 1 stages the payload with ``files.put`` (an unprivileged scp transfer of
a module-level stream -- one stable identity across both phases) into
``/tmp``. Run 2 moves it to a *renamed* file under ``/var/tmp`` with mode
``0644``. A cleanup pass then removes any remaining staging file and the moved
target so the host is left as found. Both directories exist on every host and
are writable by any login user, so the example depends on no account's home
directory existing and nothing here is elevated; for a root-owned destination
such as ``/etc`` the move request would carry ``sudo=True`` (and
``user``/``group`` would name the owning account); for whole-content root-owned
writes ``files.install`` covers the same ground in one deploy (see
``files_install.py``).

No ``when`` guard is carried here: the deploy needs no OS-family eligibility
check, because every step is family-neutral -- an unprivileged scp staging
transfer plus ``mv``/``chmod``/``stat`` text over the world-writable ``/tmp``
and ``/var/tmp``. The same deploy therefore runs on hosts in every family in
the inventory (``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"``), and plan and log
show a real command (or "no change") in each host's lockstep slot instead of a
``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.put``, ``files.move`` and ``files.file`` and does
not provision anything itself. The inventory path is given by ``--inventory``
(e.g. ``inventory.json``); edit that file to target your machines. ``--check``
stops after the first dry plan; a real run applies both runs and then removes
the staged and moved files in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_move.py --inventory inventory.json
"""

import asyncio
import io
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
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The payload, created once on the control machine: a stream, never a local
# path. The same object is passed to put in every phase, so the prepare and
# apply request sequences compare equal.
PAYLOAD = io.StringIO("staged by the reemote files.move example\n")

# Staging source under /tmp and a full file path under /var/tmp: the dest
# is not an existing directory, so the move renames the payload to
# /var/tmp/reemote-move-renamed.txt. Two distinct world-writable directories
# that exist on every host, so the move has a real destination other than
# its source and no home directory is assumed.
STAGED = "/tmp/reemote-move.txt"
DEST = "/var/tmp/reemote-move-renamed.txt"

def stage(host: Host) -> Generator[OperationRequest]:
    """Run 1: stage the payload into /tmp, unprivileged, branch-free."""
    yield op(files.put, name="Stage payload", src=PAYLOAD, dest=STAGED)


def install(host: Host) -> Generator[OperationRequest]:
    """Run 2: move the staged file to its renamed target with mode 0644.

    ``overwrite=True`` removes a target left by a previous script run before
    the mv, and the requested ``chmod`` rides the same request; the move
    itself is stateless and always plans a command.
    """
    yield op(
        files.move,
        name="Move payload to renamed dest",
        src=STAGED,
        dest=DEST,
        mode="0644",
        overwrite=True,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove any remaining staging file and the moved target."""
    yield op(
        files.file,
        name="Remove staged payload (cleanup)",
        path=STAGED,
        present=False,
    )
    yield op(
        files.file,
        name="Remove moved target (cleanup)",
        path=DEST,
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

        # Run 1: --dry plan, then the real staging transfer.
        plans, _, _hosts = await run(inventory, stage, dry=True)
        print("== Run 1 plan: stage payload (--dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            plans, report, _hosts = await run(inventory, stage)
            print("\n== Run 1 log: stage payload ==")
            assert report is not None
            print(format_log(report))

            # Run 2: the source now really exists, so the move's validation
            # passes in the prepare phase too. --dry first, then the real move.
            plans, _, _hosts = await run(inventory, install, dry=True)
            print("\n== Run 2 plan: move payload (--dry) ==")
            print(format_plan(plans))

            plans, report, _hosts = await run(inventory, install)
            print("\n== Run 2 log: move payload ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the example files ==")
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