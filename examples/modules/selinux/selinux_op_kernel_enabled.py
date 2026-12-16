# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile SELinux kernel boot parameters with ``selinux.kernel_enabled``.

The operation reads ``grubby --info=ALL`` through the ``KernelEnabled`` fact
and adds or removes ``selinux=0`` from every configured boot entry. It changes
the *next boot* only: it never changes the running SELinux mode, never edits
``/etc/selinux/config`` and never issues a reboot.

The example reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validated up front with ``validate_inventory``, and
assumes the supporting SELinux tooling is already provisioned on its hosts:
run the standalone ``provision_selinux.py --inventory inventory.json --present
True`` first. It does not provision the tooling itself. After printing the
prepare-phase plan ``--check`` stops before the apply run, so no host is changed.

The demo captures each RedHat host's original all-kernel state before doing
any work. A consistent host is flipped to the opposite state and repeated (the
second request is an apply-phase no-op), then flipped back and repeated (so
both directions of the state machine are exercised), and a ``finally``-driven
restore pass re-ensures the captured state. A host whose entries are mixed or
unknown is skipped: the Boolean fact cannot reconstruct that original mixture
exactly, so the demo refuses to destroy information it cannot restore.

Run it with::

    uv run python examples/modules/selinux/selinux_op_kernel_enabled.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    KernelEnabled,
    OperationRequest,
    PrivilegeError,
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


def is_redhat(host: Host) -> bool:
    """Target only inventory entries in the RedHat OS family."""
    return host.family == "RedHat"


def build_deploy(
    snapshot: dict[str, bool | None],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the demo deploy from a frozen pre-deployment snapshot.

    Branching on the snapshot is deterministic across phases. Each consistent
    host walks both directions of the state machine with an apply-phase no-op
    repeat each way, ending in the state it started in. Mixed/unknown and
    uncaptured hosts yield nothing rather than risk a change that the Boolean
    restore fact could not reverse exactly.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        original = snapshot.get(host.name)
        if original is None:
            return
        if original:
            steps = (
                (False, "Disable SELinux at boot"),
                (False, "Re-ensure SELinux disabled at boot (no-op)"),
                (True, "Re-enable SELinux at boot"),
                (True, "Re-ensure SELinux enabled at boot (no-op)"),
            )
        else:
            steps = (
                (True, "Enable SELinux at boot"),
                (True, "Re-ensure SELinux enabled at boot (no-op)"),
                (False, "Disable SELinux at boot"),
                (False, "Re-ensure SELinux disabled at boot (no-op)"),
            )
        for enabled, name in steps:
            yield op(
                selinux.kernel_enabled,
                name=name,
                enabled=enabled,
                sudo=True,
                when=is_redhat,
            )

    return deploy


def build_restore_deploy(
    snapshot: dict[str, bool | None],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the same frozen snapshot."""

    def restore_deploy(host: Host) -> Generator[OperationRequest]:
        original = snapshot.get(host.name)
        if original is None:
            return
        yield op(
            selinux.kernel_enabled,
            name=f"Restore SELinux {'enabled' if original else 'disabled'} at boot",
            enabled=original,
            sudo=True,
            when=is_redhat,
        )

    return restore_deploy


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

        snapshot = await gather_fact(hosts, KernelEnabled)
        print("\n== Original kernel states (captured for the restore pass) ==")
        print(json.dumps(snapshot, indent=2))
        inconsistent = [name for name, state in snapshot.items() if state is None]
        if inconsistent:
            print(
                "\n== Skipped (mixed or unknown boot entries): "
                + ", ".join(inconsistent)
                + " =="
            )
        restore_needed = any(state is not None for state in snapshot.values())
        demo_deploy = build_deploy(snapshot)
        restore_deploy = build_restore_deploy(snapshot)

        plans, _, _hosts = await run(inventory, demo_deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        plans, report, _hosts = await run(inventory, demo_deploy)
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
        # Restore even after an interrupted or partially failed demo. Closing
        # the capture connections is nested so a close failure cannot skip the
        # undo pass; a failed restore remains a visible non-zero exit.
        try:
            if restore_needed and not args.check:
                print("\n== Restore pass (undo the demo) ==")
                try:
                    _, restore_report, _ = await run(inventory, restore_deploy)
                    assert restore_report is not None
                    print(format_log(restore_report))
                except (CommandError, HostConnectionError, PrivilegeError) as exc:
                    print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                    raise SystemExit(1) from exc
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
