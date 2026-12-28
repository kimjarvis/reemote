# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, check, upgrade and remove the Caddy package with ``caddy.packages``.

The deploy exercises every parameter of the operation on the Ubuntu and RedHat
families: an idempotent install (a no-op on a provisioned host), an install with
``update=True`` (refreshes the package indexes), ``latest=True`` (upgrades only
when the manager reports a newer candidate), removal with ``present=False``, a
second removal that converges as a no-op, and a reinstall so the package is
present again at the end. The snapshotted default Caddyfile (the provisioned
``:8085`` configuration on the shared host) is re-installed between removal and
reinstall so Ubuntu's package post-install hook never starts Caddy on the
packaged ``:80``. ``caddy.packages`` picks apt or dnf from the host's Linux
family and raises ``ValueError`` on any other family -- issue #121's
``unsupported distribution for caddy.packages: Alpine`` -- so every request is
guarded to Ubuntu/RedHat hosts and Alpine is skipped.

The example assumes the supporting software is already provisioned: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself and only imports utility functions
from that script. The example is self-restoring: ``main`` snapshots the default
Caddyfile content/metadata and systemd service state before planning, and a
cleanup deploy in ``finally`` ensures the package is installed, restores the
Caddyfile and returns the service to its original running/enabled state (a
cleanup failure never masks the apply error and exits non-zero only when the
apply succeeded). ``--check`` stops after the dry plan and never runs cleanup.

Run it with::

    uv run python examples/modules/caddy/caddy_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CaddyConfig,
    CaddyServiceEnabled,
    CaddyServiceState,
    CommandError,
    File,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    caddy,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser

DEFAULT_PATH = "/etc/caddy/Caddyfile"

# Per-host pre-deploy snapshots, captured by ``main`` before either phase. The
# cleanup deploy reads only these frozen values so its prepare and apply phases
# agree; offline the mappings are empty.
ORIGINAL_CONFIG: dict[str, tuple[str, str, str, str] | None] = {}
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: ``caddy.packages`` supports Ubuntu and RedHat only."""
    return host.family in ("Ubuntu", "RedHat")


async def snapshot_original(hosts: list[Host]) -> None:
    """Record each supported host's Caddyfile and service state."""
    if not hosts:
        return
    contents = await gather_fact(hosts, CaddyConfig, DEFAULT_PATH)
    stats = await gather_fact(hosts, File, DEFAULT_PATH)
    for host in hosts:
        content = contents.get(host.name)
        if content is None:
            ORIGINAL_CONFIG[host.name] = None
        else:
            meta = stats.get(host.name)
            if isinstance(meta, dict):
                ORIGINAL_CONFIG[host.name] = (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            else:
                ORIGINAL_CONFIG[host.name] = (content, "644", "root", "caddy")
    states = await gather_fact(hosts, CaddyServiceState)
    enabled = await gather_fact(hosts, CaddyServiceEnabled)
    for host in hosts:
        ORIGINAL_SERVICE[host.name] = (
            states[host.name] == "active",
            bool(enabled[host.name]),
        )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise install, update, latest, removal and reinstall."""
    yield op(
        caddy.packages,
        name="Ensure Caddy installed",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.packages,
        name="Install Caddy with refreshed indexes",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.packages,
        name="Ensure Caddy at latest candidate",
        latest=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.packages,
        name="Remove Caddy",
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.packages,
        name="Verify Caddy removal (no-op)",
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    state = ORIGINAL_CONFIG.get(host.name)
    if state is not None:
        content, mode, user, group = state
        yield op(
            files.install,
            name="Preserve the Caddyfile across reinstall",
            content=content,
            dest=DEFAULT_PATH,
            mode=mode,
            user=user,
            group=group,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    yield op(
        caddy.packages,
        name="Reinstall Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Ensure Caddy is present and restore the captured config and service."""
    if host.name not in ORIGINAL_CONFIG:
        return
    yield op(
        caddy.packages,
        name="Ensure Caddy installed after example",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    state = ORIGINAL_CONFIG[host.name]
    original_service = ORIGINAL_SERVICE.get(host.name)
    running = original_service[0] if original_service is not None else False
    if state is None:
        yield op(
            caddy.config,
            name="Restore default Caddyfile absence",
            path=DEFAULT_PATH,
            present=False,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    else:
        content, mode, user, group = state
        yield op(
            caddy.config,
            name="Restore default Caddyfile",
            path=DEFAULT_PATH,
            content=content,
            mode=mode,
            user=user,
            group=group,
            validate=True,
            reload=running,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    if original_service is not None:
        service_running, service_enabled = original_service
        yield op(
            caddy.service,
            name="Restore caddy.service state",
            service="caddy.service",
            running=service_running,
            enabled=service_enabled,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    all_hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if not is_ubuntu_or_redhat(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        await snapshot_original(hosts)
        print("\n== Original Caddyfile and service state (captured for cleanup) ==")
        print(
            json.dumps(
                {
                    host.name: {
                        "config_present": ORIGINAL_CONFIG.get(host.name) is not None,
                        "service": ORIGINAL_SERVICE.get(host.name),
                    }
                    for host in hosts
                }
            )
        )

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
            print("\n== Restoring Caddy state and service ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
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
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
