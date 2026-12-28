# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the ``reemote.provision`` package."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.cargo
from reemote import provision


def test_waves_all_lists_the_wave_namespaces():
    assert provision.__all__ == [
        "apk",
        "apt",
        "buildx",
        "caddy",
        "cargo",
        "crontab",
        "crowdsec",
        "dev_hosts",
        "dnf",
        "docker_compose_v2",
        "fail2ban",
        "files",
        "firewalld",
        "flatpak",
        "fluent_bit",
        "gem",
        "git",
        "go",
        "gpg",
        "hardware",
        "incus",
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
        "podman",
        "postgresql",
        "quadlet",
        "ruff",
        "rustup",
        "selinux",
        "server",
        "snap",
        "step_ca",
        "sysctl",
        "sysctl_d",
        "systemd",
        "systemd_journald",
        "systemd_networkd",
        "tailscale",
        "ufw",
        "uv",
        "wireguard",
        "zfs",
    ]


def test_cargo_wave_all_exports_vars_and_provision():
    assert provision.cargo.__all__ == ["CargoProvisionVars", "provision"]
    assert callable(provision.cargo.provision)
    assert provision.cargo.CargoProvisionVars.model_fields["present"].default is True


def test_cargo_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.cargo.provision")
    assert module.provision is provision.cargo.provision
    assert module.CargoProvisionVars is provision.cargo.CargoProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "waves"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.provision"
                    or alias.name.startswith("reemote.provision.")
                )


def test_cargo_module_namespace_is_unchanged():
    assert reemote.cargo.__name__ == "reemote.modules.cargo"
    assert provision.cargo is not reemote.cargo
