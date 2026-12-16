# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage the login user's cron entries with ``crontab.crontab``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   materialized or connected.
2. Build the deploy script as a sync, branch-free generator yielding
   ``OperationRequest`` objects via ``op``.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``), opening real asyncssh
connections that ``run`` closes when it finishes.

``crontab.crontab`` migrates pyinfra's ``crontab.crontab``: it adds, updates
or removes a single scheduled entry, keyed either by its command or by a
``cron_name`` marker comment (``# reemote-name=<name>``) so two identical
commands can coexist and later changes to ``command`` overwrite the same entry.
The five schedule fields (``minute``/``hour``/``day_of_month``/``month``/
``day_of_week``) default to ``*``, a tuple or list is comma-joined, and
``special_time`` (``@reboot``, ``@daily``, ...) replaces them with a cron
nickname. ``present=False`` removes the entry and its marker comment.

Unlike pyinfra, which dumps the table to a temp file and edits it in place with
``sed``, reemote follows the ``sysctl`` spool-and-install model: the operation
reads the whole table through the ``Crontab`` fact (``crontab -l``), applies a
pure, control-side keyed edit that preserves every unrelated line, then -- only
on a difference -- spools the new text with an **unprivileged** scp into a
deterministic ``/tmp`` directory and reinstalls it with an elevated
``crontab``. The idempotence gate is the whole table, so a repeat that is
already in the desired state yields nothing.

The crontab writes the invoking user's *own* table, so ``sudo`` is not needed
to manage the login user's schedule; flag it only to manage another user's
crontab through the inventory ``privilege`` (which table to edit follows the
request's privilege, never an operation parameter -- pyinfra's ``user`` option
is deliberately dropped, as is ``interpolate_variables``, since the table is
computed in Python rather than rendered into a shell). Every request in this
script is therefore unprivileged and runs on every inventory host.

The deploy exercises every operation branch in one branch-free sequence:
it adds a named weekly backup entry with explicit schedule fields and yields
the same request again to show convergence; adds a second named entry with
``special_time="@daily"`` and then updates that same marker-named entry to a
new command and normal schedule; adds an unnamed entry whose five schedule
fields are all tuples (comma-joined) and updates it by its command; adds a
temporary unnamed entry, removes it, and repeats the removal as a no-op; and
finally removes the daily report entry by its ``cron_name`` marker while
passing the older command, showing that a marker names the entry regardless of
the stored command. Prepare plans each request against the pre-deployment
table; apply re-reads the fresh table per step, so the first install lands and
the repeat reports ``[no change]`` against the fresh cache.

**Host prerequisite.** This example assumes cron is already provisioned on
every host: run the standalone ``provision_crontab.py --inventory
inventory.json --present True`` first. The helper installs the family's cron
package and starts the daemon (``cron`` on Ubuntu, ``cronie``/``crond`` on
RedHat, ``busybox-suid`` plus OpenRC ``crond`` on Alpine); this example does
not provision it. It is self-restoring: a ``cleanup`` deploy in ``finally``
removes every entry the example can have created -- the backup and report by
``cron_name`` and the sync and temporary entries by command -- even after a
failed apply, and repeats of the removals are no-ops. Removing the last entry
installs an empty table rather than deleting the table's spool file, so a host
that started with no crontab ends with an empty one instead of its original
no-table state; nothing unrelated is touched. ``--check`` returns after the dry
plan and never runs the cleanup.

Run it with::

    uv run python examples/modules/crontab/crontab_crontab.py --inventory inventory.json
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
    crontab,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The crontab provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crontab`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_crontab import inventory_parser

# Unique example commands and names so a shared host's unrelated entries are
# never matched. Every schedule tuple is a module-level tuple so the request
# arguments stay hashable and identical across the prepare and apply phases.
BACKUP_COMMAND = "/usr/local/bin/reemote-example-backup.sh"
BACKUP_NAME = "reemote-example-backup"
REPORT_COMMAND = "/usr/local/bin/reemote-example-report.sh"
REPORT_V2_COMMAND = "/usr/local/bin/reemote-example-report-v2.sh"
REPORT_NAME = "reemote-example-daily"
SYNC_COMMAND = "/usr/local/bin/reemote-example-sync.sh"
SYNC_MINUTES = (0, 30)
SYNC_HOURS = (1, 13)
SYNC_DAYS = (1, 15)
SYNC_MONTHS = (1, 6)
SYNC_WEEKDAYS = (1, 2, 3, 4, 5)
TEMP_COMMAND = "/usr/local/bin/reemote-example-temp.sh"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise add, no-op, update, comma-joined and remove branches.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the operation's own whole-table comparison decides what changes.
    """
    yield op(
        crontab.crontab,
        name="Add weekly backup entry",
        command=BACKUP_COMMAND,
        cron_name=BACKUP_NAME,
        minute=0,
        hour=1,
        day_of_week=0,
    )
    yield op(
        crontab.crontab,
        name="Re-add weekly backup (no-op)",
        command=BACKUP_COMMAND,
        cron_name=BACKUP_NAME,
        minute=0,
        hour=1,
        day_of_week=0,
    )
    yield op(
        crontab.crontab,
        name="Add daily report entry with special_time",
        command=REPORT_COMMAND,
        cron_name=REPORT_NAME,
        special_time="@daily",
    )
    yield op(
        crontab.crontab,
        name="Update the marker-named report entry",
        command=REPORT_V2_COMMAND,
        cron_name=REPORT_NAME,
        minute=15,
        hour=4,
        day_of_week=1,
    )
    yield op(
        crontab.crontab,
        name="Add entry with comma-joined schedule fields",
        command=SYNC_COMMAND,
        minute=SYNC_MINUTES,
        hour=SYNC_HOURS,
        day_of_month=SYNC_DAYS,
        month=SYNC_MONTHS,
        day_of_week=SYNC_WEEKDAYS,
    )
    yield op(
        crontab.crontab,
        name="Update the command-identified entry",
        command=SYNC_COMMAND,
        minute=45,
        hour=23,
    )
    yield op(
        crontab.crontab,
        name="Add temporary entry",
        command=TEMP_COMMAND,
        minute=5,
        hour=6,
    )
    yield op(
        crontab.crontab,
        name="Remove temporary entry",
        command=TEMP_COMMAND,
        present=False,
    )
    yield op(
        crontab.crontab,
        name="Re-remove temporary entry (no-op)",
        command=TEMP_COMMAND,
        present=False,
    )
    yield op(
        crontab.crontab,
        name="Remove report entry by marker with its old command",
        command=REPORT_COMMAND,
        cron_name=REPORT_NAME,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove every entry the deploy can have created.

    The named entries are removed by their ``cron_name`` marker and the unnamed
    ones by their command; each removal is fact-gated on the whole table, so a
    missing entry or a repeated cleanup is a no-op. Removing the final entry
    installs an empty table (the operation's deterministic ``""`` result)
    rather than restoring a prior no-crontab state.
    """
    yield op(
        crontab.crontab,
        name="Remove the weekly backup entry",
        command=BACKUP_COMMAND,
        cron_name=BACKUP_NAME,
        present=False,
    )
    yield op(
        crontab.crontab,
        name="Remove the daily report entry",
        command=REPORT_COMMAND,
        cron_name=REPORT_NAME,
        present=False,
    )
    yield op(
        crontab.crontab,
        name="Remove the sync entry",
        command=SYNC_COMMAND,
        present=False,
    )
    yield op(
        crontab.crontab,
        name="Remove the temporary entry",
        command=TEMP_COMMAND,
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

        # --dry: prepare phase only. The crontab is read over SSH (read-only)
        # so the plan reflects each host's real state; no install is sent.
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
            # Remove the example entries whatever happened above -- the shared
            # hosts must come back free of them. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Cleaning up crontab example entries ==")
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
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
