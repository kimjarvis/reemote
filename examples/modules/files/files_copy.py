# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: copy a remote file to a new name with files.copy.

This is a *usage* example, not part of the library. It shows ``files.copy``
with the Ansible ``copy remote_src: true`` parity (issue #22): ``src`` is a
remote path, ``dest`` is either an existing remote *directory* (the copied
path becomes ``dest/basename(src)``) or -- as here -- a full file path, so
the copy **renames**. ``mode``/``user``/``group`` converge the target's
metadata in the same request, and ``overwrite=True`` is **sha1-gated**: an
existing target with equal content is a no-op, a drifted one is overwritten
once and then converges (Ansible's ``force: yes`` idempotence). Without
``overwrite`` an existing target with different content raises
``ValueError``.

Two properties shape the script:

* The idempotent branch is content *and* metadata: an existing regular-file
  target whose sha1 matches the source skips the copy, and only a
  ``chmod``/``chown`` whose requested value differs from the ``File`` fact's
  row is issued. Run 3 repeats run 2's deploy to show the literal no-op --
  every request reports no change.
* An absent source or an absent/non-directory rename parent raises
  ``ValueError`` in **both** phases -- reemote operations are phase-unaware,
  so the baseline's soft plan-time logging of those cases is deliberately dropped
  (the same strictness as ``files.move``). A "create the file then copy it"
  flow therefore cannot share one deploy: the prepare phase would raise on
  the not-yet-created source. That is why this script spans two complete
  runs, the sanctioned split also shown in
  ``examples/demonstrations/composition/two_deploy_split.py``.

Run 1 stages the payload with ``files.put`` (an unprivileged scp transfer of
a module-level stream -- one stable identity across both phases) into
``/tmp``. Run 2 copies it to a *renamed* file under ``/var/tmp`` with mode
``0644``; run 3 repeats the copy and converges to a no-op. A cleanup pass then
removes both the staging file and the copied target so the host is left as
found. Both directories exist on every host and are writable by any login
user, so the example depends on no account's home directory existing and
nothing here is elevated; for a root-owned destination such as a PHP module
under ``/usr/lib`` the copy request would carry ``sudo=True`` (and
``user``/``group`` would name the owning account).

No ``when`` guard is carried here: the deploy needs no OS-family eligibility
check, because every step is family-neutral -- an unprivileged scp staging
transfer plus ``cp``/``chmod``/``stat`` text over the world-writable ``/tmp``
and ``/var/tmp``. The same deploy therefore runs on hosts in every family in
the inventory (``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"``), and plan and log
show a real command (or "no change") in each host's lockstep slot instead of a
``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.put``, ``files.copy`` and ``files.file`` and does
not provision anything itself. The inventory path is given by ``--inventory``
(e.g. ``inventory.json``); edit that file to target your machines. ``--check``
stops after the first dry plan; a real run applies all three runs and then
removes the staged and copied files in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_copy.py --inventory inventory.json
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
PAYLOAD = io.StringIO("staged by the reemote files.copy example\n")

# Staging source under /tmp and a full file path under /var/tmp: the dest
# is not an existing directory, so the copy renames the payload to
# /var/tmp/reemote-copy-renamed.txt (the Ansible copy remote_src shape).
# Two distinct world-writable directories that exist on every host, so the
# copy has a real destination other than its source and no home directory
# is assumed.
STAGED = "/tmp/reemote-copy.txt"
DEST = "/var/tmp/reemote-copy-renamed.txt"

def stage(host: Host) -> Generator[OperationRequest]:
    """Run 1: stage the payload into /tmp, unprivileged, branch-free."""
    yield op(files.put, name="Stage payload", src=PAYLOAD, dest=STAGED)


def install(host: Host) -> Generator[OperationRequest]:
    """Run 2 (and run 3): copy the staged file to its renamed target.

    One request renames, sets mode ``0644`` and converges on drift:
    ``overwrite=True`` is sha1-gated, so a target left by a previous script
    run with equal content is a no-op and a drifted one is overwritten
    once. The staging file stays in /tmp until cleanup removes it.
    """
    yield op(
        files.copy,
        name="Copy payload to renamed dest",
        src=STAGED,
        dest=DEST,
        mode="0644",
        overwrite=True,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the staged payload and the copied target after the runs."""
    yield op(
        files.file,
        name="Remove staged payload (cleanup)",
        path=STAGED,
        present=False,
    )
    yield op(
        files.file,
        name="Remove copied target (cleanup)",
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

            # Run 2: the source now really exists, so the copy's validation
            # passes in the prepare phase too. --dry first, then the real copy.
            plans, _, _hosts = await run(inventory, install, dry=True)
            print("\n== Run 2 plan: copy payload (--dry) ==")
            print(format_plan(plans))

            plans, report, _hosts = await run(inventory, install)
            print("\n== Run 2 log: copy payload ==")
            assert report is not None
            print(format_log(report))

            # Run 3: the same deploy again -- the target's sha1 and mode now
            # match, so the sha1-gated overwrite reports no change.
            plans, _, _hosts = await run(inventory, install, dry=True)
            print("\n== Run 3 plan: repeat copy (--dry) ==")
            print(format_plan(plans))

            plans, report, _hosts = await run(inventory, install)
            print("\n== Run 3 log: repeat copy (no-op) ==")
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