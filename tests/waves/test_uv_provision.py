# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``uv.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import files
from reemote.provision.uv import UvProvisionVars
from reemote.provision.uv import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.uv.provision")

PROVISION_ROLE = "uv.provision"
UV_INSTALL_URL = provision_module.UV_INSTALL_URL
UV_INSTALL_SCRIPT = provision_module.UV_INSTALL_SCRIPT
UV_INSTALL_COMMAND = provision_module.UV_INSTALL_COMMAND
PATH_LINK_COMMANDS = provision_module.PATH_LINK_COMMANDS
UV_DATA_CLEANUP_COMMAND = provision_module.UV_DATA_CLEANUP_COMMAND
PATH_LINK_CLEANUP_COMMANDS = provision_module.PATH_LINK_CLEANUP_COMMANDS

INSTALLER_BODY = b"#!/bin/sh\necho uv installer\n"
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
        UvProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    shell_results: dict | None = None,
    url_bodies: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.shell_results = shell_results or {}
    host.url_bodies = url_bodies or {}
    return host


def install_shell_results(family: str) -> dict:
    return {
        UV_INSTALL_COMMAND: dict(OK),
        PATH_LINK_COMMANDS[family]: dict(OK),
    }


def remove_shell_results(family: str) -> dict:
    return {
        UV_DATA_CLEANUP_COMMAND: dict(OK),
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


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_install_family_sequence(family):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results=install_shell_results(family),
        url_bodies={UV_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[UV_INSTALL_SCRIPT] == INSTALLER_BODY
    assert host.ran_shells == [
        UV_INSTALL_COMMAND,
        PATH_LINK_COMMANDS[family],
    ]
    assert request_names(report, "host1") == ["Download uv installer"]

    requests = planned_requests(report)
    assert len(requests) == 1
    download_request = requests[0]
    assert download_request.func is files.download
    assert download_request.kwargs["src"] == UV_INSTALL_URL
    assert download_request.kwargs["dest"] == UV_INSTALL_SCRIPT
    assert download_request.kwargs["mode"] == "0644"
    assert "present" not in download_request.kwargs
    assert download_request.sudo.elevates() is False
    assert download_request.doas.elevates() is False
    assert download_request.su.elevates() is False

    action_barriers = barriers(report)
    assert len(action_barriers) == 2
    for barrier in action_barriers:
        assert_unprivileged_shell_request(barrier)
        assert barrier.action_cls is Shell
    assert [barrier.kwargs["command"] for barrier in action_barriers] == [
        UV_INSTALL_COMMAND,
        PATH_LINK_COMMANDS[family],
    ]


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_remove_family_sequence(family):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results=remove_shell_results(family),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        UV_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS[family],
    ]
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []

    action_barriers = barriers(report)
    assert len(action_barriers) == 2
    for barrier in action_barriers:
        assert_unprivileged_shell_request(barrier)
    assert [barrier.kwargs["command"] for barrier in action_barriers] == [
        UV_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS[family],
    ]


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(UvProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results=install_shell_results("RedHat"),
        url_bodies={UV_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        UV_INSTALL_COMMAND,
        PATH_LINK_COMMANDS["RedHat"],
    ]
    assert request_names(report, "host1") == ["Download uv installer"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(UvProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        shell_results=remove_shell_results("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        UV_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS["RedHat"],
    ]
    assert request_names(report, "host1") == []


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        UvProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results=install_shell_results("RedHat"),
        url_bodies={UV_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        UV_INSTALL_COMMAND,
        PATH_LINK_COMMANDS["RedHat"],
    ]
    assert request_names(report, "host1") == ["Download uv installer"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(UvProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = UvProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        UvProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_installer_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            UV_INSTALL_COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "installer failed",
            },
        },
        url_bodies={UV_INSTALL_URL: INSTALLER_BODY},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == UV_INSTALL_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "installer failed"
    assert host.ran_shells == [UV_INSTALL_COMMAND]
    assert host.remote_files[UV_INSTALL_SCRIPT] == INSTALLER_BODY


async def test_path_link_failure_raises_command_error():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            UV_INSTALL_COMMAND: dict(OK),
            PATH_LINK_COMMANDS["Alpine"]: {
                "exit_status": 2,
                "stdout": "",
                "stderr": "link failed",
            },
        },
        url_bodies={UV_INSTALL_URL: INSTALLER_BODY},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == PATH_LINK_COMMANDS["Alpine"]
    assert error.exit_status == 2
    assert error.stderr == "link failed"
    assert host.ran_shells == [
        UV_INSTALL_COMMAND,
        PATH_LINK_COMMANDS["Alpine"],
    ]


async def test_data_cleanup_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            UV_DATA_CLEANUP_COMMAND: {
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
    assert error.command == UV_DATA_CLEANUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "cleanup failed"
    assert host.ran_shells == [UV_DATA_CLEANUP_COMMAND]


async def test_path_link_cleanup_failure_raises_command_error():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        shell_results={
            UV_DATA_CLEANUP_COMMAND: dict(OK),
            PATH_LINK_CLEANUP_COMMANDS["Ubuntu"]: {
                "exit_status": 4,
                "stdout": "",
                "stderr": "unlink failed",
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
    assert error.command == PATH_LINK_CLEANUP_COMMANDS["Ubuntu"]
    assert error.exit_status == 4
    assert error.stderr == "unlink failed"
    assert host.ran_shells == [
        UV_DATA_CLEANUP_COMMAND,
        PATH_LINK_CLEANUP_COMMANDS["Ubuntu"],
    ]


async def test_dry_preview_plans_download_and_stops_at_action_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.remote_files == {}
    assert host.ran_shells == []
    assert [request.name for request in planned_requests(report)] == [
        "Download uv installer"
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is True
    assert action_records[0].barrier.kwargs["command"] == UV_INSTALL_COMMAND


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_wave_imports_the_files_module():
    assert provision_module.files is files
