# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install and start a hardened Smallstep systemd service.

The inventory file is named by ``--inventory`` (e.g. ``inventory.json``) and
validated up front with ``validate_inventory``. This example assumes the
Smallstep binaries are already provisioned on the hosts: run the standalone
``provision_step_ca.py --inventory inventory.json --present True`` first. It
does not provision them and only imports utility functions from that script.

``step_ca.configure_service`` renders a hardened unit -- ``User=step``,
``NoNewPrivileges``, ``PrivateTmp``, ``ProtectSystem=strict``,
``ProtectHome=true``, writable ``ReadWritePaths`` for the database and
certificates, and optional ``AmbientCapabilities=CAP_NET_BIND_SERVICE`` -- and
installs it only when the text on disk differs. A unit change triggers
``daemon-reload`` and a restart in the same ``StepServiceCommand``; an unchanged
repeat reports no change. The example bootstraps a disposable CA on the systemd
families: it ensures the default ``step`` account, stages a throwaway demo
password file (mode ``0400``, ``step:step``) with ``files.install``, reconciles
the default directories and initializes the CA on the unprivileged loopback
address ``localhost:9000``. It then requests the service with
``bind_capability=True`` (install, start, enable) and repeats it as a no-op,
rewrites the unit with ``bind_capability=False`` (install, daemon-reload,
restart) and repeats it, and finally requests ``running=False`` with
``enabled=False`` (stop, disable) and repeats it as a no-op. The demo password
is a non-secret throwaway value that is never printed and is removed with the
tree; a real deployment supplies the password file from a secret manager.

Every request carries ``when=is_systemd_host``: the ``Alpine`` hosts in the
shared inventory boot OpenRC, where ``systemctl`` -- and therefore this unit --
has no manager, so they are planned as skipped instead of failing the apply
with ``systemctl: not found``. Privileged execution therefore uses ``sudo`` on
both families the deploy reaches.

The script prints a dry-run plan followed by the real apply log; ``--check``
stops after the plan and makes no host changes. It is self-restoring: its
``finally`` pass stops and disables the service, removes the unit with a
``daemon-reload``, removes the example CA tree and account with an elevated
``Shell`` action after a real apply, never under ``--check``.

Run it with::

    uv run python examples/modules/step_ca/step_ca_configure_service.py --inventory inventory.json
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
STEP_ROOT = "/etc/step-ca"
CONFIG_PATH = f"{STEP_ROOT}/config/ca.json"
SECRETS_DIR = f"{STEP_ROOT}/secrets"
DATA_DIR = f"{STEP_ROOT}/db"
CERTS_DIR = f"{STEP_ROOT}/certs"
PASSWORD_FILE = f"{SECRETS_DIR}/password.txt"
SERVICE = "step-ca.service"
UNIT_PATH = "/etc/systemd/system/step-ca.service"
CA_NAME = "Reemote Service Example CA"
CA_DNS = ("localhost", "ca.example.com")
CA_ADDRESS = "localhost:9000"
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")

CLEANUP_SCRIPT = (
    "systemctl stop step-ca.service 2>/dev/null || true; "
    "systemctl disable step-ca.service 2>/dev/null || true; "
    "rm -f /etc/systemd/system/step-ca.service; "
    "systemctl daemon-reload 2>/dev/null || true; "
    "rm -rf /etc/step-ca; "
    'if getent passwd step >/dev/null 2>&1; then userdel step || exit $?; fi; '
    'if getent group step >/dev/null 2>&1; then groupdel step || exit $?; fi'
)
CLEANUP_COMMAND = f"sh -c {shlex.quote(CLEANUP_SCRIPT)}"

# The escalation tool per OS family: stock Alpine ships no sudo, only
# passwordless doas.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool."""
    return {BECOME_METHODS.get(family, "sudo"): True}


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose unit is managed by systemd.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, where ``systemctl`` does not exist.
    """
    return host.family in SYSTEMD_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Bootstrap a disposable CA, then exercise the service state machine."""
    become = privilege_kwargs(host.family)
    yield op(
        step_ca.ensure_user,
        name="Ensure the step account",
        when=is_systemd_host,
        **become,
    )
    yield op(
        files.install,
        name="Stage the demo password file",
        content=DEMO_PASSWORD,
        dest=PASSWORD_FILE,
        mode="0400",
        user="step",
        group="step",
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.ensure_directories,
        name="Reconcile the CA directories",
        password_file=PASSWORD_FILE,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.initialize_ca,
        name="Initialize the disposable CA",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name="admin",
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        deployment_type="standalone",
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Configure the service with the bind capability",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        bind_capability=True,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Re-run service configuration (no-op)",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        bind_capability=True,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Rewrite the unit without the bind capability",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        bind_capability=False,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Re-run unit rewrite (no-op)",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=True,
        enabled=True,
        bind_capability=False,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Stop and disable the service",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=False,
        enabled=False,
        bind_capability=False,
        when=is_systemd_host,
        **become,
    )
    yield op(
        step_ca.configure_service,
        name="Re-run stop and disable (no-op)",
        service=SERVICE,
        unit_path=UNIT_PATH,
        config_path=CONFIG_PATH,
        password_file=PASSWORD_FILE,
        data_dir=DATA_DIR,
        certs_dir=CERTS_DIR,
        running=False,
        enabled=False,
        bind_capability=False,
        when=is_systemd_host,
        **become,
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Stop the service, remove its unit and CA tree, and delete the account."""
    for family in SYSTEMD_FAMILIES:
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        method = BECOME_METHODS[family]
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
            print("\n== Restore pass (remove the example service and CA) ==")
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
