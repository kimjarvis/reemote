# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable intra-zone forwarding with ``firewalld.forward``.

This is a *usage* example, not part of the library. It drives reemote's
prepare/apply model over a **real SSH transport** (asyncssh), reading the
inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
validating it with ``validate_inventory``. Unlike the pytest suite, it uses
``Host.from_inventory`` rather than ``SimulatedHost``.

``firewalld.forward`` controls routing between interfaces bound to the same
zone. It is distinct from ``forward_port``: it changes the zone's ``forward``
boolean, not individual port redirections or the zone's allow/block rules.
Idempotence reads ``FirewalldZones.forward`` in each configuration scope. The
default ``permanent=True`` dual-applies, permanent first; ``enabled=False``
renders ``--remove-forward``. The script yields the same request twice so the
apply phase shows a change followed by a no-op through its fresh fact cache;
``--check`` stops after the dry plan without changing the host.

Every request carries the static ``when=is_redhat`` guard and the mutating
requests use ``sudo=True``. The example assumes firewalld is already installed
and running on the supported hosts: run ``provision_firewalld.py --inventory
inventory.json --present True`` first if it is not. The example does not
provision the daemon itself -- it only imports the shared inventory parser
from that script.

The script captures the forwarding state in both scopes before the demo and
restores it from a ``finally`` block; ``--check`` skips the restore. The
firewalld package installed by the provisioner stays installed. **Review the target
zone's interfaces before running live**: forwarding changes packet flow when
multiple interfaces are bound to ``public``.

Run it with::

    uv run python examples/modules/firewalld/firewalld_forward.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldZones,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    firewalld,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_firewalld import SUPPORTED_FAMILIES, inventory_parser

ZONE = "public"
ENABLED = True

# Static snapshots make the restore generator deterministic across phases.
ORIGINAL_FORWARD: dict[str, dict[bool, bool]] = {}


def is_redhat(host: Host) -> bool:
    """Eligibility reads only static inventory data, never mutable facts."""
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable forwarding twice, demonstrating change-then-no-op on apply."""
    yield op(
        firewalld.forward,
        name=f"Enable intra-zone forwarding on {ZONE}",
        zone=ZONE,
        enabled=ENABLED,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.forward,
        name=f"Re-ensure forwarding on {ZONE} (no-op)",
        zone=ZONE,
        enabled=ENABLED,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore only captured state; hosts never captured build nothing."""
    scopes = ORIGINAL_FORWARD.get(host.name, {})
    for permanent in (True, False):
        if permanent in scopes and scopes[permanent] != ENABLED:
            scope = "permanent" if permanent else "runtime"
            yield op(
                firewalld.forward,
                name=f"Restore {scope} forwarding on {ZONE}",
                zone=ZONE,
                enabled=scopes[permanent],
                permanent=permanent,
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

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        # Capture both scopes before the demo changes them.
        for permanent in (True, False):
            captured = await gather_fact(hosts, FirewalldZones, permanent=permanent)
            for name, records in captured.items():
                record = records.get(ZONE)
                if record is not None:
                    ORIGINAL_FORWARD.setdefault(name, {})[permanent] = record["forward"]
        restore_needed = bool(ORIGINAL_FORWARD)
        print("\n== Original forwarding state ==")
        print(json.dumps(ORIGINAL_FORWARD))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
