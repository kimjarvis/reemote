# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Relabel a tree from the fcontext database with ``selinux.restorecon``.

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

``selinux.restorecon`` is a reemote original (the baseline ships no restorecon
operation): it reapplies the persistent fcontext database to existing
files -- the documented remedy for ``selinux.file_context``'s limitation
that ``chcon`` labels are runtime-only and a relabel reverts them, and for
``selinux.file_context_mapping``'s limitation that a database rule never
touches labels files already carry. Here ``/var/www/html`` is relabelled
recursively (``restorecon -R``, the default ``recurse=True``); the deploy
adds a third request with ``force=True``, which adds ``-F`` and resets even
the user-customizable user/role/level components, not just the type.

The operation is deliberately **stateless**: reemote has no fact that
compares a whole tree's labels against the database (that would mean
walking every file), so every request yields its ``restorecon`` and
reports a change -- in the prepare plan *and* in the apply log, on the
first run and on every re-run. The script yields the request three times
to make that contract visible: unlike the fact-driven operations, the
second and third requests are *not* no-ops. restorecon itself is harmless
to re-run (it only writes labels that differ), so the always-changed report
is honest about what the tool cannot know in advance. Pair it *after* a
mapping step when the relabel must reflect a rule the same deploy just
wrote (see ``examples/modules/selinux/selinux_op_file_context_mapping.py``).

``restorecon`` writes root-owned labels, so all requests are flagged
``sudo=True`` and the driver elevates their commands over SSH.

Nothing is left on the host: the demo's target need not exist beforehand
-- ``main`` probes the tree with the ``FileExists`` fact, provisions it
with ``files.directory`` only where the probe found it missing, and a
restore pass driven from a ``finally`` removes exactly the directories
this script created. A pre-existing tree is never deleted; its contents
keep their database-prescribed labels either way, which is what
``restorecon`` converges on. Interrupted runs restore too.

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

Run it with::

    uv run python examples/modules/selinux/selinux_restorecon.py --inventory inventory.json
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

# The tree to relabel: httpd's document root, recursively. The replacement
# demo hosts run no httpd, so ``main`` provisions a missing tree (and
# removes it again in the restore pass); a pre-existing one is only
# relabelled.
RELABEL_PATH = "/var/www/html"

# Whether the tree existed before the script touched it, filled by
# ``main`` from the ``FileExists`` fact. ``provision_deploy`` and
# ``restore_deploy`` read only this static snapshot, so their phases
# agree, and offline it is empty -- neither pass builds anything.
ORIGINAL_DIR: dict[str, bool] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Relabel /var/www/html three times, to show the stateless contract.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    All three requests yield their restorecon and report a change: the
    operation has no fact to compare against, so -- unlike the fact-driven
    operations -- the repeats are *not* no-ops. The third sets ``force=True``
    to exercise ``restorecon -F``. Re-running restorecon is harmless (it only
    writes labels that differ).

    ``restorecon`` writes root-owned labels, so all requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.restorecon,
        name="Relabel /var/www/html from the database",
        path=RELABEL_PATH,
        recurse=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.restorecon,
        name="Relabel /var/www/html again (still changed)",
        path=RELABEL_PATH,
        recurse=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.restorecon,
        name="Force-relabel /var/www/html (reset all components)",
        path=RELABEL_PATH,
        recurse=True,
        force=True,
        sudo=True,
        when=is_redhat,
    )


def provision_deploy(host: Host) -> Generator[OperationRequest]:
    """Create the document root where the probe found it missing.

    Branches only on the ``ORIGINAL_DIR`` snapshot, so both phases of this
    pass agree. ``files.directory`` mkdir -p's the whole tree, so one
    request provisions ``/var/www/html``; a host that already had it (or
    was never captured) yields nothing here.
    """
    if ORIGINAL_DIR.get(host.name) is not False:
        return
    yield op(
        files.directory,
        name="Provision the document root",
        path=RELABEL_PATH,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the tree on hosts where this script was the one that made it.

    Branches only on the snapshot, so the restore pass stays deterministic.
    The relabelling itself needs no undo -- restorecon only writes the
    labels the persistent database prescribes, which is the state a
    pre-existing tree was in anyway. A host that had no tree gets the
    provisioned one deleted; a pre-existing tree is left standing.
    """
    if ORIGINAL_DIR.get(host.name) is not False:
        return
    yield op(
        files.directory,
        name="Remove the provisioned document root",
        path=RELABEL_PATH,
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

        # Probe the tree on every RedHat host *before* anything is created
        # or relabelled -- a read-only ``FileExists`` gather over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_DIR.clear()
        ORIGINAL_DIR.update(await gather_fact(hosts, FileExists, RELABEL_PATH))
        print("\n== Original tree (captured for the provision/restore passes) ==")
        print(json.dumps(ORIGINAL_DIR, indent=2))
        restore_needed = bool(ORIGINAL_DIR)

        # Give the demo a real target before it runs: this pass creates the
        # tree only where the probe above found it missing.
        if False in ORIGINAL_DIR.values() and not args.check:
            print("\n== Provision pass (create the demo's target) ==")
            _, provision_report, _ = await run(inventory, provision_deploy)
            assert provision_report is not None
            print(format_log(provision_report))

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
        # The undo pass runs even when the demo failed midway -- a partly
        # provisioned tree is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the host altered, so it must exit
                # non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())