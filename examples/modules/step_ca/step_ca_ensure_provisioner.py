# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure ACME, JWK, OIDC, SCEP and X5C provisioners exist in a CA.

The inventory file is named by ``--inventory`` (e.g. ``inventory.json``) and
validated up front with ``validate_inventory``. This example assumes the
Smallstep binaries are already provisioned on the hosts: run the standalone
``provision_step_ca.py --inventory inventory.json --present True`` first. It
does not provision them and only imports utility functions from that script.

``step_ca.ensure_provisioner`` reads ``ca.json`` and adds the named provisioner
only when absent. An existing name with a different type raises
``OperationError`` -- never an overwrite -- and a missing configuration raises
``OperationError`` as well; argument mistakes raise ``ValueError``. OIDC client
secrets are intentionally not accepted because they would leak through argv and
logs. Because the operation's prepare-phase read needs an initialized CA, the
example first bootstraps a disposable CA in a separate deploy: ensure the
default ``step`` account, stage a throwaway demo password file (mode ``0400``,
``step:step``) with ``files.install``, reconcile the default directories and
initialize the CA on the unprivileged loopback address ``localhost:9000`` with
the initial ``admin`` JWK provisioner. The demo password is a non-secret
throwaway value that is never printed and is removed with the tree; a real
deployment supplies the password file from a secret manager.

The main deploy then exercises every provisioner type and its options, and a
second read-only plan afterwards confirms each one is now a no-op:

* ACME -- a default ``acme`` provisioner, and a second one with
  ``challenge="http-01"``, ``force_cn=True`` and ``require_eab=True``;
* JWK -- ``create=True`` with the staged ``password_file``;
* OIDC -- ``client_id``, ``configuration_endpoint`` (the CLI fetches the
  discovery document to validate it; a well-known public provider is used) and
  non-empty ``admins``, ``domains`` and ``groups`` tuples;
* SCEP -- a provisioner with no inline challenge (secrets are rejected);
* X5C -- rooted at the CA's generated ``root_ca.crt``.

Two read-only probes then confirm the host-state taxonomy: requesting the
existing ``admin`` name as ACME raises the collision ``OperationError``, and
requesting a provisioner against a missing configuration path raises the
uninitialized-CA ``OperationError``.

``--check`` is read-only: it probes the bootstrap setup with a dry plan and,
only when every host already carries it, prints the scoped provisioner plan;
otherwise it reports the hosts where the setup is absent and returns without
creating or removing anything. A normal run prints the dry-run plan followed by
the real apply log and is self-restoring: its ``finally`` pass removes the
example CA tree and account with an elevated ``Shell`` action after a real
apply, never under ``--check``.

Run it with::

    uv run python examples/modules/step_ca/step_ca_ensure_provisioner.py --inventory inventory.json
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
    OperationError,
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
PASSWORD_FILE = f"{SECRETS_DIR}/password.txt"
ROOT_CERT = f"{STEP_ROOT}/certs/root_ca.crt"
MISSING_CONFIG_PATH = "/etc/step-ca-uninitialized/config/ca.json"
CA_NAME = "Reemote Provisioner Example CA"
CA_DNS = ("localhost", "ca.example.com")
CA_ADDRESS = "localhost:9000"
CA_URL = "https://localhost:9000"
ADMIN_PROVISIONER = "admin"
OIDC_CLIENT_ID = "reemote-example-client"
OIDC_CONFIGURATION_ENDPOINT = (
    "https://accounts.google.com/.well-known/openid-configuration"
)
OIDC_ADMINS = ("admin@example.com",)
OIDC_DOMAINS = ("example.com",)
OIDC_GROUPS = ("example-group",)

CLEANUP_SCRIPT = (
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


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the disposable CA the provisioner operations read."""
    become = privilege_kwargs(host.family)
    yield op(
        step_ca.ensure_user,
        name="Ensure the step account",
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
        **become,
    )
    yield op(
        step_ca.ensure_directories,
        name="Reconcile the CA directories",
        password_file=PASSWORD_FILE,
        **become,
    )
    yield op(
        step_ca.initialize_ca,
        name="Initialize the disposable CA",
        ca_name=CA_NAME,
        dns_names=CA_DNS,
        address=CA_ADDRESS,
        provisioner_name=ADMIN_PROVISIONER,
        password_file=PASSWORD_FILE,
        config_path=CONFIG_PATH,
        deployment_type="standalone",
        **become,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure every provisioner type with its options."""
    become = privilege_kwargs(host.family)
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the default ACME provisioner",
        provisioner_name="acme",
        provisioner_type="ACME",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        **become,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the EAB ACME provisioner",
        provisioner_name="acme-eab",
        provisioner_type="ACME",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        challenge="http-01",
        force_cn=True,
        require_eab=True,
        **become,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the JWK provisioner",
        provisioner_name="ci-jwk",
        provisioner_type="JWK",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        create=True,
        password_file=PASSWORD_FILE,
        **become,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the OIDC provisioner",
        provisioner_name="oidc",
        provisioner_type="OIDC",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        client_id=OIDC_CLIENT_ID,
        configuration_endpoint=OIDC_CONFIGURATION_ENDPOINT,
        admins=OIDC_ADMINS,
        domains=OIDC_DOMAINS,
        groups=OIDC_GROUPS,
        **become,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the SCEP provisioner",
        provisioner_name="scep",
        provisioner_type="SCEP",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        **become,
    )
    yield op(
        step_ca.ensure_provisioner,
        name="Ensure the X5C provisioner",
        provisioner_name="x5c",
        provisioner_type="X5C",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        x5c_roots=ROOT_CERT,
        **become,
    )


def collision_probe(host: Host) -> Generator[OperationRequest]:
    """Request the existing admin name as ACME; prepare raises OperationError."""
    yield op(
        step_ca.ensure_provisioner,
        name="Request the admin name with a different type",
        provisioner_name=ADMIN_PROVISIONER,
        provisioner_type="ACME",
        ca_config=CONFIG_PATH,
        ca_url=CA_URL,
        **privilege_kwargs(host.family),
    )


def missing_config_probe(host: Host) -> Generator[OperationRequest]:
    """Request a provisioner against an absent ca.json; prepare raises."""
    yield op(
        step_ca.ensure_provisioner,
        name="Request a provisioner on an uninitialized CA",
        provisioner_name="orphan",
        provisioner_type="ACME",
        ca_config=MISSING_CONFIG_PATH,
        ca_url=CA_URL,
        **privilege_kwargs(host.family),
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Remove the example CA tree and delete the step account, elevated."""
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

        if args.check:
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample setup (disposable CA) is absent on "
                    + ", ".join(missing)
                    + "; skipping the provisioner plan (run without --check to create it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            print("\n== Bootstrapping the example CA ==")
            await run(inventory, bootstrap)

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            _, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))

            repeat_plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Repeat plan (prepare phase, --dry) ==")
            print(format_plan(repeat_plans))

            print("\n== Expected host-state errors (read-only probes) ==")
            for label, probe in (
                ("type collision", collision_probe),
                ("uninitialized CA", missing_config_probe),
            ):
                try:
                    await run(inventory, probe, dry=True)
                except OperationError as exc:
                    print(f"{label}: rejected as expected: {exc}")
                else:
                    raise OperationError(f"{label}: expected an OperationError")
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
    except (
        CommandError,
        HostConnectionError,
        OperationError,
        PrivilegeError,
        ValueError,
    ) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
