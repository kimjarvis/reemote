# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: write a netplan drop-in with ``netplan.config``.

Read the target hosts from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validate it up front with ``validate_inventory``, and run
reemote's two-phase model over real SSH. Every request carries
``when=is_netplan_host`` -- the ``Ubuntu`` family only, from
``SUPPORTED_FAMILIES`` in ``provision_netplan.py`` (netplan is Ubuntu's own
network configuration generator; Reemote previously ran it on RedHat through
EPEL but dropped that support) -- and ``sudo=True`` (``/etc/netplan`` is
root-owned).

``netplan.config`` holds the *whole file*: the ``content`` string is written
verbatim, so a dict or a Jinja2 template is dumped/rendered control-side and
passed in -- the base library imports no YAML or template library, and ``op()``
rejects unhashable request arguments anyway. Idempotence is a whole-file text
comparison against the ``NetplanFile`` fact, whose elevated tier can read the
``0600`` file the login user cannot see, so a re-run with unchanged content is a
genuine no-op. The write itself is the spool-and-install pair: an **unprivileged**
scp lands the text in a dest-derived ``/tmp`` directory, then an **elevated**
``sh -c`` installs it ``0600`` root:root (``mode``/``user``/``group`` override
that) and removes the spool.

The script yields the same write request twice to show idempotence across the two
phases -- the prepare phase plans both as changes (nothing is written yet), the
apply phase installs on the first and reports the second as a no-op -- then
removes the drop-in again in a ``finally`` cleanup deploy, so the example is
*self-restoring* on the shared demo hosts even if the apply phase fails partway
through. Both writes pass ``validate=False``: the default ``netplan generate``
step would render the drop-in into ``/run``, which a later removal does not
undo, so the example stages the file without ever generating or applying it. A
real deploy should keep the default validation and follow the write with its own
``netplan.apply`` request.

Run the prepare phase to get a plan, and the apply phase to execute it
(``--check`` stops after the plan). This example assumes netplan is already
provisioned -- run
``provision_netplan.py --inventory inventory.json --present True`` first; the
script does not provision it and only imports utility functions from that
helper.

**This operation writes root-owned network configuration.** The example stages
a drop-in that declares no interfaces and never generates or applies it, so it
is safe on a shared host; point ``--inventory`` at your own machines to execute
it for real, and preview it with ``--check`` first.

Run it with::

    uv run python examples/modules/netplan/netplan_config.py --inventory inventory.json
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

# The managed file and its complete desired text. A drop-in that only declares
# ``network: version: 2`` says nothing about any interface, so staging it changes
# no address, route or name server -- which is what makes the example safe to
# leave on a shared host between its two requests.
PATH = "/etc/netplan/99-reemote-example.yaml"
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
    """Write the drop-in twice -- to show idempotence -- across the two phases.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the operation's own content comparison decides what changes.
    """
    yield op(
        netplan.config,
        name="Install netplan drop-in",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.config,
        name="Re-install netplan drop-in (no-op)",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example drop-in again so the shared host is left as found."""
    yield op(
        netplan.absent,
        name="Remove netplan drop-in",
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
            # Remove the drop-in whatever happened above -- the shared host must
            # come back as the sweep found it. A cleanup failure must not
            # replace the apply error: print it and exit non-zero only when the
            # apply succeeded.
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
