# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage system-cron entries with ``crontab.cron_file``.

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

``crontab.cron_file`` manages one entry in a system cron file such as those
under ``/etc/cron.d``. A relative ``path`` is resolved under ``/etc/cron.d``
and an absolute path may name any system cron file. Unlike a per-user crontab,
every schedule line requires a ``user`` column between the schedule and the
command; that user together with the command is the entry's identity unless a
``cron_name`` marker comment (``# reemote-name=<name>``) names it. The five
schedule fields default to ``*``, a tuple or list is comma-joined, and
``special_time`` (``@reboot``, ``@daily``, ...) replaces them with a nickname.

Writes use the same spool-and-install model as ``crontab.crontab``: the
operation reads the complete file through the ``CronFile`` fact, edits it in
Python preserving unrelated entries, comments, and environment lines, then --
only on a difference -- stages the new file in a deterministic ``/tmp``
directory over an **unprivileged** scp and installs it elevated with mode
``0644`` owned by ``root:root``. Removing the final active line removes the
file rather than leaving an empty one.

Elevation is family-aware: Ubuntu and RedHat escalate with ``sudo`` while a
stock Alpine image ships no ``sudo``, only passwordless ``doas``. Every request
in this script spreads ``privilege_kwargs(host.family)`` from the provisioning
helper, and the fact reads and the install inside the operation ride that
request's own escalation.

The deploy exercises every operation branch in one branch-free sequence: it
adds a root backup entry with explicit schedule fields and yields the same
request again to show convergence; adds the same command for the ``nobody``
user in the same file, showing the ``(user, command)`` identity and the blank
separator between entries; adds a marker-named ``@weekly`` maintenance entry
and then updates that marker-named entry to a new command, a different user
and a normal schedule; adds an entry under an absolute ``/etc/cron.d`` path
whose five schedule fields are all tuples (comma-joined) and updates its
schedule; removes the marker-named maintenance entry by its ``cron_name``
while passing the older command and user, showing that the marker identifies
the entry regardless of its stored fields; adds a temporary entry in its own
file, removes it so the file's last active line disappears and the operation
emits its file-removal command, and repeats the removal as a no-op. Prepare
plans each request against the pre-deployment state; apply re-reads the fresh
file per step, so earlier changes accumulate and the repeat reports
``[no change]`` against the fresh cache.

**Host prerequisite.** This example assumes cron is already provisioned on
every host: run the standalone ``provision_crontab.py --inventory
inventory.json --present True`` first. The helper installs the family's cron
package and starts the daemon (``cron`` on Ubuntu, ``cronie``/``crond`` on
RedHat, ``busybox-suid`` plus OpenRC ``crond`` on Alpine); this example does
not provision it.

Before deploying, a read-only ``Directory`` fact probe records which hosts had
no ``/etc/cron.d`` directory at all. The script is self-restoring: a
``cleanup`` deploy in ``finally`` removes every entry the example can have
created -- the backup entries by user and command, the maintenance entry by
its ``cron_name`` marker, and the sync and temporary entries by user and
command -- along with any file that becomes empty, even after a failed apply;
repeats of the removals are no-ops.
Only on hosts that started without ``/etc/cron.d`` (stock Alpine), where the
example's elevated install created the directory, does cleanup consider
removing the directory itself with ``files.directory``. After the entries and
files are gone, a fresh elevated ``CronFiles`` read must confirm no non-hidden
regular cron files remain; only then does a second cleanup deploy invoke
``files.directory``. That operation removes recursively (``rm -rf``), so hidden
entries, subdirectories, or files created between the re-check and removal are
not protected by it. On hosts that already shipped ``/etc/cron.d`` (Ubuntu and
RedHat) the directory is never targeted, and unrelated contents are left
untouched. ``--check`` returns after the dry plan and never runs the cleanup.

Run it with::

    uv run python examples/modules/crontab/crontab_cron_file.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    CronFiles,
    Directory,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    crontab,
    files,
    format_log,
    format_plan,
    gather_fact,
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
from provision_crontab import inventory_parser, privilege_kwargs

# Unique example paths, commands and names so a shared host's unrelated cron
# files and entries are never matched. Every schedule tuple is a module-level
# tuple so the request arguments stay hashable and identical across the prepare
# and apply phases.
CRON_D_DIR = "/etc/cron.d"
BACKUP_PATH = "reemote-example-backup"
BACKUP_COMMAND = "/usr/local/bin/reemote-example-backup.sh"
BACKUP_USER = "root"
ALT_USER = "nobody"
MAINTENANCE_COMMAND = "/usr/local/bin/reemote-example-maintenance.sh"
MAINTENANCE_V2_COMMAND = "/usr/local/bin/reemote-example-maintenance-v2.sh"
MAINTENANCE_NAME = "reemote-example-maintenance"
SYNC_PATH = "/etc/cron.d/reemote-example-absolute"
SYNC_COMMAND = "/usr/local/bin/reemote-example-sync.sh"
SYNC_MINUTES = (0, 30)
SYNC_HOURS = (1, 13)
SYNC_DAYS = (1, 15)
SYNC_MONTHS = (1, 6)
SYNC_WEEKDAYS = (1, 2, 3, 4, 5)
TEMP_PATH = "reemote-example-remove"
TEMP_COMMAND = "/usr/local/bin/reemote-example-temp.sh"

# Hosts whose ``/etc/cron.d`` directory was absent before the example ran, read
# once from the read-only ``Directory`` fact in ``main``. Only these hosts are
# eligible for directory removal during cleanup; the empty default keeps the
# module importable without a real host.
CRON_D_ABSENT: frozenset[str] = frozenset()

# Hosts whose example-created ``/etc/cron.d`` directory was verified to hold no
# non-hidden regular cron files after the entry cleanup deploy, filled in
# ``main`` from a fresh ``CronFiles`` read. Only these hosts run the
# directory-removal deploy; the empty default keeps the module importable
# without a real host.
CRON_D_TO_REMOVE: frozenset[str] = frozenset()


async def _snapshot_cron_d_absent(
    inventory: list[dict[str, Any]],
) -> frozenset[str]:
    """Return the hosts whose ``/etc/cron.d`` directory is absent.

    A read-only probe taken before any mutation: Ubuntu and RedHat ship
    ``/etc/cron.d``, while stock Alpine does not, so only the hosts that
    started without the directory have it removed during cleanup. The
    ``Directory`` fact reads unprivileged and re-probes elevated itself when a
    parent directory hides the path. Every opened connection is closed.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        facts = await gather_fact(hosts, Directory, CRON_D_DIR)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return frozenset(host.name for host in hosts if facts.get(host.name) is None)


async def _snapshot_empty_cron_d(
    inventory: list[dict[str, Any]], absent: frozenset[str]
) -> frozenset[str]:
    """Return hosts whose example-created ``/etc/cron.d`` has no visible cron files.

    Runs after the entry-removal cleanup deploy has finished. Only hosts that
    started without the directory are considered, and a fresh elevated
    ``CronFiles`` read must answer with an empty mapping before the directory is
    considered for removal. ``CronFiles`` reports only non-hidden regular files
    directly under ``/etc/cron.d``, so a host with any such file left keeps its
    directory; hidden entries and subdirectories are not covered by this check.
    The read is grouped by family because Alpine escalates with ``doas`` while
    Ubuntu and RedHat use ``sudo``. Every opened connection is closed.
    """
    entries = [entry for entry in inventory if entry["host"] in absent]
    if not entries:
        return frozenset()
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        by_family: dict[str, list[Host]] = {}
        for host in hosts:
            by_family.setdefault(host.family, []).append(host)
        files_by_host: dict[str, object] = {}
        for family, group in by_family.items():
            files_by_host.update(
                await gather_fact(group, CronFiles, **privilege_kwargs(family))
            )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return frozenset(
        host.name for host in hosts if files_by_host.get(host.name) == {}
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise add, no-op, user-keyed, marker, update and remove branches.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the operation's own file comparison decides what changes. Every
    request escalates with the family's tool.
    """
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Add root nightly backup entry",
        path=BACKUP_PATH,
        command=BACKUP_COMMAND,
        user=BACKUP_USER,
        minute=0,
        hour=2,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Re-add root nightly backup entry (no-op)",
        path=BACKUP_PATH,
        command=BACKUP_COMMAND,
        user=BACKUP_USER,
        minute=0,
        hour=2,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Add the same command for another user",
        path=BACKUP_PATH,
        command=BACKUP_COMMAND,
        user=ALT_USER,
        minute=0,
        hour=2,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Add marker-named maintenance entry with special_time",
        path=BACKUP_PATH,
        command=MAINTENANCE_COMMAND,
        user=BACKUP_USER,
        cron_name=MAINTENANCE_NAME,
        special_time="@weekly",
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Update marker-named maintenance entry",
        path=BACKUP_PATH,
        command=MAINTENANCE_V2_COMMAND,
        user=ALT_USER,
        cron_name=MAINTENANCE_NAME,
        minute=15,
        hour=4,
        day_of_week=1,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Add entry under an absolute path with comma-joined fields",
        path=SYNC_PATH,
        command=SYNC_COMMAND,
        user=BACKUP_USER,
        minute=SYNC_MINUTES,
        hour=SYNC_HOURS,
        day_of_month=SYNC_DAYS,
        month=SYNC_MONTHS,
        day_of_week=SYNC_WEEKDAYS,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Update the absolute-path entry schedule",
        path=SYNC_PATH,
        command=SYNC_COMMAND,
        user=BACKUP_USER,
        minute=45,
        hour=23,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove marker-named maintenance entry with its old command",
        path=BACKUP_PATH,
        command=MAINTENANCE_COMMAND,
        user=BACKUP_USER,
        cron_name=MAINTENANCE_NAME,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Add temporary entry in its own file",
        path=TEMP_PATH,
        command=TEMP_COMMAND,
        user=BACKUP_USER,
        minute=5,
        hour=6,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove temporary entry and its now-empty file",
        path=TEMP_PATH,
        command=TEMP_COMMAND,
        user=BACKUP_USER,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Re-remove temporary entry (no-op)",
        path=TEMP_PATH,
        command=TEMP_COMMAND,
        user=BACKUP_USER,
        present=False,
        **become,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove every entry and file the deploy can have created.

    Entries are removed by their identity; each removal is fact-gated on the
    file, so a missing entry or repeated cleanup is a no-op. The example-created
    directory is handled separately: ``main`` runs ``cleanup_directory`` in a
    later deploy, only after a fresh ``CronFiles`` read confirms no non-hidden
    regular cron files remain in it.
    """
    become = privilege_kwargs(host.family)
    yield op(
        crontab.cron_file,
        name="Remove root nightly backup entry",
        path=BACKUP_PATH,
        command=BACKUP_COMMAND,
        user=BACKUP_USER,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove nobody nightly backup entry",
        path=BACKUP_PATH,
        command=BACKUP_COMMAND,
        user=ALT_USER,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove marker-named maintenance entry",
        path=BACKUP_PATH,
        command=MAINTENANCE_V2_COMMAND,
        user=ALT_USER,
        cron_name=MAINTENANCE_NAME,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove absolute-path sync entry and file",
        path=SYNC_PATH,
        command=SYNC_COMMAND,
        user=BACKUP_USER,
        present=False,
        **become,
    )
    yield op(
        crontab.cron_file,
        name="Remove temporary entry and file",
        path=TEMP_PATH,
        command=TEMP_COMMAND,
        user=BACKUP_USER,
        present=False,
        **become,
    )


def cleanup_directory(host: Host) -> Generator[OperationRequest]:
    """Remove the example-created ``/etc/cron.d`` directory when the re-check is clear.

    Gated on ``CRON_D_TO_REMOVE``, which ``main`` fills from a fresh
    ``CronFiles`` read after the entry cleanup deploy: only a host that started
    without the directory and whose check found no non-hidden regular cron files
    is eligible. ``files.directory(present=False)`` removes recursively, so
    hidden entries, subdirectories, or files created between that check and this
    deploy are not protected by it; hosts that started with ``/etc/cron.d`` are
    never eligible. The empty default keeps the module importable without a real
    host.
    """
    if host.name in CRON_D_TO_REMOVE:
        yield op(
            files.directory,
            name="Remove the example-created /etc/cron.d directory",
            path=CRON_D_DIR,
            present=False,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    global CRON_D_ABSENT, CRON_D_TO_REMOVE
    CRON_D_ABSENT = frozenset()
    CRON_D_TO_REMOVE = frozenset()
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Read-only probe: remember which hosts have no /etc/cron.d directory
        # before anything is deployed, so cleanup removes only a directory the
        # example itself created.
        CRON_D_ABSENT = await _snapshot_cron_d_absent(inventory)

        # --dry: prepare phase only. The cron files are read over SSH
        # (read-only) so the plan reflects each host's real state; no install
        # is sent.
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
            # Remove the example entries, files and example-created directory
            # whatever happened above -- the shared hosts must come back free
            # of them. A cleanup failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy succeeded.
            print("\n== Cleaning up cron.d example entries ==")
            try:
                await run(inventory, cleanup)
                CRON_D_TO_REMOVE = await _snapshot_empty_cron_d(
                    inventory, CRON_D_ABSENT
                )
                if CRON_D_TO_REMOVE:
                    print(
                        "\n== Removing example-created /etc/cron.d directories "
                        "with no visible cron files =="
                    )
                    await run(inventory, cleanup_directory)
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
