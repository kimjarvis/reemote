# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Schedule a full-system SELinux relabel with ``selinux.autorelabel``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``selinux.autorelabel`` is a reemote original (the baseline ships no
autorelabel operation): it creates the ``/.autorelabel`` marker file
(``touch /.autorelabel``) that tells the next boot to relabel *every* file
on the system from the fcontext database. **Warning -- this is a heavy,
disruptive remedy**: the relabel runs before services start and can take
many minutes on a large filesystem, and it only happens at the *next
reboot*, which this operation does not trigger (reboot deliberately, or
with the ``server.reboot`` operation, when you are ready). Use it when
SELinux is being switched from disabled to enabled -- files created while
it was off carry no labels at all -- or when the filesystem's contexts are
severely corrupted; for one tree, ``selinux.restorecon`` is the surgical
tool instead.

The operation is idempotent on the marker's existence: when
``/.autorelabel`` is already present a relabel is already pending and the
request is a no-op. The script yields the request twice to show that: the
prepare phase plans both as changes when the marker is absent (nothing is
sent in prepare), while the apply phase creates it on the first and
reports the second as a no-op ("a full relabel is already pending").

Creating a file at ``/`` needs root, so both requests are flagged
``sudo=True`` and the driver elevates their commands over SSH. The
disabled-to-enabling flow this operation belongs to is completed by the
``selinux.config`` operation in
``examples/modules/selinux/selinux_config.py`` (set ``SELINUX=enforcing``
for the next boot) followed by a reboot.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot.

The script assumes the supporting SELinux tooling is already provisioned on
its hosts: run the standalone ``provision_selinux.py --inventory inventory.json
--present True`` first. It does not provision the tooling itself. It reads the
inventory file named by ``--inventory`` (e.g. ``inventory.json``), validated
up front with ``validate_inventory``. After printing the prepare-phase plan
``--check`` stops before the apply run, so no host is changed.

The demo does not leave a relabel scheduled for hosts whose marker it created: ``main`` probes
``/.autorelabel`` through the ``FileExists`` fact *before* the deploy runs,
and a restore pass driven from a ``finally`` removes the marker (via
``files.file`` with ``present=False``) only on hosts where the probe found
it absent -- a marker an operator had placed on purpose is left alone.
Without that undo, the next unplanned reboot would sit through a
full-filesystem relabel, so even an interrupted demo hands the hosts back
their original boot behaviour.

Run it with::

    uv run python examples/modules/selinux/selinux_autorelabel.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_selinux`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_selinux import inventory_parser

# The boot marker ``selinux.autorelabel`` touches (the operation's own
# ``AUTORELABEL_PATH`` constant, spelled as a local constant the restore
# deploy can hand to ``files.file``).
MARKER_PATH = "/.autorelabel"

# Whether the marker existed before the demo ran, filled by ``main`` from
# the ``FileExists`` fact. ``restore_deploy`` reads only this static
# snapshot, so its two phases agree, and offline it is empty -- the
# restore builds nothing.
ORIGINAL_MARKER: dict[str, bool] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Schedule a full relabel -- twice, to show the pending-marker no-op.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates /.autorelabel when it is absent; the second
    is a guaranteed no-op in the apply phase, because the marker the first
    step created is already visible through the fresh per-step state.

    Creating a file at / needs root, so both requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.autorelabel,
        name="Schedule a full relabel at next boot",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.autorelabel,
        name="Re-schedule the relabel (no-op, already pending)",
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the marker on hosts where the demo was the one that touched it.

    Branches only on ``ORIGINAL_MARKER`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. A host whose
    marker already existed scheduled nothing new and is left untouched; a
    host never captured yields nothing, which is what the offline harness
    drains.
    """
    if ORIGINAL_MARKER.get(host.name) is not False:
        return
    yield op(
        files.file,
        name="Cancel the scheduled relabel",
        path=MARKER_PATH,
        present=False,
        sudo=True,
        when=is_redhat,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Probe the marker on every RedHat host *before* the demo touches
        # it -- one read-only ``FileExists`` gather over the inventory's own
        # connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_MARKER.clear()
        ORIGINAL_MARKER.update(await gather_fact(hosts, FileExists, MARKER_PATH))
        print("\n== Marker present (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_MARKER, indent=2))
        restore_needed = bool(ORIGINAL_MARKER)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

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
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo failed midway -- a marker the
        # first request already created is still removed.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves a full relabel scheduled at the
                # next boot, so it must exit non-zero even when the demo
                # itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())