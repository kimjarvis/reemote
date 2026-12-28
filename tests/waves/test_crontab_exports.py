# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the crontab wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.provision.crontab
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


def test_crontab_wave_all_exports_vars_and_provision():
    assert provision.crontab.__all__ == ["CrontabProvisionVars", "provision"]
    assert callable(provision.crontab.provision)
    assert provision.crontab.CrontabProvisionVars.model_fields["present"].default is True


def test_crontab_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.provision.crontab.provision")
    assert module.provision is provision.crontab.provision
    assert module.CrontabProvisionVars is provision.crontab.CrontabProvisionVars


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


def test_crontab_module_namespace_is_unchanged():
    assert reemote.crontab.__name__ == "reemote.modules.crontab"
    assert provision.crontab is not reemote.crontab
