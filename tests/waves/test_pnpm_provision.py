# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``pnpm.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files
from reemote.provision.pnpm import PnpmProvisionVars
from reemote.provision.pnpm import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.pnpm.provision")

PROVISION_ROLE = "pnpm.provision"
PNPM_INSTALL_URL = provision_module.PNPM_INSTALL_URL
PNPM_INSTALL_SCRIPT = provision_module.PNPM_INSTALL_SCRIPT
PNPM_INSTALL_COMMAND = provision_module.PNPM_INSTALL_COMMAND
PNPM_GLOBAL_BIN_DIR_COMMAND = provision_module.PNPM_GLOBAL_BIN_DIR_COMMAND
PATH_LINK_COMMANDS = provision_module.PATH_LINK_COMMANDS
PNPM_DATA_CLEANUP_COMMAND = provision_module.PNPM_DATA_CLEANUP_COMMAND
PATH_LINK_CLEANUP_COMMANDS = provision_module.PATH_LINK_CLEANUP_COMMANDS

INSTALLER_BODY = b"#!/bin/sh\necho pnpm installer\n"
OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def make_inventory(family: str = "Ubuntu", host: str = "host1") -> list[dict]:
    return [
        {
            "host": host,
            "family": family,
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def provision_vars(inventory: list[dict], present: bool = True):
    """Resolve the wave's role variables with an optional call-site override."""
    return resolve_vars(
        PnpmProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    apk_packages: dict | None = None,
    shell_results: dict | None = None,
    url_bodies: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.shell_results = shell_results or {}
    host.url_bodies = url_bodies or {}
    return host


def install_shell_results(family: str) -> dict:
    return {
        PNPM_INSTALL_COMMAND: dict(OK),
        PNPM_GLOBAL_BIN_DIR_COMMAND: dict(OK),
        PATH_LINK_COMMANDS[family]: dict(OK),
    }


def remove_shell_results(family: str) -> dict:
    return {
        PNPM_DATA_CLEANUP_COMMAND: dict(OK),
        PATH_LINK_CLEANUP_COMMANDS[family]: dict(OK),
    }


def request_names(report, hostname: str) -> list[str]:
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == hostname
    ]


def host_records(report, hostname: str = "host1") -> list:
    return [record for record in report.records if record.host == hostname]


def planned_requests(report, hostname: str = "host1") -> list:
    return [
        record.planned.request
        for record in host_records(report, hostname)
        if record.planned
    ]


def barriers(report, hostname: str = "host1") -> list:
    return [
        record.barrier
        for record in host_records(report, hostname)
        if record.barrier
    ]


def assert_unprivileged_shell_request(barrier) -> None:
    assert barrier.action_cls is Shell
    assert barrier.kwargs.get("sudo", False) is False
    assert barrier.kwargs.get("su", False) is False
    assert barrier.kwargs.get("doas", False) is False


@pytest.mark.parametrize(
    ("family", "package_manager", "packages", "elevation"),
    [
        ("Ubuntu", apt.packages, ("libatomic1",), "sudo"),
        ("RedHat", dnf.packages, ("libatomic",), "sudo"),
        ("Alpine", apk.packages, ("libatomic",), "doas"),
    ],
)
async def test_install_family_sequence(family, package_manager, packages, elevation):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results=install_shell_results(family),
        url_bodies={PNPM_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    if family == "Ubuntu":
        assert host.apt_packages == {"libatomic1": [""]}
    elif family == "RedHat":
        assert host.packages == {"libatomic": [""]}
    else:
        assert host.apk_packages == {"libatomic": [""]}
    assert host.remote_files[PNPM_INSTALL_SCRIPT] == INSTALLER_BODY
    assert host.ran_shells == [
        PNPM_INSTALL_COMMAND,
        PNPM_GLOBAL_BIN_DIR_COMMAND,
        PATH_LINK_COMMANDS[family],
    ]
    assert request_names(report, "host1") == [
        f"Install {'libatomic1' if family == 'Ubuntu' else 'libatomic'}",
        "Download pnpm installer",
    ]
    requests = planned_requests(report)
    assert [request.name for request in requests] == [
        f"Install {'libatomic1' if family == 'Ubuntu' else 'libatomic'}",
        "Download pnpm installer",
    ]
    package_request, download_request = requests
    if elevation == "sudo":
        assert package_request.sudo.elevates() is True
        assert package_request.doas.elevates() is False
    else:
        assert package_request.doas.elevates() is True
        assert package_request.sudo.elevates() is False
    assert package_request.su.elevates() is False
    assert download_request.kwargs["src"] == PNPM_INSTALL_URL
    assert download_request.kwargs["dest"] == PNPM_INSTALL_SCRIPT
    assert download_request.kwargs["mode"] == "0644"
    assert download_request.sudo.elevates() is False
    assert download_request.doas.elevates() is False
    action_barriers = barriers(report)
    assert len(action_barriers) == 3
    for barrier in action_barriers:
        assert_unprivileged_shell_request(barrier)
        assert barrier.action_cls is Shell
    assert [barrier.kwargs["command"] for barrier in action_barriers] == [
        PNPM_INSTALL_COMMAND,
        PNPM_GLOBAL_BIN_DIR_COMMAND,
        PATH_LINK_COMMANDS[family],
    ]


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_remove_family_sequence(family):
    inventory = make_inventory(family)
    seeded_apt = {"libatomic1": [""]} if family == "Ubuntu" else {}
    seeded_dnf = {"libatomic": [""]} if family == "RedHat" else {}
    seeded_apk = {"libatomic": [""]} if family == "Alpine" else {}
    host = make_host(
        inventory[0],
        apt_packages=dict(seeded_apt),
        packages=dict(seeded_dnf),
        apk_packages=dict(seeded_apk),
        shell_results=remove_shell_results(family),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        PNPM_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS[family],
    ]
    expected_names = ["Remove libatomic"] if family == "RedHat" else []
    assert request_names(report, "host1") == expected_names
    if family == "RedHat":
        assert host.packages == {}
        removal = planned_requests(report)[0]
        assert removal.name == "Remove libatomic"
        assert removal.kwargs["packages"] == ("libatomic",)
        assert removal.kwargs["present"] is False
        assert removal.sudo.elevates() is True
        assert removal.doas.elevates() is False
        assert removal.su.elevates() is False
    elif family == "Ubuntu":
        assert host.apt_packages == seeded_apt
    else:
        assert host.apk_packages == seeded_apk
    action_barriers = barriers(report)
    assert len(action_barriers) == 2
    for barrier in action_barriers:
        assert_unprivileged_shell_request(barrier)
    assert [barrier.kwargs["command"] for barrier in action_barriers] == [
        PNPM_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS[family],
    ]


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(PnpmProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results=install_shell_results("RedHat"),
        url_bodies={PNPM_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"libatomic": [""]}
    assert request_names(report, "host1") == [
        "Install libatomic",
        "Download pnpm installer",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(PnpmProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"libatomic": [""]},
        shell_results=remove_shell_results("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == ["Remove libatomic"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        PnpmProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results=install_shell_results("RedHat"),
        url_bodies={PNPM_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"libatomic": [""]}
    assert request_names(report, "host1") == [
        "Install libatomic",
        "Download pnpm installer",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(PnpmProvisionVars, PROVISION_ROLE, inventory)


async def test_installer_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            PNPM_INSTALL_COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "installer failed",
            },
        },
        url_bodies={PNPM_INSTALL_URL: INSTALLER_BODY},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == PNPM_INSTALL_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "installer failed"
    assert host.ran_shells == [PNPM_INSTALL_COMMAND]


async def test_global_bin_dir_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            PNPM_INSTALL_COMMAND: dict(OK),
            PNPM_GLOBAL_BIN_DIR_COMMAND: {
                "exit_status": 2,
                "stdout": "",
                "stderr": "config failed",
            },
        },
        url_bodies={PNPM_INSTALL_URL: INSTALLER_BODY},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == PNPM_GLOBAL_BIN_DIR_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "config failed"
    assert host.ran_shells == [PNPM_INSTALL_COMMAND, PNPM_GLOBAL_BIN_DIR_COMMAND]


async def test_cleanup_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            PNPM_DATA_CLEANUP_COMMAND: {
                "exit_status": 3,
                "stdout": "",
                "stderr": "cleanup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == PNPM_DATA_CLEANUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "cleanup failed"
    assert host.ran_shells == [PNPM_DATA_CLEANUP_COMMAND]


async def test_dry_preview_plans_operations_and_stops_at_action_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert [request.name for request in planned_requests(report)] == [
        "Install libatomic",
        "Download pnpm installer",
    ]
    action_records = [
        record for record in host_records(report) if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is True
    assert action_records[0].barrier.kwargs["command"] == PNPM_INSTALL_COMMAND


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_wave_imports_the_files_module():
    assert provision_module.files is files
