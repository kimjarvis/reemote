# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: render wg-quick configuration with ``wireguard.configure_interface``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot whether ``/etc/wireguard/wg0.conf``, ``/etc/wireguard/wg0.key`` and
   ``/etc/wireguard`` already exist, using an elevated probe because the
   directory is root-owned.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

All three reemote families are covered: Ubuntu, RedHat and Alpine. Every
request elevates with the family's tool -- ``sudo`` on Ubuntu and RedHat and
passwordless ``doas`` on Alpine. The desired configuration contains an address,
listen port, MTU and one peer. Replace ``PEER_PUBLIC_KEY``, the peer endpoint
and the allowed IPs with values for your own tunnel before applying the example.

The operation compares a secret-free template with the root-owned file and
checks its key against the target's key file. An unprivileged SCP transfer
spools only the template under ``/tmp``; the elevated installer inserts the
actual base64 private key on the target and atomically publishes ``root:root``
mode ``0600`` configuration. Missing or invalid keys fail without replacing the
old configuration. Private keys never appear in uploads, plans or logs. The
example ensures the keypair first and then writes the configuration.

The script is self-restoring. Before applying, it backs up any pre-existing
``wg0.conf`` to a hidden file beside it, and its ``finally`` pass restores that
backup or removes the configuration the example created. It also removes the
key and directory only when they were originally absent. An existing key's
metadata reconciliation is security convergence and is deliberately not
reverted. The restore pass runs only after a real apply, never under
``--check``.

This example assumes WireGuard is already provisioned on the hosts: run the
standalone ``provision_wireguard.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
such as ``inventory_parser`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/wireguard/wireguard_configure.py --inventory inventory.json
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
    WireguardPeerConfig,
    format_log,
    format_plan,
    gather_action,
    op,
    run,
    validate_inventory,
    wireguard,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_wireguard`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_wireguard import SUPPORTED_FAMILIES, inventory_parser, privilege_kwargs

# A syntactically valid placeholder: replace it with the peer's real public key.
PEER_PUBLIC_KEY = "AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA="
PEER = WireguardPeerConfig(
    public_key=PEER_PUBLIC_KEY,
    allowed_ips=("10.0.0.2/32",),
    endpoint="203.0.113.10:51820",
    persistent_keepalive=25,
)

CONFIG_PATH = "/etc/wireguard/wg0.conf"
KEY_PATH = "/etc/wireguard/wg0.key"
KEY_DIR = "/etc/wireguard"
# Hidden backup beside the config; never ends in .conf and never carries the
# private key (which configure_interface inserts on the target).
CONFIG_BACKUP = "/etc/wireguard/.wg0.reemote-example-backup"

# Elevated probe/backup/restore/remove snippets, each wrapped in an explicit
# ``sh -c`` because elevated sudo/doas execute their command directly.
_PROBE_SCRIPT = (
    f"if [ -e {CONFIG_PATH} ]; then printf 'config\\n'; fi; "
    f"if [ -e {KEY_PATH} ]; then printf 'key\\n'; fi; "
    f"if [ -d {KEY_DIR} ]; then printf 'dir\\n'; fi; true"
)
_PROBE_COMMAND = f"sh -c {shlex.quote(_PROBE_SCRIPT)}"
_BACKUP_COMMAND = f"sh -c {shlex.quote(f'cp -p -- {CONFIG_PATH} {CONFIG_BACKUP}')}"
_RESTORE_BACKUP_SCRIPT = (
    f"if [ -e {CONFIG_BACKUP} ]; then "
    f"cp -p -- {CONFIG_BACKUP} {CONFIG_PATH} && rm -f -- {CONFIG_BACKUP}; fi"
)
_RESTORE_BACKUP_COMMAND = f"sh -c {shlex.quote(_RESTORE_BACKUP_SCRIPT)}"
_REMOVE_KEY_COMMAND = f"sh -c {shlex.quote(f'rm -f -- {KEY_PATH}')}"
_REMOVE_DIR_COMMAND = f"sh -c {shlex.quote(f'rmdir -- {KEY_DIR} 2>/dev/null || true')}"

# Each host's pre-demo artifact state, captured before the dry plan. The
# restore deploy reads only these static snapshots so its phases agree; offline
# they are empty and the restore builds nothing.
ORIGINAL_CONFIG: dict[str, bool] = {}
ORIGINAL_KEY: dict[str, bool] = {}
ORIGINAL_DIR: dict[str, bool] = {}


async def _elevated_shell(
    entries: list[dict[str, Any]], command: str
) -> dict[str, Any]:
    """Fan one ``Shell`` command out over entries, elevating per family."""
    results: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            results.update(
                await gather_action(
                    hosts,
                    Shell,
                    command=command,
                    **privilege_kwargs(family),
                )
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
    return results


def _raise_on_failure(results: dict[str, Any], command: str) -> None:
    """Raise ``CommandError`` naming the first host whose command failed."""
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


def _parse_probe(output: str) -> tuple[bool, bool, bool]:
    """Parse the probe's ``config``, ``key`` and ``dir`` marker lines."""
    config = False
    key = False
    directory = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped == "config":
            config = True
        elif stripped == "key":
            key = True
        elif stripped == "dir":
            directory = True
    return config, key, directory


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the keypair, then render the same wg0 settings on this host.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. Each host's own private key is inserted on the target by the
    elevated installer; only a secret-free template is transferred.
    """
    yield op(
        wireguard.ensure_keypair,
        name="Ensure keypair",
        interface="wg0",
        **privilege_kwargs(host.family),
    )
    yield op(
        wireguard.configure_interface,
        name="Configure wg0",
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(PEER,),
        **privilege_kwargs(host.family),
    )


def remove_config_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove a configuration this example created on this host.

    Yields only for hosts whose snapshot found no pre-existing config; a
    pre-created backup is restored by the elevated shell pass instead.
    """
    if ORIGINAL_CONFIG.get(host.name) is False:
        yield op(
            wireguard.configure_interface,
            name="Remove example-created wg0 configuration",
            interface="wg0",
            present=False,
            **privilege_kwargs(host.family),
        )


async def restore(entries: list[dict[str, Any]]) -> None:
    """Restore pre-existing configs, then remove artifacts this example created.

    Ordered so a restored config is never deleted by the removal pass: first
    copy every backup over ``wg0.conf`` (tolerating an absent backup), then
    remove the config on hosts that originally had none, then remove a created
    key, then a tolerant ``rmdir`` of a created directory.
    """
    backup_entries = [
        entry for entry in entries if ORIGINAL_CONFIG.get(entry["host"]) is True
    ]
    if backup_entries:
        results = await _elevated_shell(backup_entries, _RESTORE_BACKUP_COMMAND)
        _raise_on_failure(results, _RESTORE_BACKUP_COMMAND)
    config_entries = [
        entry for entry in entries if ORIGINAL_CONFIG.get(entry["host"]) is False
    ]
    if config_entries:
        await run(config_entries, remove_config_deploy)
    key_entries = [entry for entry in entries if ORIGINAL_KEY.get(entry["host"]) is False]
    if key_entries:
        results = await _elevated_shell(key_entries, _REMOVE_KEY_COMMAND)
        _raise_on_failure(results, _REMOVE_KEY_COMMAND)
    dir_entries = [entry for entry in entries if ORIGINAL_DIR.get(entry["host"]) is False]
    if dir_entries:
        results = await _elevated_shell(dir_entries, _REMOVE_DIR_COMMAND)
        _raise_on_failure(results, _REMOVE_DIR_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    supported: list[dict[str, Any]] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to configure =="
            )
            return

        # Snapshot config/key/dir before anything changes; elevated because
        # /etc/wireguard is root-owned.
        probe = await _elevated_shell(supported, _PROBE_COMMAND)
        _raise_on_failure(probe, _PROBE_COMMAND)
        for entry in supported:
            name = entry["host"]
            config, key, directory = _parse_probe(probe[name]["stdout"] or "")
            ORIGINAL_CONFIG[name] = config
            ORIGINAL_KEY[name] = key
            ORIGINAL_DIR[name] = directory
        print(
            "\n== Original config/key/directory state "
            "(captured for the restore pass) =="
        )
        print(
            json.dumps(
                {
                    name: {
                        "config": ORIGINAL_CONFIG[name],
                        "key": ORIGINAL_KEY[name],
                        "dir": ORIGINAL_DIR[name],
                    }
                    for name in ORIGINAL_CONFIG
                },
                indent=2,
            )
        )

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(supported, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Back up any pre-existing configuration before the deploy can
            # overwrite it.
            backup_entries = [
                entry
                for entry in supported
                if ORIGINAL_CONFIG.get(entry["host"]) is True
            ]
            if backup_entries:
                results = await _elevated_shell(backup_entries, _BACKUP_COMMAND)
                _raise_on_failure(results, _BACKUP_COMMAND)

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(supported, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore pre-existing configs and remove artifacts this example
            # created, whatever happened above. A restore failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Restore pass (undo the example) ==")
            try:
                await restore(supported)
            except Exception as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
