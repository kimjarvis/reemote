# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a systemd timer unit file with ``systemd.timer``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``), opening real asyncssh
connections that ``run`` closes when it finishes.

``systemd.timer`` is a reemote original. It renders a ``.timer`` unit file from
typed ``on_calendar`` and ``persistent`` fields: ``on_calendar`` accepts one
calendar expression or a tuple rendered as repeated ``OnCalendar=`` lines, and
``persistent`` renders ``Persistent=true`` or ``Persistent=false`` so missed
runs are caught up after downtime. An optional ``description`` adds a
``[Unit]`` section; the ``[Install]`` section enables the timer in
``timers.target``. A bare unit name gains ``.timer`` and other unit suffixes
are rejected. The file is written only when the rendered content differs from
what is already there (idempotent through the in-namespace content fact), then
chains ``systemctl daemon-reload`` so systemd re-reads the unit;
``present=False`` removes the file (and reloads) instead.

The write follows the ``dnf.repo`` spool pattern: an **unprivileged** scp
transfer spools the rendered unit file into a dest-derived ``/tmp`` directory,
then an **elevated** ``sh -c`` install creates the parent directory, copies the
file into place, ``chmod 0644`` it and removes the spool. Only the install is
escalated -- the transfer itself never is -- so the request is flagged
``sudo=True`` while the file lands root-owned with predictable permissions.
``global_scope=True`` selects the all-users unit-file tree under
``/etc/systemd/user`` instead and manages only the file itself (no manager
reload can be chained in that scope, and it cannot be combined with
``user_mode``/``machine``/``user_name``). ``daemon_reload`` defaults to True for
system scope and False for global scope, and an explicit True is rejected
globally; ``no_block`` and ``force`` are forwarded to the chained daemon-reload.

The script yields the *same* system timer request twice to show idempotence
across the two phases: the prepare phase plans both as changes when the unit
file is absent (nothing is sent in prepare), while the apply phase writes on
the first and reports the second as a no-op, because the fresh per-step fact
cache now sees the rendered content the first step installed. It also installs
a second timer in the all-users ``global_scope=True`` tree for the nonexistent
``reemote-example-global`` unit so that scope is exercised without any manager
command. No timer is enabled or started, so the example never schedules a job
on the host.

**This operation writes root-owned configuration and reloads systemd, so the
shared demo hosts need the file-install capability the SELinux host policy
section of the docs describes.** Every request carries ``when=is_supported``,
reading only static ``host.family`` so hosts outside ``SUPPORTED_FAMILIES``
(``"Ubuntu"`` and ``"RedHat"``, imported from ``provision_systemd.py``) -- such
as the OpenRC ``alpine`` host -- are skipped rather than failing on a missing
``systemctl``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
The example is self-restoring: a cleanup deploy in ``finally`` removes the
system and global timer files again (``present=False``; the system removal also
daemon-reloads with ``no_block``/``force``), even after a failed apply.
``--check`` never runs the cleanup.

Run it with::

    uv run python examples/modules/systemd/systemd_timer.py --inventory inventory.json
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
    format_log,
    format_plan,
    op,
    run,
    systemd,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser

# The system-scope timer name; a bare name gets ``.timer`` appended.
UNIT = "reemote-example"

# Two schedules render as two OnCalendar= lines. Immutable module-level
# constants so the same content is rendered in both phases (a mutable container
# would trip the determinism guard and the offline example harness).
SCHEDULES = ("Mon..Fri *-*-* 06:00:00", "Sat,Sun *-*-* 12:00:00")

# The nonexistent unit used to exercise the all-users global scope.
GLOBAL_UNIT = "reemote-example-global"
GLOBAL_SCHEDULE = "daily"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the system timer twice plus a global-scope timer.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=is_supported`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd.timer,
        name="Install the example timer",
        unit=UNIT,
        on_calendar=SCHEDULES,
        persistent=True,
        description="Reemote example timer",
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.timer,
        name="Re-install the example timer (no-op)",
        unit=UNIT,
        on_calendar=SCHEDULES,
        persistent=True,
        description="Reemote example timer",
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.timer,
        name="Install a timer in the all-users unit-file scope",
        unit=GLOBAL_UNIT,
        on_calendar=GLOBAL_SCHEDULE,
        persistent=False,
        global_scope=True,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example timer files again (system removal reloads systemd)."""
    yield op(
        systemd.timer,
        name="Remove the example timer",
        unit=UNIT,
        present=False,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.timer,
        name="Remove the example all-users timer",
        unit=GLOBAL_UNIT,
        present=False,
        global_scope=True,
        sudo=True,
        when=is_supported,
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

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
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
            # Undo the example timer files whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print("\n== Cleaning up the example timer files ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
