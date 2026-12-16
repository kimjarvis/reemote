# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage a symbolic link on real hosts of every family with files.link.

This is a *usage* example, not part of the library. It drives the
``files.link`` operation through reemote's two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Write a *deploy generator* that yields ``op(files.link, ...)`` requests.
   The generator is plain sync code -- it only describes work, it never
   touches a host.
3. Call ``run(inventory, deploy, dry=True)`` for the prepare phase: the
   operation is materialized against each host's real pre-deployment state
   (read-only fact gathering over SSH) and ``format_plan`` shows what would
   change. Nothing is sent.
4. Call ``run(inventory, deploy)`` for the real run: prepare again, then
   apply in lockstep across hosts, with ``format_log`` showing every
   command and whether it changed anything.

The operation is idempotent: it reads the link's current target and
metadata through the ``Link`` fact (the stat/ls chain over SSH) and
yields commands only where they differ -- ``ln -s`` (plain ``ln`` with
``symbolic=False``) creates a missing link, a link pointing at another
target is removed (``rm -f``) and recreated (never ``ln -sf``),
``user``/``group`` ownership is edited with ``chown -h`` (the link
itself, never its target), and ``present=False`` removes it with
``rm -f``. A missing parent directory is ``mkdir -p``'d first unless
``create_remote_dir=False``, and a path held by a regular file or
directory raises unless ``force=True`` removes it first (the baseline's
timestamped ``force_backup`` is deliberately dropped -- the
``datetime.now()`` in the ``mv`` would differ between the phases).
The deploy ensures the same link twice to prove it: the second request
is a guaranteed no-op because the first request's ``ln -s`` is visible
to it through the fresh per-step fact cache -- exactly the "act, then
read" property the lockstep apply phase provides.

Hard links (``symbolic=False``) need a second reading: the ``Link``
fact answers ``False`` for one, so the operation re-reads the path
through ``File`` and asks ``SameFile`` whether that file already *is*
the target. Link removals of regular files need ``force=True`` or
``files.file`` (see ``files_op_file.py``). The link lives in ``/tmp``,
writable by any login user, so no ``sudo``/``su`` elevation is needed;
``/tmp`` already exists, so ``create_remote_dir`` probes it and leaves it
alone. A root-owned link path would instead carry the family's escalation
tool on the request (see ``files_ini_option.py``).

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` via ``run``'s ``host_factory`` and never touches the
network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection, reads the link for real, and runs ``ln -s`` (or the
``rm -f`` + ``ln -s`` relink pair) when it differs.

No ``when`` guard is carried here: the deploy needs no OS-family eligibility
check, because every step is family-neutral -- ``ln -s``/``rm -f``/``test``
text over a world-writable ``/tmp`` link path pointing at ``/etc/os-release``,
which every family ships. The same deploy therefore runs on hosts in every
family in the inventory (``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"``), and plan
and log show a real command (or "no change") in each host's lockstep slot
instead of a ``[skipped: when guard ...]`` line.

The script assumes the supporting software is already provisioned: run the
standalone ``provision_files.py --inventory inventory.json --present True``
first. It uses only ``files.link`` and does not provision anything itself. The
inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit that
file to target your machines. ``--check`` stops after the dry plan; a real run
applies the link requests and then removes the link in a cleanup pass.

Run it with::

    uv run python examples/modules/files/files_op_link.py --inventory inventory.json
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

# The link to manage: a /tmp path, writable by whatever account the inventory
# logs in as, so the unprivileged shell can create it, pointing at the
# release-info symlink every mainstream distro ships under /etc.
LINK_PATH = "/tmp/reemote-link"
LINK_TARGET = "/etc/os-release"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the same link twice: the second request proves idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    Neither request is elevated: the link path is login-user writable.
    """
    yield op(
        files.link,
        name="Ensure link",
        path=LINK_PATH,
        target=LINK_TARGET,
    )
    yield op(
        files.link,
        name="Re-ensure link",
        path=LINK_PATH,
        target=LINK_TARGET,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example link so the shared host is left as found."""
    yield op(
        files.link,
        name="Remove link (cleanup)",
        path=LINK_PATH,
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

        # --dry: prepare phase only. The current link target is still read
        # over SSH (read-only) so the plan reflects each host's real
        # pre-deployment state; no command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. The first
            # request runs ln -s -- or the rm -f + ln -s relink pair -- when
            # the link is missing or wrong; the second sees the corrected link
            # and reports no change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the example link ==")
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
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
