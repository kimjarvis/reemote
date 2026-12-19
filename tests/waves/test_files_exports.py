# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Export invariants for the files wave namespace."""

import ast
import importlib
import pathlib

import reemote
import reemote.waves.files
from reemote import waves


def test_waves_all_lists_the_wave_namespaces():
    assert waves.__all__ == [
        "apk",
        "apt",
        "buildx",
        "caddy",
        "cargo",
        "crontab",
        "crowdsec",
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


def test_files_wave_all_exports_vars_and_provision():
    assert waves.files.__all__ == ["FilesProvisionVars", "provision"]
    assert callable(waves.files.provision)
    assert waves.files.FilesProvisionVars.model_fields["present"].default is True


def test_files_wave_names_are_reachable_from_their_module():
    module = importlib.import_module("reemote.waves.files.provision")
    assert module.provision is waves.files.provision
    assert module.FilesProvisionVars is waves.files.FilesProvisionVars


def test_waves_are_not_imported_into_reemote():
    tree = ast.parse(pathlib.Path(reemote.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "waves"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not (
                    alias.name == "reemote.waves"
                    or alias.name.startswith("reemote.waves.")
                )


def test_files_module_namespace_is_unchanged():
    assert reemote.files.__name__ == "reemote.modules.files"
    assert waves.files is not reemote.files
