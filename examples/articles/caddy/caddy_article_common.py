# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and preview/apply plumbing for the Caddy article examples.

Every script selects the Ubuntu and RedHat entries from the repository's
``inventory.json``: the ``caddy`` module installs through apt on Debian/Ubuntu and
dnf on RedHat, so both families run, while Alpine is left out because upstream
ships no Alpine Caddy package. Mutating scripts preview by default and require
``--apply`` before changing a real host. The HTTPS example additionally requires
an explicit DNS name.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path

from reemote import (
    ApplyReport,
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
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

INVENTORY_PATH = Path(__file__).resolve().parents[3] / "inventory.json"
Deploy = Callable[[Host], Generator[OperationRequest]]
Snapshot = Callable[[list[Host]], Awaitable[None]]
DEFAULT_CADDYFILE_PATH = "/etc/caddy/Caddyfile"

# The families the ``caddy`` module installs for (apt on Debian/Ubuntu, dnf on
# RedHat). Alpine is deliberately absent: Caddy ships no Alpine package, so
# ``caddy.packages`` raises ``ValueError`` for that family.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The repository-release package the examples enable on Enterprise Linux before
# installing Caddy, whose package lives in EPEL rather than the base EL
# repositories (the same lead the library ``reemote.provision.caddy.provision``
# wave installs). A module-level tuple so the request kwargs stay hashable and
# identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)


def _load_supported_inventory() -> list[dict]:
    inventory = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    validate_inventory(inventory)
    supported = [entry for entry in inventory if entry["family"] in SUPPORTED_FAMILIES]
    # An inventory with no supported host is a valid no-op.
    return supported


INVENTORY = _load_supported_inventory()


def is_ubuntu(host: Host) -> bool:
    """Restrict an apt-only request (the vendor APT repository) to Ubuntu hosts."""
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """Restrict a dnf-only request (enabling EPEL) to RedHat hosts."""
    return host.family == "RedHat"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Run a family-invariant request on either supported family, never on Alpine."""
    return host.family in SUPPORTED_FAMILIES


def parse_apply_flag(description: str, argv: list[str] | None = None) -> bool:
    """Parse the explicit opt-in to mutating the real inventory hosts."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    return parser.parse_args(argv).apply


async def snapshot_caddy(
    hosts: list[Host],
    original_config: dict[str, tuple[str, str, str, str] | None],
    original_service: dict[str, tuple[bool, bool]],
) -> None:
    """Record each host's Caddyfile content/metadata and service state."""
    if not hosts:
        return
    contents = await gather_fact(hosts, CaddyConfig, DEFAULT_CADDYFILE_PATH)
    stats = await gather_fact(hosts, File, DEFAULT_CADDYFILE_PATH)
    for host in hosts:
        content = contents.get(host.name)
        if content is None:
            original_config[host.name] = None
        else:
            meta = stats.get(host.name)
            if isinstance(meta, dict):
                original_config[host.name] = (
                    content,
                    str(meta["mode"]),
                    str(meta["user"]),
                    str(meta["group"]),
                )
            else:
                original_config[host.name] = (content, "644", "root", "caddy")
    states = await gather_fact(hosts, CaddyServiceState)
    enabled = await gather_fact(hosts, CaddyServiceEnabled)
    for host in hosts:
        original_service[host.name] = (
            states[host.name] == "active",
            bool(enabled[host.name]),
        )


def restore_caddy(
    host: Host,
    original_config: dict[str, tuple[str, str, str, str] | None],
    original_service: dict[str, tuple[bool, bool]],
) -> Generator[OperationRequest]:
    """Yield requests that restore the captured Caddyfile and service state."""
    if host.name not in original_config:
        return
    state = original_config[host.name]
    original = original_service.get(host.name)
    running = original[0] if original is not None else False
    if state is None:
        yield op(
            caddy.config,
            name="Remove the example Caddyfile",
            path=DEFAULT_CADDYFILE_PATH,
            present=False,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    else:
        content, mode, user, group = state
        yield op(
            caddy.config,
            name="Restore the pre-existing Caddyfile",
            path=DEFAULT_CADDYFILE_PATH,
            content=content,
            mode=mode,
            user=user,
            group=group,
            validate=True,
            reload=running,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    if original is None:
        return
    service_running, service_enabled = original
    yield op(
        caddy.service,
        name="Restore caddy.service state",
        service="caddy.service",
        running=service_running,
        enabled=service_enabled,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def execute(
    deploy: Deploy,
    *,
    apply_changes: bool,
    snapshot: Snapshot | None = None,
    cleanup: Deploy | None = None,
) -> ApplyReport | None:
    """Preview over SSH, then apply only when explicitly requested.

    When ``snapshot`` and ``cleanup`` are supplied, the apply pass snapshots the
    hosts before changing them and runs the cleanup deploy in ``finally`` so the
    shared hosts are restored whatever happened in the apply.
    """
    hosts: list[Host] = []
    try:
        print("== Ubuntu/RedHat inventory ==")
        print(", ".join(entry["host"] for entry in INVENTORY))

        if not INVENTORY:
            print("\nNo Ubuntu or RedHat hosts in the inventory; nothing to do.")
            return None
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("\n== Plan (prepare phase, read-only) ==")
        print(format_plan(plans))
        assert report is None

        if not apply_changes:
            print("\nPreview only; pass --apply to change the host.")
            return None

        if snapshot is not None:
            hosts = [Host.from_inventory(entry) for entry in INVENTORY]
            await snapshot(hosts)

        ok = False
        try:
            _plans, report, _hosts = await run(INVENTORY, deploy)
            print("\n== Applied ==")
            assert report is not None
            print(format_log(report, show_commands=True))
            ok = True
            return report
        finally:
            if cleanup is not None:
                print("\n== Restoring Caddy state ==")
                try:
                    _plans, cleanup_report, _hosts = await run(INVENTORY, cleanup)
                    assert cleanup_report is not None
                    print(format_log(cleanup_report, show_commands=True))
                except Exception as exc:
                    print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                    if ok:
                        raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        if hosts:
            await asyncio.gather(*(host.aclose() for host in hosts))
