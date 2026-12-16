# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: sync peer changes with ``wireguard.sync_peers``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot the hosts' key/config/directory/OpenRC-link state, the peer-sync
   marker and its parent directories, and the service runtime and boot state.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

All three reemote families are covered: Ubuntu, RedHat and Alpine. On Ubuntu
and RedHat the fixture service is managed with ``wireguard.manage_service``;
on Alpine the script layers the ``/etc/init.d/wg-quick.wg0`` symlink and the
``wg-quick.wg0`` OpenRC service. Every request elevates with the family's tool
-- ``sudo`` on Ubuntu and RedHat and passwordless ``doas`` on Alpine.

The deploy builds its own fixture: it ensures a keypair, starts ``wg0`` with
peer A, then rewrites ``wg0.conf`` on disk with peer B while the live interface
still holds peer A. The first ``wireguard.sync_peers`` request then applies
that peer-only drift with ``wg syncconf`` against ``wg-quick strip`` output
without restarting the tunnel, and the identical second request is a no-op
against the fresh per-step fact cache. The endpoints are numeric addresses, so
the operation does not need to compare a hostname against the resolved live
endpoint; it still records its checksum marker after the successful sync. A
dry sync plan is printed before the apply.

Address, listen-port and MTU changes still require a ``wg-quick`` restart;
this operation deliberately handles peer-only drift. Under ``--check`` the
script probes the setup with a dry bootstrap plan: if the key, configuration or
service is absent on any host it reports that and stops, otherwise it prints
the drift plan and stops; it never creates backups or mutates a host.

The script is self-restoring. Before applying, it backs up any pre-existing
``wg0.conf`` and peer-sync marker to hidden files beside them. Its ``finally``
pass converges the service back to its captured state (preserving transient
systemd runtime enablement and a dynamically started OpenRC service), restores
the Alpine link, restores the pre-existing configuration and marker or removes
the example-created ones, re-syncs the live peer table from the restored
configuration when ``wg0`` was originally running with a configuration, and
removes a key, directory or empty marker parent only when they were originally
absent. A host whose ``wg0`` was already running without a ``wg0.conf`` cannot
have its live peer table reconstructed once the example-created configuration
is removed; run the example only on hosts where an active ``wg0`` is backed by
its configuration file or where the interface is inactive. The script never
uninstalls provisioned tools.

This example assumes WireGuard is already provisioned on the hosts: run the
standalone ``provision_wireguard.py --inventory inventory.json --present True``
first (on Alpine that installs ``wireguard-tools`` and
``wireguard-tools-openrc``). This example does not provision it; it only
imports utility functions such as ``inventory_parser`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/wireguard/wireguard_sync_peers.py --inventory inventory.json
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
    OpenrcEnabled,
    OpenrcServices,
    OperationRequest,
    PrivilegeError,
    Shell,
    WireguardPeerConfig,
    WireguardServiceState,
    files,
    format_log,
    format_plan,
    gather_action,
    gather_fact,
    op,
    openrc,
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
PEER_A = WireguardPeerConfig(
    public_key="AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA=",
    allowed_ips=("10.0.0.2/32",),
    endpoint="203.0.113.10:51820",
    persistent_keepalive=25,
)
PEER_B = WireguardPeerConfig(
    public_key="ISIjJCUmJygpKissLS4vMDEyMzQ1Njc4OTo7PD0+P0A=",
    allowed_ips=("10.0.0.3/32",),
    endpoint="203.0.113.20:51820",
    persistent_keepalive=25,
)

CONFIG_PATH = "/etc/wireguard/wg0.conf"
KEY_PATH = "/etc/wireguard/wg0.key"
KEY_DIR = "/etc/wireguard"
SYSTEMD_UNIT = "wg-quick@wg0.service"
# Hidden backups beside the config and marker; never end in .conf.
CONFIG_BACKUP = "/etc/wireguard/.wg0.reemote-example-backup"
MARKER_PATH = "/var/lib/reemote/wireguard/wg0.peer-sha256"
MARKER_BACKUP = "/var/lib/reemote/wireguard/.wg0.peer-sha256.reemote-example-backup"
MARKER_DIR = "/var/lib/reemote/wireguard"
MARKER_PARENT = "/var/lib/reemote"
# The OpenRC service name for wg0 and its per-interface init-script symlink.
ALPINE_SERVICE = "wg-quick.wg0"
ALPINE_LINK_PATH = "/etc/init.d/wg-quick.wg0"
ALPINE_LINK_TARGET = "/etc/init.d/wg-quick"

# Elevated probe/backup/restore/remove snippets, each wrapped in an explicit
# ``sh -c`` because elevated sudo/doas execute their command directly.
_PROBE_SCRIPT = (
    f"if [ -e {CONFIG_PATH} ]; then printf 'config\\n'; fi; "
    f"if [ -e {KEY_PATH} ]; then printf 'key\\n'; fi; "
    f"if [ -d {KEY_DIR} ]; then printf 'dir\\n'; fi; "
    f"if [ -L {ALPINE_LINK_PATH} ]; then "
    f"printf 'link=%s\\n' \"$(readlink -- {ALPINE_LINK_PATH} 2>/dev/null || true)\"; fi; "
    f"if [ -e {MARKER_PATH} ]; then printf 'marker\\n'; fi; "
    f"if [ -d {MARKER_DIR} ]; then printf 'marker_dir\\n'; fi; "
    f"if [ -d {MARKER_PARENT} ]; then printf 'marker_parent\\n'; fi; "
    "if command -v rc-service >/dev/null 2>&1; then "
    f"out=$(rc-service {ALPINE_SERVICE} status 2>/dev/null || true); "
    "case \"$out\" in *'status: started'*) printf 'service_running\\n';; esac; fi; "
    "true"
)
_PROBE_COMMAND = f"sh -c {shlex.quote(_PROBE_SCRIPT)}"
_CONFIG_BACKUP_COMMAND = f"sh -c {shlex.quote(f'cp -p -- {CONFIG_PATH} {CONFIG_BACKUP}')}"
_RESTORE_CONFIG_SCRIPT = (
    f"if [ -e {CONFIG_BACKUP} ]; then "
    f"cp -p -- {CONFIG_BACKUP} {CONFIG_PATH} && rm -f -- {CONFIG_BACKUP}; fi"
)
_RESTORE_CONFIG_COMMAND = f"sh -c {shlex.quote(_RESTORE_CONFIG_SCRIPT)}"
_MARKER_BACKUP_COMMAND = f"sh -c {shlex.quote(f'cp -p -- {MARKER_PATH} {MARKER_BACKUP}')}"
_RESTORE_MARKER_SCRIPT = (
    f"if [ -e {MARKER_BACKUP} ]; then "
    f"cp -p -- {MARKER_BACKUP} {MARKER_PATH} && rm -f -- {MARKER_BACKUP}; fi"
)
_RESTORE_MARKER_COMMAND = f"sh -c {shlex.quote(_RESTORE_MARKER_SCRIPT)}"
_RUNTIME_ENABLE_COMMAND = f"sh -c {shlex.quote(f'systemctl disable {SYSTEMD_UNIT} >/dev/null 2>&1 || true; systemctl enable --runtime {SYSTEMD_UNIT}')}"
_REMOVE_MARKER_COMMAND = f"sh -c {shlex.quote(f'rm -f -- {MARKER_PATH}')}"
_REMOVE_MARKER_DIR_COMMAND = f"sh -c {shlex.quote(f'rmdir -- {MARKER_DIR} 2>/dev/null || true')}"
_REMOVE_MARKER_PARENT_COMMAND = (
    f"sh -c {shlex.quote(f'rmdir -- {MARKER_PARENT} 2>/dev/null || true')}"
)
_REMOVE_KEY_COMMAND = f"sh -c {shlex.quote(f'rm -f -- {KEY_PATH}')}"
_REMOVE_DIR_COMMAND = f"sh -c {shlex.quote(f'rmdir -- {KEY_DIR} 2>/dev/null || true')}"

# Each host's pre-demo artifact, marker and service state, captured before the
# dry plan. The restore deploys read only these static snapshots so their
# phases agree; offline they are empty and only unconditional requests are
# built.
ORIGINAL_CONFIG: dict[str, bool] = {}
ORIGINAL_KEY: dict[str, bool] = {}
ORIGINAL_DIR: dict[str, bool] = {}
ORIGINAL_LINK: dict[str, str | None] = {}
ORIGINAL_MARKER: dict[str, bool] = {}
ORIGINAL_MARKER_DIR: dict[str, bool] = {}
ORIGINAL_MARKER_PARENT: dict[str, bool] = {}
ORIGINAL_RUNNING: dict[str, bool] = {}
ORIGINAL_ENABLED: dict[str, bool] = {}
ORIGINAL_ENABLEMENT: dict[str, str] = {}


async def _gather_plain(
    entries: list[dict[str, Any]],
    fact: Any,
    *,
    interface: str | None = None,
    runlevel: str | None = None,
) -> dict[str, Any]:
    """Gather one unprivileged fact on fresh hosts, closed in ``finally``."""
    if not entries:
        return {}
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        if interface is not None:
            return await gather_fact(hosts, fact, interface=interface)
        if runlevel is not None:
            return await gather_fact(hosts, fact, runlevel=runlevel)
        return await gather_fact(hosts, fact)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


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


def _parse_probe(
    output: str,
) -> tuple[bool, bool, bool, str | None, bool, bool, bool, bool]:
    """Parse config/key/dir/link/marker directories and OpenRC status markers."""
    config = False
    key = False
    directory = False
    link: str | None = None
    marker = False
    marker_dir = False
    marker_parent = False
    service_running = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped == "config":
            config = True
        elif stripped == "key":
            key = True
        elif stripped == "dir":
            directory = True
        elif stripped.startswith("link="):
            link = stripped.removeprefix("link=")
        elif stripped == "marker":
            marker = True
        elif stripped == "marker_dir":
            marker_dir = True
        elif stripped == "marker_parent":
            marker_parent = True
        elif stripped == "service_running":
            service_running = True
    return (
        config,
        key,
        directory,
        link,
        marker,
        marker_dir,
        marker_parent,
        service_running,
    )


def bootstrap_deploy(host: Host) -> Generator[OperationRequest]:
    """Create the key/config/service fixture with peer A running on wg0."""
    yield op(
        wireguard.ensure_keypair,
        name="Ensure wg0 keypair",
        interface="wg0",
        **privilege_kwargs(host.family),
    )
    yield op(
        wireguard.configure_interface,
        name="Configure wg0 with peer A",
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(PEER_A,),
        **privilege_kwargs(host.family),
    )
    if host.family == "Alpine":
        yield op(
            files.link,
            name="Expose wg-quick as an OpenRC service",
            path=ALPINE_LINK_PATH,
            target=ALPINE_LINK_TARGET,
            **privilege_kwargs(host.family),
        )
        yield op(
            openrc.service,
            name="Start and enable wg-quick.wg0",
            service=ALPINE_SERVICE,
            running=True,
            enabled=True,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            wireguard.manage_service,
            name="Start and enable wg0",
            interface="wg0",
            running=True,
            enabled=True,
            **privilege_kwargs(host.family),
        )


def drift_deploy(host: Host) -> Generator[OperationRequest]:
    """Write peer B to wg0.conf without restarting the live interface."""
    yield op(
        wireguard.configure_interface,
        name="Write peer B to wg0.conf (live interface still has peer A)",
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(PEER_B,),
        **privilege_kwargs(host.family),
    )


def sync_deploy(host: Host) -> Generator[OperationRequest]:
    """Sync peer-only drift, then repeat the same request as a no-op."""
    yield op(
        wireguard.sync_peers,
        name="Sync wg0 peers",
        interface="wg0",
        **privilege_kwargs(host.family),
    )
    yield op(
        wireguard.sync_peers,
        name="Re-run peer sync (no-op)",
        interface="wg0",
        **privilege_kwargs(host.family),
    )


def restore_service_deploy(host: Host) -> Generator[OperationRequest]:
    """Converge the service back to its captured runtime and boot state."""
    running = ORIGINAL_RUNNING.get(host.name, False)
    enabled = ORIGINAL_ENABLED.get(host.name, False)
    enablement = ORIGINAL_ENABLEMENT.get(host.name, "")
    if host.family == "Alpine":
        yield op(
            openrc.service,
            name="Restore wg-quick.wg0 service state",
            service=ALPINE_SERVICE,
            running=running,
            enabled=enabled,
            **privilege_kwargs(host.family),
        )
    elif enablement == "enabled-runtime":
        # ``manage_service`` only knows persistent enablement, so first drop
        # any persistent enablement the demo added and then restore the
        # transient runtime enablement with its own systemctl call.
        yield op(
            wireguard.manage_service,
            name="Restore wg0 service runtime state",
            interface="wg0",
            running=running,
            enabled=False,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            wireguard.manage_service,
            name="Restore wg0 service state",
            interface="wg0",
            running=running,
            enabled=enabled,
            **privilege_kwargs(host.family),
        )


def restore_link_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore the Alpine init-script symlink, or remove the example's link."""
    if host.family != "Alpine":
        return
    original_link = ORIGINAL_LINK.get(host.name)
    if original_link is None:
        yield op(
            files.link,
            name="Remove the example OpenRC service link",
            path=ALPINE_LINK_PATH,
            present=False,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            files.link,
            name="Restore the original OpenRC service link",
            path=ALPINE_LINK_PATH,
            target=original_link,
            **privilege_kwargs(host.family),
        )


def remove_config_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove a configuration this example created on this host."""
    if ORIGINAL_CONFIG.get(host.name) is False:
        yield op(
            wireguard.configure_interface,
            name="Remove example-created wg0 configuration",
            interface="wg0",
            present=False,
            **privilege_kwargs(host.family),
        )


def restore_live_peers_deploy(host: Host) -> Generator[OperationRequest]:
    """Re-sync live peers to the restored pre-existing configuration."""
    if (
        ORIGINAL_RUNNING.get(host.name) is True
        and ORIGINAL_CONFIG.get(host.name) is True
    ):
        yield op(
            wireguard.sync_peers,
            name="Restore live wg0 peers from the original configuration",
            interface="wg0",
            **privilege_kwargs(host.family),
        )


async def restore(
    supported: list[dict[str, Any]], alpine_entries: list[dict[str, Any]]
) -> None:
    """Undo the example's changes in dependency order.

    The service is converged first so one the example started stops before its
    config/link disappear, then the Alpine link, pre-existing configs are
    restored or example-created ones removed, a restored configuration is
    re-synced into a live interface that was already running, pre-existing
    markers are restored or example-created ones removed, and finally
    directories and a key that did not exist beforehand are removed.
    """
    await run(supported, restore_service_deploy)
    runtime_entries = [
        entry
        for entry in supported
        if ORIGINAL_ENABLEMENT.get(entry["host"]) == "enabled-runtime"
    ]
    if runtime_entries:
        results = await _elevated_shell(runtime_entries, _RUNTIME_ENABLE_COMMAND)
        _raise_on_failure(results, _RUNTIME_ENABLE_COMMAND)
    if alpine_entries:
        await run(alpine_entries, restore_link_deploy)
    config_backup_entries = [
        entry for entry in supported if ORIGINAL_CONFIG.get(entry["host"]) is True
    ]
    if config_backup_entries:
        results = await _elevated_shell(config_backup_entries, _RESTORE_CONFIG_COMMAND)
        _raise_on_failure(results, _RESTORE_CONFIG_COMMAND)
    config_entries = [
        entry for entry in supported if ORIGINAL_CONFIG.get(entry["host"]) is False
    ]
    if config_entries:
        await run(config_entries, remove_config_deploy)
    live_entries = [
        entry
        for entry in supported
        if ORIGINAL_RUNNING.get(entry["host"]) is True
        and ORIGINAL_CONFIG.get(entry["host"]) is True
    ]
    if live_entries:
        await run(live_entries, restore_live_peers_deploy)
    marker_backup_entries = [
        entry for entry in supported if ORIGINAL_MARKER.get(entry["host"]) is True
    ]
    if marker_backup_entries:
        results = await _elevated_shell(marker_backup_entries, _RESTORE_MARKER_COMMAND)
        _raise_on_failure(results, _RESTORE_MARKER_COMMAND)
    marker_entries = [
        entry for entry in supported if ORIGINAL_MARKER.get(entry["host"]) is False
    ]
    if marker_entries:
        results = await _elevated_shell(marker_entries, _REMOVE_MARKER_COMMAND)
        _raise_on_failure(results, _REMOVE_MARKER_COMMAND)
    marker_dir_entries = [
        entry
        for entry in supported
        if ORIGINAL_MARKER_DIR.get(entry["host"]) is False
    ]
    if marker_dir_entries:
        results = await _elevated_shell(marker_dir_entries, _REMOVE_MARKER_DIR_COMMAND)
        _raise_on_failure(results, _REMOVE_MARKER_DIR_COMMAND)
    marker_parent_entries = [
        entry
        for entry in supported
        if ORIGINAL_MARKER_PARENT.get(entry["host"]) is False
    ]
    if marker_parent_entries:
        results = await _elevated_shell(
            marker_parent_entries, _REMOVE_MARKER_PARENT_COMMAND
        )
        _raise_on_failure(results, _REMOVE_MARKER_PARENT_COMMAND)
    key_entries = [entry for entry in supported if ORIGINAL_KEY.get(entry["host"]) is False]
    if key_entries:
        results = await _elevated_shell(key_entries, _REMOVE_KEY_COMMAND)
        _raise_on_failure(results, _REMOVE_KEY_COMMAND)
    dir_entries = [
        entry for entry in supported if ORIGINAL_DIR.get(entry["host"]) is False
    ]
    if dir_entries:
        results = await _elevated_shell(dir_entries, _REMOVE_DIR_COMMAND)
        _raise_on_failure(results, _REMOVE_DIR_COMMAND)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    supported: list[dict[str, Any]] = []
    alpine_entries: list[dict[str, Any]] = []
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
                "nothing to sync =="
            )
            return

        # Snapshot artifacts, marker and service state before anything changes.
        probe = await _elevated_shell(supported, _PROBE_COMMAND)
        _raise_on_failure(probe, _PROBE_COMMAND)
        running_probe: dict[str, bool] = {}
        for entry in supported:
            name = entry["host"]
            (
                config,
                key,
                directory,
                link,
                marker,
                marker_dir,
                marker_parent,
                service_running,
            ) = _parse_probe(probe[name]["stdout"] or "")
            ORIGINAL_CONFIG[name] = config
            ORIGINAL_KEY[name] = key
            ORIGINAL_DIR[name] = directory
            ORIGINAL_LINK[name] = link
            ORIGINAL_MARKER[name] = marker
            ORIGINAL_MARKER_DIR[name] = marker_dir
            ORIGINAL_MARKER_PARENT[name] = marker_parent
            running_probe[name] = service_running

        systemd_entries = [
            entry
            for entry in supported
            if entry.get("family") in ("Ubuntu", "RedHat")
        ]
        alpine_entries = [
            entry for entry in supported if entry.get("family") == "Alpine"
        ]
        if systemd_entries:
            states = await _gather_plain(
                systemd_entries, WireguardServiceState, interface="wg0"
            )
            for entry in systemd_entries:
                name = entry["host"]
                state = states[name]
                ORIGINAL_RUNNING[name] = bool(state.get("active"))
                ORIGINAL_ENABLED[name] = bool(state.get("enabled"))
                ORIGINAL_ENABLEMENT[name] = str(state.get("enablement", ""))
        if alpine_entries:
            raw_services = await _gather_plain(
                alpine_entries, OpenrcServices, runlevel="default"
            )
            enabled_services = await _gather_plain(
                alpine_entries, OpenrcEnabled, runlevel="default"
            )
            for entry in alpine_entries:
                name = entry["host"]
                raw = raw_services.get(name, {}).get(ALPINE_SERVICE)
                if raw is None:
                    # A dynamically started service need not be assigned to the
                    # default runlevel, so fall back to its direct status.
                    ORIGINAL_RUNNING[name] = running_probe.get(name, False)
                else:
                    ORIGINAL_RUNNING[name] = raw == "started"
                ORIGINAL_ENABLED[name] = bool(
                    enabled_services.get(name, {}).get(ALPINE_SERVICE, False)
                )

        print(
            "\n== Original service, artifact and marker state "
            "(captured for the restore pass) =="
        )
        print(
            json.dumps(
                {
                    name: {
                        "running": ORIGINAL_RUNNING.get(name, False),
                        "enabled": ORIGINAL_ENABLED.get(name, False),
                        "enablement": ORIGINAL_ENABLEMENT.get(name, ""),
                        "config": ORIGINAL_CONFIG.get(name),
                        "key": ORIGINAL_KEY.get(name),
                        "dir": ORIGINAL_DIR.get(name),
                        "link": ORIGINAL_LINK.get(name),
                        "marker": ORIGINAL_MARKER.get(name),
                        "marker_dir": ORIGINAL_MARKER_DIR.get(name),
                        "marker_parent": ORIGINAL_MARKER_PARENT.get(name),
                    }
                    for name in ORIGINAL_CONFIG
                },
                indent=2,
            )
        )

        if args.check:
            # Read-only preview: probe the example setup with a dry bootstrap
            # plan, never creating backups or mutating a host. A drift/sync
            # plan is only meaningful once the fixture exists.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(
                supported, bootstrap_deploy, dry=True
            )
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample setup (key, configuration or service) is absent on "
                    + ", ".join(missing)
                    + "; skipping the drift and sync plans "
                    "(run without --check to create it)."
                )
                return
            drift_plans, _, _hosts = await run(supported, drift_deploy, dry=True)
            print("\n== Drift plan (prepare phase, --dry) ==")
            print(format_plan(drift_plans))
            print("\n== Check stopped after the drift plan (no host changes) ==")
            return

        ok = False
        try:
            # Back up any pre-existing configuration and peer-sync marker
            # before the deploy can overwrite them.
            config_backup_entries = [
                entry
                for entry in supported
                if ORIGINAL_CONFIG.get(entry["host"]) is True
            ]
            if config_backup_entries:
                results = await _elevated_shell(
                    config_backup_entries, _CONFIG_BACKUP_COMMAND
                )
                _raise_on_failure(results, _CONFIG_BACKUP_COMMAND)
            marker_backup_entries = [
                entry
                for entry in supported
                if ORIGINAL_MARKER.get(entry["host"]) is True
            ]
            if marker_backup_entries:
                results = await _elevated_shell(
                    marker_backup_entries, _MARKER_BACKUP_COMMAND
                )
                _raise_on_failure(results, _MARKER_BACKUP_COMMAND)

            # 1. Build the fixture: key, config with peer A, service running.
            plans, report, _hosts = await run(supported, bootstrap_deploy)
            print("\n== Run log (bootstrap apply phase) ==")
            assert report is not None
            print(format_log(report))

            # 2. Write peer B to config without restarting the live interface.
            plans, report, _hosts = await run(supported, drift_deploy)
            print("\n== Run log (drift apply phase) ==")
            assert report is not None
            print(format_log(report))

            # 3. Preview the peer sync, then apply it twice: the second request
            #    is a no-op once the first synced the live peers.
            plans, _, _hosts = await run(supported, sync_deploy, dry=True)
            print("\n== Sync plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            plans, report, _hosts = await run(supported, sync_deploy)
            print("\n== Run log (sync apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Hand the hosts back as captured, whatever happened above. A
            # restore failure must not replace the deploy's own error: print it
            # and exit non-zero only when the deploy itself succeeded.
            print("\n== Restore pass (undo the example) ==")
            try:
                await restore(supported, alpine_entries)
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
