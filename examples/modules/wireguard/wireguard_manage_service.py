# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage the wg0 service on real Ubuntu, RedHat and Alpine hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a real SSH transport:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Snapshot the hosts' key/config/directory/OpenRC-link state and their current
   service runtime and boot state before anything changes.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

On Ubuntu and RedHat the deploy starts and enables ``wg-quick@wg0.service``
with ``wireguard.manage_service``, which reads the unit's active and enabled
state and yields only the commands needed to reach the request. A second
dry-plan and apply pass then calls ``manage_service(restarted=True)`` on the
active unit to exercise the restart branch. On Alpine the
module's systemd-only ``manage_service`` operation is not used; the script
layers reemote's ``openrc`` and ``files`` operations instead: it ensures the
``/etc/init.d/wg-quick.wg0`` symlink to ``/etc/init.d/wg-quick`` (installed by
the provisioner's ``wireguard-tools-openrc`` package) and manages
``wg-quick.wg0`` in the ``default`` runlevel with ``openrc.service``. Every
request elevates with the family's tool -- ``sudo`` on Ubuntu and RedHat and
passwordless ``doas`` on Alpine.

The deploy ensures the keypair and writes a minimal ``wg0.conf`` fixture so the
service has an interface to start. The script is self-restoring. Before
applying, it backs up any pre-existing ``wg0.conf`` to a hidden file beside it
using a temporary file and atomic rename, so an interrupted copy cannot leave
a partial backup. A leftover backup or temporary backup file from an
interrupted run stops the script before it makes any changes rather than being
overwritten. Its ``finally``
pass converges the service back to its captured runtime and
boot state (including transient ``enabled-runtime`` systemd enablement and a
dynamically started, not-yet-enabled Alpine service), restores the Alpine link
(or removes it when the example created it), restores the pre-existing
configuration or removes the example-created one, and removes a key and
directory only when they were originally absent. On Ubuntu and RedHat, when
the service was originally active with a pre-existing configuration, the
restore pass restarts it after copying the backup back so the kernel reloads
the original configuration without changing boot enablement. Backup restore
and reload are isolated per host, so one host's command, transport or
escalation failure does not skip another host's reload or later cleanup. A
missing or empty backup is reported as a restore failure rather than silently
leaving the configuration in place or triggering a reload. A host that was
already active without a ``wg0.conf`` skips the restart demonstration so its
live interface is untouched. Each restore stage is attempted independently and
failures are aggregated after the pass, so one failed step does not skip later
cleanup. The restore pass runs only after a real apply, never under ``--check``.

This example assumes WireGuard is already provisioned on the hosts: run the
standalone ``provision_wireguard.py --inventory inventory.json --present True``
first (on Alpine that installs ``wireguard-tools`` and
``wireguard-tools-openrc``). This example does not provision it; it only
imports utility functions such as ``inventory_parser`` from that script.

Edit the inventory file named by ``--inventory`` (e.g. ``inventory.json``) to
target your own machines before running the example.

Run it with::

    uv run python examples/modules/wireguard/wireguard_manage_service.py --inventory inventory.json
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

CONFIG_PATH = "/etc/wireguard/wg0.conf"
KEY_PATH = "/etc/wireguard/wg0.key"
KEY_DIR = "/etc/wireguard"
SYSTEMD_UNIT = "wg-quick@wg0.service"
# Hidden backup beside the config; never ends in .conf.
CONFIG_BACKUP = "/etc/wireguard/.wg0.reemote-example-backup"
CONFIG_BACKUP_TMP = CONFIG_BACKUP + ".tmp"
# The OpenRC service name for wg0 and the per-interface init-script symlink the
# wg-quick service script derives its CONF from.
ALPINE_SERVICE = "wg-quick.wg0"
ALPINE_LINK_PATH = "/etc/init.d/wg-quick.wg0"
ALPINE_LINK_TARGET = "/etc/init.d/wg-quick"

# Elevated probe/backup/restore/remove snippets, each wrapped in an explicit
# ``sh -c`` because elevated sudo/doas execute their command directly.
_PROBE_SCRIPT = (
    f"if [ -e {CONFIG_PATH} ]; then printf 'config\\n'; fi; "
    f"if [ -e {CONFIG_BACKUP} ] || [ -e {CONFIG_BACKUP_TMP} ]; then "
    "printf 'backup\\n'; fi; "
    f"if [ -e {KEY_PATH} ]; then printf 'key\\n'; fi; "
    f"if [ -d {KEY_DIR} ]; then printf 'dir\\n'; fi; "
    f"if [ -L {ALPINE_LINK_PATH} ]; then "
    f"printf 'link=%s\\n' \"$(readlink -- {ALPINE_LINK_PATH} 2>/dev/null || true)\"; fi; "
    "if command -v rc-service >/dev/null 2>&1; then "
    f"out=$(rc-service {ALPINE_SERVICE} status 2>/dev/null || true); "
    "case \"$out\" in *'status: started'*) printf 'service_running\\n';; esac; fi; "
    "true"
)
_PROBE_COMMAND = f"sh -c {shlex.quote(_PROBE_SCRIPT)}"
_BACKUP_SCRIPT = (
    f"if [ -e {CONFIG_BACKUP} ] || [ -e {CONFIG_BACKUP_TMP} ]; then "
    f"echo 'stale backup exists: {CONFIG_BACKUP} or {CONFIG_BACKUP_TMP}' "
    ">&2; exit 1; fi; "
    f"if [ ! -s {CONFIG_PATH} ]; then "
    f"echo 'configuration missing or empty: {CONFIG_PATH}' >&2; exit 1; fi; "
    f"if cp -p -- {CONFIG_PATH} {CONFIG_BACKUP_TMP} && "
    f"mv -f -- {CONFIG_BACKUP_TMP} {CONFIG_BACKUP}; then :; "
    f"else rm -f -- {CONFIG_BACKUP_TMP}; exit 1; fi"
)
_BACKUP_COMMAND = f"sh -c {shlex.quote(_BACKUP_SCRIPT)}"
_RESTORE_BACKUP_SCRIPT = (
    f"if [ ! -s {CONFIG_BACKUP} ]; then "
    f"echo 'backup missing or empty: {CONFIG_BACKUP}' >&2; exit 1; fi; "
    f"cp -p -- {CONFIG_BACKUP} {CONFIG_PATH} && rm -f -- {CONFIG_BACKUP}"
)
_RESTORE_BACKUP_COMMAND = f"sh -c {shlex.quote(_RESTORE_BACKUP_SCRIPT)}"
_RUNTIME_ENABLE_COMMAND = f"sh -c {shlex.quote(f'systemctl disable {SYSTEMD_UNIT} >/dev/null 2>&1 || true; systemctl enable --runtime {SYSTEMD_UNIT}')}"
_REMOVE_KEY_COMMAND = f"sh -c {shlex.quote(f'rm -f -- {KEY_PATH}')}"
_REMOVE_DIR_COMMAND = f"sh -c {shlex.quote(f'rmdir -- {KEY_DIR} 2>/dev/null || true')}"

# Each host's pre-demo artifact and service state, captured before the dry
# plan. The restore deploys read only these static snapshots so their phases
# agree; offline they are empty and only unconditional requests are built.
ORIGINAL_CONFIG: dict[str, bool] = {}
ORIGINAL_BACKUP: dict[str, bool] = {}
ORIGINAL_KEY: dict[str, bool] = {}
ORIGINAL_DIR: dict[str, bool] = {}
ORIGINAL_LINK: dict[str, str | None] = {}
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


def _parse_probe(output: str) -> tuple[bool, bool, bool, str | None, bool, bool]:
    """Parse config/backup/key/dir/link markers and live OpenRC service status."""
    config = False
    backup = False
    key = False
    directory = False
    link: str | None = None
    service_running = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped == "config":
            config = True
        elif stripped == "backup":
            backup = True
        elif stripped == "key":
            key = True
        elif stripped == "dir":
            directory = True
        elif stripped.startswith("link="):
            link = stripped.removeprefix("link=")
        elif stripped == "service_running":
            service_running = True
    return config, key, directory, link, backup, service_running


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure key/config fixtures, then start and enable wg0 on this host.

    Branches only on the static ``host.family``: Ubuntu and RedHat manage the
    systemd ``wg-quick@wg0.service`` unit with ``wireguard.manage_service``,
    while Alpine layers the ``/etc/init.d/wg-quick.wg0`` symlink and the
    ``wg-quick.wg0`` OpenRC service.
    """
    yield op(
        wireguard.ensure_keypair,
        name="Ensure wg0 keypair",
        interface="wg0",
        **privilege_kwargs(host.family),
    )
    yield op(
        wireguard.configure_interface,
        name="Configure wg0 for the service demo",
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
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


def restart_deploy(host: Host) -> Generator[OperationRequest]:
    """Restart the active systemd wg0 unit with ``restarted=True``.

    Run only for Ubuntu and RedHat hosts after :func:`deploy` has started the
    unit, so ``manage_service`` takes its restart path rather than starting an
    inactive interface.
    """
    yield op(
        wireguard.manage_service,
        name="Restart active wg0",
        interface="wg0",
        restarted=True,
        **privilege_kwargs(host.family),
    )


def reload_restored_deploy(host: Host) -> Generator[OperationRequest]:
    """Restart an active unit to load its restored pre-existing configuration.

    Keeps the unit's boot enablement at its captured value so reloading does not
    re-enable a unit the restore pass disabled.
    """
    originally_enabled = ORIGINAL_ENABLED.get(host.name, False)
    yield op(
        wireguard.manage_service,
        name="Reload restored wg0 configuration",
        interface="wg0",
        restarted=True,
        enabled=originally_enabled,
        **privilege_kwargs(host.family),
    )


def restore_service_deploy(host: Host) -> Generator[OperationRequest]:
    """Converge the service back to its captured runtime and boot state.

    Reads only the pre-demo snapshots: a host whose service was untouched (for
    example already running and enabled) plans no service change, while a
    service this example started or enabled is stopped and disabled again.
    """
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


async def restore(
    supported: list[dict[str, Any]], alpine_entries: list[dict[str, Any]]
) -> None:
    """Undo the example's changes in dependency order, attempting every stage.

    First the service is converged to its captured state so a service the
    example started is stopped before its config/link go away. Then the Alpine
    link is restored, pre-existing configs are copied back and originally active
    Ubuntu/RedHat units are restarted to reload them, example-created configs are
    removed, and a key and directory that did not exist beforehand are removed.
    Each stage is attempted even when an earlier one fails, and backup restore
    and reload are isolated per host so command, transport and escalation
    failures do not stop other hosts. A missing or empty backup fails that
    host's restore instead of being treated as success. Failures are aggregated
    and raised after every stage has run.
    """
    runtime_entries = [
        entry
        for entry in supported
        if ORIGINAL_ENABLEMENT.get(entry["host"]) == "enabled-runtime"
    ]
    backup_entries = [
        entry for entry in supported if ORIGINAL_CONFIG.get(entry["host"]) is True
    ]
    reload_entries = [
        entry
        for entry in backup_entries
        if entry.get("family") in ("Ubuntu", "RedHat")
        and ORIGINAL_RUNNING.get(entry["host"]) is True
    ]
    config_entries = [
        entry for entry in supported if ORIGINAL_CONFIG.get(entry["host"]) is False
    ]
    key_entries = [entry for entry in supported if ORIGINAL_KEY.get(entry["host"]) is False]
    dir_entries = [entry for entry in supported if ORIGINAL_DIR.get(entry["host"]) is False]

    async def restore_service_state() -> None:
        await run(supported, restore_service_deploy)

    async def restore_runtime_enablement() -> None:
        if runtime_entries:
            results = await _elevated_shell(runtime_entries, _RUNTIME_ENABLE_COMMAND)
            _raise_on_failure(results, _RUNTIME_ENABLE_COMMAND)

    async def restore_alpine_link() -> None:
        if alpine_entries:
            await run(alpine_entries, restore_link_deploy)

    async def restore_backup_configs() -> None:
        if not backup_entries:
            return
        stage_failures: list[tuple[str, Exception]] = []
        restored: set[str] = set()
        for entry in backup_entries:
            name = entry["host"]
            try:
                results = await _elevated_shell([entry], _RESTORE_BACKUP_COMMAND)
            except Exception as exc:  # noqa: BLE001 - keep restoring other hosts
                stage_failures.append((name, exc))
                continue
            result = results[name]
            if result["exit_status"] == 0:
                restored.add(name)
            else:
                stage_failures.append(
                    (
                        name,
                        CommandError(
                            name,
                            _RESTORE_BACKUP_COMMAND,
                            result["exit_status"],
                            result["stderr"],
                        ),
                    )
                )
        for entry in reload_entries:
            name = entry["host"]
            if name not in restored:
                continue
            try:
                await run([entry], reload_restored_deploy)
            except Exception as exc:  # noqa: BLE001 - keep reloading other hosts
                stage_failures.append((name, exc))
        if stage_failures:
            detail = "; ".join(f"{name}: {exc}" for name, exc in stage_failures)
            raise RuntimeError(
                f"configuration restore failed on {len(stage_failures)} host(s): {detail}"
            ) from stage_failures[0][1]

    async def remove_example_configs() -> None:
        if config_entries:
            await run(config_entries, remove_config_deploy)

    async def remove_example_key() -> None:
        if key_entries:
            results = await _elevated_shell(key_entries, _REMOVE_KEY_COMMAND)
            _raise_on_failure(results, _REMOVE_KEY_COMMAND)

    async def remove_example_directory() -> None:
        if dir_entries:
            results = await _elevated_shell(dir_entries, _REMOVE_DIR_COMMAND)
            _raise_on_failure(results, _REMOVE_DIR_COMMAND)

    failures: list[tuple[str, Exception]] = []
    for label, stage in (
        ("service state", restore_service_state),
        ("runtime enablement", restore_runtime_enablement),
        ("Alpine link", restore_alpine_link),
        ("configuration backup", restore_backup_configs),
        ("example configuration removal", remove_example_configs),
        ("example key removal", remove_example_key),
        ("example directory removal", remove_example_directory),
    ):
        try:
            await stage()
        except Exception as exc:  # noqa: BLE001 - attempt every restore stage
            failures.append((label, exc))
    if failures:
        detail = "; ".join(f"{label}: {exc}" for label, exc in failures)
        raise RuntimeError(
            f"restore failed in {len(failures)} stage(s): {detail}"
        ) from failures[0][1]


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
                "nothing to manage =="
            )
            return

        # Snapshot artifacts and service state before anything changes.
        probe = await _elevated_shell(supported, _PROBE_COMMAND)
        _raise_on_failure(probe, _PROBE_COMMAND)
        running_probe: dict[str, bool] = {}
        for entry in supported:
            name = entry["host"]
            config, key, directory, link, backup, service_running = _parse_probe(
                probe[name]["stdout"] or ""
            )
            ORIGINAL_CONFIG[name] = config
            ORIGINAL_BACKUP[name] = backup
            ORIGINAL_KEY[name] = key
            ORIGINAL_DIR[name] = directory
            ORIGINAL_LINK[name] = link
            running_probe[name] = service_running

        stale_backups = [
            entry["host"]
            for entry in supported
            if ORIGINAL_BACKUP.get(entry["host"]) is True
        ]
        if stale_backups:
            print(
                f"\nERROR: stale backup file ({CONFIG_BACKUP} or "
                f"{CONFIG_BACKUP_TMP}) from an interrupted run exists on: "
                f"{', '.join(stale_backups)}; restore or remove it before rerunning",
                file=sys.stderr,
            )
            raise SystemExit(1)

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

        # Skip the restart demonstration for an interface that was already
        # active without a config file: restarting would load the example
        # fixture, and removing the fixture config could not restore its live
        # state afterwards.
        restart_entries = [
            entry
            for entry in systemd_entries
            if not (
                ORIGINAL_RUNNING.get(entry["host"]) is True
                and ORIGINAL_CONFIG.get(entry["host"]) is False
            )
        ]

        print(
            "\n== Original service and artifact state "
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

            # Second pass: exercise manage_service(restarted=True) on the
            # now-active systemd unit, except on an originally active interface
            # that had no configuration to reload afterwards.
            if restart_entries:
                plans, _, _hosts = await run(restart_entries, restart_deploy, dry=True)
                print("\n== Restart plan (prepare phase, --dry) ==")
                print(format_plan(plans))
                plans, report, _hosts = await run(restart_entries, restart_deploy)
                print("\n== Run log (restart apply phase) ==")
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
