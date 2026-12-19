# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: atomically restore an uploaded rule snapshot on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects: first ``files.put`` uploads the snapshot (unprivileged scp
   into ``/tmp``), then ``iptables.restore`` loads it elevated (``sudo``,
   which both target families ship). Every request carries the
   ``is_iptables_host`` ``when`` guard.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

``iptables.restore`` is the atomic bulk-apply surface: iptables-restore
applies the whole file or fails without partial state -- the resolution
of the ``bulk_rule(rules=[...])`` proposal, which cannot exist because
``op()`` arguments must be hashable. The path is HOST-side (reemote
transfers are IO-only), so a controller-side snapshot rides ``files.put``
first: the source here is a module-level ``io.BytesIO``, seekable and
identity-stable across phases (a fresh stream inside the generator would
trip the determinism guard). The restore is idempotent on the
``IptablesPersistence`` fact: when the file already reproduces the live
rules, loading it changes nothing and is skipped.

**This example is compile-checked by the test suite, not executed
against the shared demo hosts**: a restore with the default
``noflush=False`` replaces the entire live rule set. The snapshot below
keeps INPUT's policy ACCEPT and an explicit SSH ACCEPT rule so a real
run could not lock the deploy out, but replacing a production firewall
is always an operator decision. Because the restore is destructive, the
example's cleanup pass reloads the live ruleset it snapshotted into a
backup file immediately before the deploy.

The deploy yields the restore twice. In the prepare phase the snapshot
file does not exist yet (the put has not run), so both restores plan as
changes; in the apply phase the first restore loads the uploaded file
and the second's fresh per-step fact cache sees live rules matching it
and reports no change.

This example assumes iptables and ipset are already provisioned on every target
host: run the standalone ``provision_iptables.py --inventory inventory.json
--present True`` first. This example does not provision iptables itself. It
makes its own host changes and undoes them: ``main`` first snapshots the live
ruleset to ``/tmp/reemote-rules-backup.v4`` with ``iptables.save`` (skipped by
``--check``), and the cleanup deploy reloads that backup with
``iptables.restore`` and removes both ``/tmp`` files in a ``finally``, so the
host's ruleset and ``/tmp`` are left as found. A cleanup failure is printed
on its own and never masks the deploy's error, while a cleanup failure after
a successful deploy still exits non-zero.

Every request carries the same ``when`` guard, ``is_iptables_host``: the
deploy runs on the Ubuntu and RedHat hosts, while the Alpine host has no
netfilter and reports a ``[skipped: when guard is_iptables_host]`` line
per request instead -- its plan and log rows stay in lockstep with the
elevated ``sudo`` the Ubuntu and RedHat hosts use. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_restore.py --inventory inventory.json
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
    iptables,
    op,
    run,
    validate_inventory,
)

# The snapshot in iptables-restore format, created once on the control
# machine: the same BytesIO object is passed to the put in every phase
# (OperationRequest compares streams by identity). The rule set keeps
# INPUT permissive and SSH explicitly allowed.
RULES_V4 = io.BytesIO(
    b"*filter\n"
    b":INPUT ACCEPT [0:0]\n"
    b":FORWARD ACCEPT [0:0]\n"
    b":OUTPUT ACCEPT [0:0]\n"
    b"-A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n"
    b"COMMIT\n"
)

# The host-side snapshot path: under /tmp, writable by whatever account
# the inventory logs in as, so the unprivileged scp transfer can write it;
# iptables-restore then reads it elevated through the sh -c wrapper.
REMOTE_RULES = "/tmp/reemote-rules.v4"

# Where ``main`` snapshots the live ruleset immediately before the deploy:
# the cleanup pass reloads it so the restore example leaves the host's rules
# exactly as it found them.
BACKUP_RULES = "/tmp/reemote-rules-backup.v4"

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import inventory_parser


def is_iptables_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The iptables
    module drives the netfilter ``iptables``/``ipset`` clients; the
    ``"Alpine"`` family has no netfilter and is skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Upload the snapshot, then restore it twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The put is an unprivileged transfer (sudo/su do not apply to
    transfers); the restores need CAP_NET_ADMIN, so they are flagged
    ``sudo=True`` and carry ``when=is_iptables_host`` -- Alpine's kernel
    has no netfilter for ``iptables-restore`` to talk to.

    The upload is guarded the same way, so an Alpine host receives no
    snapshot file either.
    """
    yield op(
        files.put,
        name="Upload the rule snapshot",
        src=RULES_V4,
        dest=REMOTE_RULES,
        when=is_iptables_host,
    )
    yield op(
        iptables.restore,
        name="Restore the rule snapshot",
        path=REMOTE_RULES,
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.restore,
        name="Restore the rule snapshot (again)",
        path=REMOTE_RULES,
        sudo=True,
        when=is_iptables_host,
    )


def backup(host: Host) -> Generator[OperationRequest]:
    """Snapshot the live ruleset so :func:`cleanup` can put it back.

    ``iptables.save`` writes the host's current rules to ``BACKUP_RULES``
    (``sudo`` -- the sh -c-wrapped redirect rides under root), guarded by
    ``is_iptables_host`` so the Alpine host is skipped like everywhere else.
    """
    yield op(
        iptables.save,
        name="Back up the live iptables rules",
        path=BACKUP_RULES,
        sudo=True,
        when=is_iptables_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Reload the backed-up ruleset and remove both ``/tmp`` files.

    ``iptables.restore`` puts the pre-run snapshot back (it is idempotent
    on the ``IptablesPersistence`` fact, so an unchanged ruleset is left
    alone), then ``files.file present=False`` removes the uploaded
    snapshot and the root-owned backup. Every request keeps the
    ``is_iptables_host`` guard, so the Alpine host is left untouched.
    """
    yield op(
        iptables.restore,
        name="Restore the backed-up iptables rules",
        path=BACKUP_RULES,
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        files.file,
        name="Remove the uploaded rule snapshot",
        path=REMOTE_RULES,
        present=False,
        when=is_iptables_host,
    )
    yield op(
        files.file,
        name="Remove the ruleset backup file",
        path=BACKUP_RULES,
        present=False,
        sudo=True,
        when=is_iptables_host,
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
        # so the plan reflects each host's real pre-deployment state; no content
        # is transferred and no command that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Snapshot the live ruleset *before* the deploy so the cleanup pass
        # can reload it. A backup failure aborts here, before anything has
        # changed on the host, so no restore is attempted.
        print("\n== Backing up the live ruleset ==")
        await run(inventory, backup)

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo this example's host changes whatever happened above (see
            # cleanup()): reload the backed-up ruleset and remove both /tmp
            # files. A cleanup failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy itself
            # succeeded.
            print("\n== Cleanup pass (undo the example) ==")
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