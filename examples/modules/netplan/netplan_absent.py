# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: remove a netplan drop-in with ``netplan.absent``.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validate it up front with ``validate_inventory``, then build
a branch-free deploy that stages ``/etc/netplan/99-reemote-absent-demo.yaml``,
deletes it and asks for the deletion again, and runs reemote's two-phase model
over real SSH. Every request carries ``when=is_netplan_host`` -- the ``Ubuntu``
family only, from ``SUPPORTED_FAMILIES`` in ``provision_netplan.py`` -- and
``sudo=True``, since deleting under ``/etc`` needs root.

``netplan.absent`` is gated by the same ``NetplanFile`` fact ``config`` writes
against, and it is that fact's elevated tier which makes the gate honest: a
``0600`` root-owned file the login user cannot open is still *seen* (so it gets
removed), while a genuinely missing file yields nothing at all. The removal is a
plain ``rm -f`` -- the spool pattern is for writing, not deleting -- and because
whole-file removal is the operation's only job, there is no ``present`` flag on
``config``.

The example is *self-restoring*: the file it deletes is the one it just staged,
and a ``finally`` cleanup deploy runs ``netplan.absent`` again so a failure
partway through the apply phase cannot leave the drop-in behind -- the shared
demo hosts keep the netplan configuration they had. Staging uses
``validate=False``, so the drop-in is never rendered into ``/run`` and the
deletion leaves nothing stale behind. Note what removal does **not** do: it
withdraws the file, not the file's effect on the running stack, so a deploy that
retires a real interface config follows it with its own ``netplan.apply``
request.

Run the prepare phase to get a plan, and the apply phase to execute it
(``--check`` stops after the plan). This example assumes netplan is already
provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first; the
script does not provision it and only imports utility functions from that
helper.

Run it with::

    uv run python examples/modules/netplan/netplan_absent.py --inventory inventory.json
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
    netplan,
    op,
    run,
    validate_inventory,
)

# Staged, then deleted, then deleted again: the pair shows both the change and
# the no-op, and the second deletion is what the apply phase reports as such.
PATH = "/etc/netplan/99-reemote-absent-demo.yaml"
CONTENT = "network:\n  version: 2\n"


# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import SUPPORTED_FAMILIES, inventory_parser


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host is in ``SUPPORTED_FAMILIES`` (Ubuntu only)."""
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the drop-in, remove it, then remove it again (a no-op).

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``NetplanFile`` read decides what changes.
    """
    yield op(
        netplan.config,
        name="Stage the drop-in to retire",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.absent,
        name="Remove the drop-in",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.absent,
        name="Re-remove the drop-in (no-op)",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the staged drop-in again if the apply phase failed partway."""
    yield op(
        netplan.absent,
        name="Clean up the staged drop-in",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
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
        skipped = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if skipped:
            print("== Skipping non-Ubuntu hosts: " + ", ".join(skipped) + " ==")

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
            # Remove the staged drop-in whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print(f"\n== Cleaning up {PATH} ==")
            try:
                _, cleanup_report, _hosts = await run(inventory, cleanup)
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
