# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision every wave in ``reemote.provision`` through one aggregate run.

This is the one-way provisioning entry point for a mixed-family inventory: it
composes all 51 ``reemote.provision.<module>`` waves through a single
:func:`reemote.run_waves` call, in the dependency order the waves require, and
leaves the hosts ready for any test script under ``examples/``. There is no
``--present`` flag: every wave runs in its forward provisioning direction only.

The order encodes the cross-wave prerequisites: ``files`` and ``server`` first
so ``curl`` exists for downloads; ``firewalld`` before ``fail2ban`` so the
firewalld daemon is up when ``fail2ban-firewalld`` starts; ``cargo`` before
``rustup`` so Ubuntu 24.04+ gets its default toolchain; ``podman`` before
``quadlet``, ``buildx`` and ``docker_compose_v2`` so podman's repository
definition wins; ``uv`` before ``ruff`` so the standalone ``uv`` wins the PATH
guards; and ``incus`` last so an enabled Alpine ``reboot_if_needed`` cannot
interrupt another wave. Remaining waves are independent and run alphabetically.

Two global policy overrides resolve the port conflicts between provisioned
daemons: Caddy listens on ``:8085`` (leaving nginx/httpd on ``:80``) and
CrowdSec's LAPI listens on ``127.0.0.1:6060`` (leaving ``127.0.0.1:8080`` free
for test scripts). Both services stay running and enabled.

Every wave's variables default to ``present=True`` with no inventory ``roles``
block needed. Provisioning is strictly one-way: a ``present=False`` value in an
inventory ``roles`` entry is rejected before any host is contacted, because in
these waves ``present=False`` selects the deprovision (removal) branch rather
than skipping the wave. Use ``--only`` to run a subset of waves. Unknown role
keys and bad values are likewise rejected controller-side.

The module is both importable and a standalone program. Run it with the
inventory path, a dry preview, or a subset for debugging::

    uv run python examples/waves/provision_all.py --inventory inventory.json
    uv run python examples/waves/provision_all.py --inventory inventory.json --check
    uv run python examples/waves/provision_all.py --inventory inventory.json --only files --only uv

``--check`` runs ``run_waves(..., dry=True, preview_barriers=True)`` and prints
the full per-wave tree: it reads facts only and changes no host. A preflight
failure, an invalid inventory, a role-variable error or any host-level typed
error prints one ``ERROR:`` line and exits non-zero.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

import reemote.provision
from reemote import (
    CommandError,
    ConnectionTimeoutError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    RoleVarsError,
    resolve_vars,
    run_waves,
    scoped,
    validate_inventory,
)

Inventory = list[dict[str, Any]]

#: One entry per wave in dependency order. ``files`` and ``server`` run before
#: any download; ``firewalld`` precedes ``fail2ban``; ``cargo`` precedes
#: ``rustup``; ``podman`` precedes the Docker CE waves; ``uv`` precedes
#: ``ruff``; ``incus`` is last so an opted-in Alpine reboot cannot disturb the
#: other waves. The rest are independent and alphabetical.
WAVE_ORDER = (
    "files",
    "server",
    "firewalld",
    "fail2ban",
    "cargo",
    "rustup",
    "podman",
    "uv",
    "ruff",
    "apk",
    "apt",
    "buildx",
    "caddy",
    "crontab",
    "crowdsec",
    "dnf",
    "docker_compose_v2",
    "flatpak",
    "fluent_bit",
    "gem",
    "git",
    "go",
    "gpg",
    "hardware",
    "iptables",
    "logrotate",
    "lxc",
    "lxd",
    "mysql",
    "netplan",
    "nftables",
    "npm",
    "openrc",
    "pam_u2f",
    "pip",
    "pnpm",
    "postgresql",
    "quadlet",
    "selinux",
    "snap",
    "step_ca",
    "sysctl",
    "sysctl_d",
    "systemd",
    "systemd_journald",
    "systemd_networkd",
    "tailscale",
    "ufw",
    "wireguard",
    "zfs",
    "incus",
)

#: Uniform per-wave overrides carrying the global conflict policy: Caddy off
#: ``:80`` (C1) and the CrowdSec LAPI off ``127.0.0.1:8080`` (C2).
POLICY_OVERRIDES: dict[str, dict[str, Any]] = {
    "caddy": {"listen_port": 8085},
    "crowdsec": {"lapi_listen": "127.0.0.1:6060"},
}

#: Waves that contact nothing and yield no request; listed in ``WAVE_ORDER`` so
#: every ``reemote.provision`` package is covered, but omitted from the
#: per-family "will act" summary.
NOOP_WAVES = frozenset(
    {
        "apk",
        "dnf",
        "openrc",
        "sysctl",
        "sysctl_d",
        "systemd",
        "systemd_journald",
        "systemd_networkd",
    }
)

FAMILIES = ("Ubuntu", "RedHat", "Alpine")


class PreflightError(ValueError):
    """A controller-side precondition failed before any host was contacted."""


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the wave examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def _wave_model(name: str):
    """The wave package's single ``*ProvisionVars`` role-variable model."""
    package = getattr(reemote.provision, name)
    return next(
        value for key, value in vars(package).items() if key.endswith("ProvisionVars")
    )


def _resolve_wave_vars(name: str, inventory: Inventory):
    """Resolve one wave's role variables for every inventory host."""
    model = _wave_model(name)
    overrides = POLICY_OVERRIDES.get(name, {})
    return resolve_vars(model, f"{name}.provision", inventory, overrides=overrides)


def _resolve_wave(name: str, inventory: Inventory):
    """Resolve one wave's variables and return its per-host deploy."""
    package = getattr(reemote.provision, name)
    return package.provision(_resolve_wave_vars(name, inventory))


def _wave_families(name: str) -> tuple[str, ...]:
    """The families a wave effectively acts on (supported minus narrowings)."""
    package = getattr(reemote.provision, name)
    module = sys.modules[package.provision.__module__]
    supported = tuple(getattr(module, "SUPPORTED_FAMILIES", ()))
    provisioned = tuple(getattr(module, "PROVISIONED_FAMILIES", supported))
    return tuple(family for family in supported if family in provisioned)


def select_waves(only: Sequence[str] | None = None) -> tuple[str, ...]:
    """Return the ordered subset named by ``--only`` (all waves when omitted)."""
    if not only:
        return WAVE_ORDER
    unknown = sorted(set(only) - set(WAVE_ORDER))
    if unknown:
        raise PreflightError(
            f"unknown wave(s) for --only: {', '.join(unknown)}; "
            f"valid names are: {', '.join(WAVE_ORDER)}"
        )
    requested = set(only)
    return tuple(name for name in WAVE_ORDER if name in requested)


def preflight_inventory(inventory: Inventory) -> list[str]:
    """Check the inventory preconditions the waves rely on.

    Every entry must carry a connection username (or user), because the incus
    wave grants that login user the admin socket's group and fails mid-run
    without it. A warning is returned for a root login on Ubuntu/RedHat, where
    the lxd wave's ``usermod -aG lxd "$SUDO_USER"`` under sudo may see an unset
    ``SUDO_USER``.
    """
    warnings = []
    for entry in inventory:
        connection = entry.get("connection") or {}
        username = connection.get("username") or connection.get("user")
        if not username:
            raise PreflightError(
                f"inventory entry {entry.get('host')!r} has no connection "
                "username (or user); incus needs it to grant the admin socket "
                "group to the login user"
            )
        if str(username).strip() == "root" and entry.get("family") in (
            "Ubuntu",
            "RedHat",
        ):
            warnings.append(
                f"host {entry.get('host')!r} logs in as root; the lxd wave "
                'runs usermod -aG lxd "$SUDO_USER" under sudo, which needs a '
                "normal login user so SUDO_USER is set"
            )
    return warnings


def preflight_one_way(resolved: dict[str, Any], selected: Sequence[str]) -> None:
    """Reject resolved ``present=False`` for the waves that will run.

    In the per-module waves ``present=False`` removes the software rather than
    opting the host out; the aggregate's contract is one-way provisioning only.
    Waves omitted via ``selected`` (``--only``) are not checked.
    """
    removals = [
        f"{name}.provision on host {host!r}"
        for name in selected
        for host, host_vars in sorted(resolved[name].values.items())
        if not host_vars.present
    ]
    if removals:
        listed = ", ".join(removals[:10])
        if len(removals) > 10:
            listed += f", and {len(removals) - 10} more"
        raise PreflightError(
            "one-way provisioning forbids present=False, which removes software "
            "rather than skipping a wave (add the wave's name to --only to omit "
            "it, or run its standalone script for deprovisioning): " + listed
        )


def provision_all(inventory: Inventory, only: Sequence[str] | None = None):
    """Compose the selected waves into one per-host deploy.

    Each wave's own family guard runs inside its child generator, so an
    unsupported host returns immediately without being contacted; the
    ``scoped`` label gives the report tree one branch per wave.
    """
    selected = select_waves(only)
    children = [(name, _resolve_wave(name, inventory)) for name in selected]

    def deploy(host):
        for name, child in children:
            yield from scoped(f"{name}.provision", child)(host)

    return deploy


def _print_roster(inventory: Inventory, selected: tuple[str, ...]) -> None:
    """Print the host roster and, per family, the waves that will act.

    A wave is listed under a family only when the family's guard admits it and
    the wave is not one of the forward-direction no-op waves. Preflight has
    already guaranteed ``present=True`` for every wave on every host.
    """
    print("\n== Roster ==")
    for family in FAMILIES:
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if hosts:
            print(f"{family} ({len(hosts)}): {', '.join(hosts)}")

    print(f"\n== Selected waves ({len(selected)} of {len(WAVE_ORDER)}) ==")
    print(", ".join(selected))

    print("\n== Waves that will act, per family ==")
    for family in FAMILIES:
        family_hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not family_hosts:
            continue
        acting = [
            name
            for name in selected
            if name not in NOOP_WAVES and family in _wave_families(name)
        ]
        print(f"{family}: {', '.join(acting) if acting else '(none)'}")


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="dry preview: read facts and print the wave tree, change no host",
    )
    parser.add_argument(
        "--only",
        action="append",
        metavar="WAVE",
        help="run only this wave (repeatable); defaults to all waves",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    try:
        selected = select_waves(args.only)
        warnings = preflight_inventory(inventory)
        # Resolve every wave controller-side before any host is contacted, so
        # a misspelled role key or bad value fails here with a clear message.
        resolved = {name: _resolve_wave_vars(name, inventory) for name in WAVE_ORDER}
        preflight_one_way(resolved, selected)
    except (PreflightError, RoleVarsError, ValidationError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))
    if not inventory:
        print("\nEmpty inventory; nothing to do.")
        return

    _print_roster(inventory, selected)
    for warning in warnings:
        print(f"\nWARNING: {warning}")

    action = "Previewing" if args.check else "Provisioning"
    print(f"\n== {action} {len(selected)} waves on {len(inventory)} host(s) ==")
    try:
        report, _hosts = await run_waves(
            inventory,
            provision_all(inventory, only=selected),
            dry=args.check,
            preview_barriers=args.check,
        )
    except (
        CommandError,
        ConnectionTimeoutError,
        HostConnectionError,
        InventoryError,
        PrivilegeError,
        RoleVarsError,
        ValidationError,
        TimeoutError,
    ) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.check:
        print("\n== Dry preview (facts only; no host changes) ==")
        print(report.tree())
        print("== Preview complete ==")
        return

    print("\n== Applied wave tree ==")
    print(report.tree())
    print("\n== Results ==")
    print(report.results() or "(no changes)")
    print("== Provisioning complete ==")


if __name__ == "__main__":
    asyncio.run(main())
