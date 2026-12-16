# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: initialize a Smallstep CA once, never overwriting an existing CA.

The inventory file is named by ``--inventory`` (e.g. ``inventory.json``) and
validated up front with ``validate_inventory``. This example assumes the
Smallstep binaries are already provisioned on the hosts: run the standalone
``provision_step_ca.py --inventory inventory.json --present True`` first. It
does not provision them and only imports utility functions from that script.

``step_ca.initialize_ca`` skips initialization whenever ``ca.json`` already
exists. The deploy exercises its non-default options on a custom tree: it
ensures the custom ``reemote-step-ca`` account, stages a throwaway demo
password file with ``files.install`` as ``0400`` for that account, reconciles
the custom directories, then initializes ``ca.json`` with a custom CA name,
DNS names, unprivileged loopback address, initial provisioner name and
configuration path, and repeats the request to show no overwrite. The demo
password is a non-secret throwaway value that is never printed and is removed
by the restore pass; a real deployment supplies the password file from a
secret manager. Initialization creates real CA key material, so target only
dedicated, disposable hosts.

The script prints a dry-run plan followed by the real apply log; ``--check``
stops after the plan and makes no host changes. It is self-restoring: its
``finally`` pass removes the custom CA tree and account with an elevated
``Shell`` action after a real apply, never under ``--check``.

Run it with::

    uv run python examples/modules/step_ca/step_ca_initialize_ca.py --inventory inventory.json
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
    files,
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

DEMO_PASSWORD = "reemote-step-ca-demo-password\n"
CUSTOM_ROOT = "/etc/step-ca-example"
CUSTOM_USER = "reemote-step-ca"
CUSTOM_GROUP = "reemote-step-ca"
CONFIG_PATH = f"{CUSTOM_ROOT}/config/ca.json"
SECRETS_DIR = f"{CUSTOM_ROOT}/secrets"
DATA_DIR = f"{CUSTOM_ROOT}/db"
PASSWORD_FILE = f"{SECRETS_DIR}/password.txt"
CA_NAME = "Reemote Example CA"
CA_DNS = ("localhost", "ca.example.com")
CA_ADDRESS = "localhost:9000"
PROVISIONER_NAME = "example-admin"

CLEANUP_SCRIPT = (
    "rm -rf /etc/step-ca-example; "
    'if getent passwd reemote-step-ca >/dev/null 2>&1; then '
    'userdel reemote-step-ca || exit $?; fi; '
    'if getent group reemote-step-ca >/dev/null 2>&1; then '
    'groupdel reemote-step-ca || exit $?; fi'
)
CLEANUP_COMMAND = f"sh -c {shlex.quote(CLEANUP_SCRIPT)}"

# The escalation tool per OS family: stock Alpine ships no sudo, only
# passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prepare a custom CA tree and initialize it once, then repeat."""
    become = privilege_kwargs(host.family)
    yield op(
        step_ca.ensure_user,
        name="Ensure the custom CA account",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )
    yield op(
        files.install,
        name="Stage the custom demo password file",
        content=DEMO_PASSWORD,
        dest=PASSWORD_FILE,
        mode="0400",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )
    yield op(
        step_ca.ensure_directories,
        name="Reconcile the custom CA directories",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        config_dir=f"{CUSTOM_ROOT}/config",
        secrets_dir=SECRETS_DIR,
        data_dir=DATA_DIR,
        password_file=PASSWORD_FILE,
        **become,
    )
    yield op(
        step_ca.initialize_ca,
        name="Initialize the custom CA once",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name=PROVISIONER_NAME,
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        deployment_type="standalone",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )
    yield op(
        step_ca.initialize_ca,
        name="Re-run initialization (no overwrite)",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name=PROVISIONER_NAME,
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        deployment_type="standalone",
        user=CUSTOM_USER,
        group=CUSTOM_GROUP,
        **become,
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Remove the example CA tree and account on every host, elevated."""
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
            print("\n== Restore pass (remove the example CA) ==")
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
