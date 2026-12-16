# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure the Smallstep service account and group exist.

The inventory file is named by ``--inventory`` (e.g. ``inventory.json``) and
validated up front with ``validate_inventory``. This example assumes the
Smallstep binaries are already provisioned on the hosts: run the standalone
``provision_step_ca.py --inventory inventory.json --present True`` first. It
does not provision them and only imports utility functions from that script.

``step_ca.ensure_user`` creates the system group and user when absent, updates
the login shell when it differs, and is otherwise a no-op. The branch-free
deploy requests the default ``step`` account twice to show creation followed by
a no-op, changes its login shell to ``/bin/sh`` (another request then confirms
the reconciled shell is a no-op), restores the default shell, and creates a
second custom ``reemote-step-ca`` user and group to exercise the ``user`` and
``group`` options. Account changes use the family's escalation tool (``sudo``
on Ubuntu and RedHat, passwordless ``doas`` on Alpine).

The script prints a dry-run plan followed by the real apply log; ``--check``
stops after the plan and makes no host changes. It is self-restoring: its
``finally`` pass removes the ``step`` and ``reemote-step-ca`` accounts and
groups with an elevated ``Shell`` action after a real apply, never under
``--check``.

Run it with::

    uv run python examples/modules/step_ca/step_ca_ensure_user.py --inventory inventory.json
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    step_ca,
    validate_inventory,
)

# The step_ca provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_step_ca`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import inventory_parser

CUSTOM_USER = "reemote-step-ca"
CUSTOM_GROUP = "reemote-step-ca"

CLEANUP_SCRIPT = (
    "for user in step reemote-step-ca; do "
    'if getent passwd "$user" >/dev/null 2>&1; then userdel "$user" || exit $?; fi; '
    "done; "
    "for group in step reemote-step-ca; do "
    'if getent group "$group" >/dev/null 2>&1; then groupdel "$group" || exit $?; fi; '
    "done"
)
CLEANUP_COMMAND = f"sh -c {shlex.quote(CLEANUP_SCRIPT)}"

# The escalation tool per OS family: stock Alpine ships no sudo, only
# passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create, reconcile and repeat the default and custom accounts."""
    become = privilege_kwargs(host.family)
    yield op(
        step_ca.ensure_user,
        name="Create the step account",
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Ensure the step account (no-op)",
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Reconcile the step login shell",
        shell="/bin/sh",
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Re-run the reconciled shell (no-op)",
        shell="/bin/sh",
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Restore the step login shell",
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Create the custom user and group",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )
    yield op(
        step_ca.ensure_user,
        name="Ensure the custom user and group (no-op)",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Remove the example accounts and groups on every host, elevated."""
    for family, method in BECOME_METHODS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(
                hosts, Shell, command=CLEANUP_COMMAND, **{method: True}
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    CLEANUP_COMMAND,
                    result["exit_status"],
                    result["stderr"],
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

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Restore pass (remove the example accounts) ==")
            try:
                await _cleanup(inventory)
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
