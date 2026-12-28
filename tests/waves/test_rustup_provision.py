# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``rustup.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, server
from reemote.provision.rustup import RustupProvisionVars
from reemote.provision.rustup import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.rustup.provision")

PROVISION_ROLE = "rustup.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
UBUNTU_RUSTUP_PACKAGES = provision_module.UBUNTU_RUSTUP_PACKAGES
ALPINE_RUSTUP_PACKAGES = provision_module.ALPINE_RUSTUP_PACKAGES
RUSTUP_DOWNLOAD_COMMAND = provision_module.RUSTUP_DOWNLOAD_COMMAND
RUSTUP_LINK_COMMAND = provision_module.RUSTUP_LINK_COMMAND
SELF_UPDATE_COMMAND = provision_module.SELF_UPDATE_COMMAND
DEFAULT_TOOLCHAIN_COMMAND = provision_module.DEFAULT_TOOLCHAIN_COMMAND
BIN_CLEANUP_COMMAND = provision_module.BIN_CLEANUP_COMMAND
USER_TREE_CLEANUP_COMMAND = provision_module.USER_TREE_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


def doas(command: str) -> str:
    """The exact shell string an elevated Alpine action renders."""
    return f"doas -n {command}"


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
        RustupProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    major: str | None = "24.04",
    apt_packages: dict | None = None,
    apk_packages: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.linux_distribution = {
        "name": "Ubuntu",
        "family": "Ubuntu",
        "major": major,
        "minor": "",
        "release_meta": {},
    }
    host.apt_packages = apt_packages or {}
    host.apk_packages = apk_packages or {}
    host.shell_results = shell_results or {}
    return host


def request_names(report, hostname: str) -> list[str]:
    return [entry.name for entry in report.merged().log if entry.host == hostname]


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
        record.barrier for record in host_records(report, hostname) if record.barrier
    ]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def assert_shell_elevated_by(barrier, tool: str) -> None:
    assert isinstance(barrier, ActionRequest)
    assert barrier.action_cls is Shell
    for name in ("sudo", "doas", "su"):
        assert barrier.kwargs.get(name, False) is (name == tool)


def assert_unprivileged_shell_request(barrier) -> None:
    assert isinstance(barrier, ActionRequest)
    assert barrier.action_cls is Shell
    assert barrier.kwargs.get("sudo", False) is False
    assert barrier.kwargs.get("su", False) is False
    assert barrier.kwargs.get("doas", False) is False


# --- install ------------------------------------------------------------------


async def test_ubuntu_modern_installs_rustup_and_disables_self_update():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        shell_results={
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_RUSTUP_PACKAGES)
    assert host.ran_shells == [SELF_UPDATE_COMMAND, DEFAULT_TOOLCHAIN_COMMAND]
    assert request_names(report, "host1") == ["Install rustup"]
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_RUSTUP_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by(request, "sudo")
    shell_barriers = barriers(report)
    assert [type(barrier) for barrier in shell_barriers] == [
        FactRequest,
        ActionRequest,
        ActionRequest,
    ]
    assert shell_barriers[0].fact_cls is server.LinuxDistribution
    assert shell_barriers[0].name == "Read Linux distribution"
    assert shell_barriers[1].name == "Disable rustup self-update"
    assert shell_barriers[1].kwargs["command"] == SELF_UPDATE_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])
    assert shell_barriers[2].name == "Select default Rust toolchain"
    assert shell_barriers[2].kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert_unprivileged_shell_request(shell_barriers[2])


@pytest.mark.parametrize("major", ["22.04", None, "noble"])
async def test_ubuntu_legacy_or_unreadable_major_downloads_rustup(major):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major=major,
        shell_results={
            sudo(RUSTUP_DOWNLOAD_COMMAND): dict(OK),
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [
        sudo(RUSTUP_DOWNLOAD_COMMAND),
        SELF_UPDATE_COMMAND,
        DEFAULT_TOOLCHAIN_COMMAND,
    ]
    assert planned_requests(report) == []
    shell_barriers = barriers(report)
    assert [type(barrier) for barrier in shell_barriers] == [
        FactRequest,
        ActionRequest,
        ActionRequest,
        ActionRequest,
    ]
    assert shell_barriers[0].fact_cls is server.LinuxDistribution
    assert shell_barriers[1].name == "Download rustup installer"
    assert shell_barriers[1].kwargs["command"] == RUSTUP_DOWNLOAD_COMMAND
    assert_shell_elevated_by(shell_barriers[1], "sudo")
    assert shell_barriers[2].name == "Disable rustup self-update"
    assert shell_barriers[2].kwargs["command"] == SELF_UPDATE_COMMAND
    assert_unprivileged_shell_request(shell_barriers[2])
    assert shell_barriers[3].name == "Select default Rust toolchain"
    assert shell_barriers[3].kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert_unprivileged_shell_request(shell_barriers[3])


async def test_redhat_downloads_rustup_and_disables_self_update():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(RUSTUP_DOWNLOAD_COMMAND): dict(OK),
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.apk_packages == {}
    assert host.ran_shells == [
        sudo(RUSTUP_DOWNLOAD_COMMAND),
        SELF_UPDATE_COMMAND,
        DEFAULT_TOOLCHAIN_COMMAND,
    ]
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []
    shell_barriers = barriers(report)
    assert [type(barrier) for barrier in shell_barriers] == [
        ActionRequest,
        ActionRequest,
        ActionRequest,
    ]
    assert shell_barriers[0].name == "Download rustup installer"
    assert shell_barriers[0].kwargs["command"] == RUSTUP_DOWNLOAD_COMMAND
    assert_shell_elevated_by(shell_barriers[0], "sudo")
    assert shell_barriers[1].name == "Disable rustup self-update"
    assert shell_barriers[1].kwargs["command"] == SELF_UPDATE_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])
    assert shell_barriers[2].name == "Select default Rust toolchain"
    assert shell_barriers[2].kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert_unprivileged_shell_request(shell_barriers[2])


async def test_alpine_installs_apk_and_links_rustup_init():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(RUSTUP_LINK_COMMAND): dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_RUSTUP_PACKAGES)
    assert host.ran_shells == [
        doas(RUSTUP_LINK_COMMAND),
        DEFAULT_TOOLCHAIN_COMMAND,
    ]
    assert request_names(report, "host1") == ["Install rustup"]
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apk.packages
    assert request.kwargs["packages"] == ALPINE_RUSTUP_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by(request, "doas")
    shell_barriers = barriers(report)
    assert len(shell_barriers) == 2
    assert shell_barriers[0].name == "Link rustup binary"
    assert shell_barriers[0].kwargs["command"] == RUSTUP_LINK_COMMAND
    assert_shell_elevated_by(shell_barriers[0], "doas")
    assert shell_barriers[1].name == "Select default Rust toolchain"
    assert shell_barriers[1].kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_removal_purges_rustup_and_cleans_binary_and_tree():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"rustup": [""]},
        shell_results={
            sudo(BIN_CLEANUP_COMMAND): dict(OK),
            USER_TREE_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [
        sudo(BIN_CLEANUP_COMMAND),
        USER_TREE_CLEANUP_COMMAND,
    ]
    assert request_names(report, "host1") == ["Remove rustup"]
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_RUSTUP_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert_elevated_by(request, "sudo")
    shell_barriers = barriers(report)
    assert len(shell_barriers) == 2
    assert shell_barriers[0].name == "Remove rustup binary"
    assert shell_barriers[0].kwargs["command"] == BIN_CLEANUP_COMMAND
    assert_shell_elevated_by(shell_barriers[0], "sudo")
    assert shell_barriers[1].name == "Remove rustup user tree"
    assert shell_barriers[1].kwargs["command"] == USER_TREE_CLEANUP_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])


async def test_redhat_removal_cleans_binary_and_tree():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(BIN_CLEANUP_COMMAND): dict(OK),
            USER_TREE_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(BIN_CLEANUP_COMMAND),
        USER_TREE_CLEANUP_COMMAND,
    ]
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []
    shell_barriers = barriers(report)
    assert len(shell_barriers) == 2
    assert shell_barriers[0].name == "Remove rustup binary"
    assert shell_barriers[0].kwargs["command"] == BIN_CLEANUP_COMMAND
    assert_shell_elevated_by(shell_barriers[0], "sudo")
    assert shell_barriers[1].name == "Remove rustup user tree"
    assert shell_barriers[1].kwargs["command"] == USER_TREE_CLEANUP_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])


async def test_alpine_removal_deletes_apk_unlinks_binary_and_cleans_tree():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"rustup": [""]},
        shell_results={
            doas(BIN_CLEANUP_COMMAND): dict(OK),
            USER_TREE_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert host.ran_shells == [
        doas(BIN_CLEANUP_COMMAND),
        USER_TREE_CLEANUP_COMMAND,
    ]
    assert request_names(report, "host1") == ["Remove rustup"]
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apk.packages
    assert request.kwargs["packages"] == ALPINE_RUSTUP_PACKAGES
    assert request.kwargs["present"] is False
    assert "purge" not in request.kwargs
    assert_elevated_by(request, "doas")
    shell_barriers = barriers(report)
    assert len(shell_barriers) == 2
    assert shell_barriers[0].name == "Remove rustup binary"
    assert shell_barriers[0].kwargs["command"] == BIN_CLEANUP_COMMAND
    assert_shell_elevated_by(shell_barriers[0], "doas")
    assert shell_barriers[1].name == "Remove rustup user tree"
    assert shell_barriers[1].kwargs["command"] == USER_TREE_CLEANUP_COMMAND
    assert_unprivileged_shell_request(shell_barriers[1])


# --- shell failures -----------------------------------------------------------


async def test_ubuntu_modern_self_update_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        shell_results={
            SELF_UPDATE_COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "rustup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == SELF_UPDATE_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "rustup failed"
    assert set(host.apt_packages) == set(UBUNTU_RUSTUP_PACKAGES)
    assert host.ran_shells == [SELF_UPDATE_COMMAND]


async def test_ubuntu_modern_default_toolchain_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        shell_results={
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: {
                "exit_status": 3,
                "stdout": "",
                "stderr": "default failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == DEFAULT_TOOLCHAIN_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "default failed"
    assert set(host.apt_packages) == set(UBUNTU_RUSTUP_PACKAGES)
    assert host.ran_shells == [SELF_UPDATE_COMMAND, DEFAULT_TOOLCHAIN_COMMAND]


@pytest.mark.parametrize(("family", "major"), [("Ubuntu", "22.04"), ("RedHat", "9")])
async def test_download_failure_raises_command_error(family, major):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        major=major,
        shell_results={
            sudo(RUSTUP_DOWNLOAD_COMMAND): {
                "exit_status": 2,
                "stdout": "",
                "stderr": "download failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == RUSTUP_DOWNLOAD_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "download failed"
    assert host.ran_shells == [sudo(RUSTUP_DOWNLOAD_COMMAND)]


async def test_alpine_link_failure_raises_command_error():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(RUSTUP_LINK_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "link failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == RUSTUP_LINK_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "link failed"
    assert set(host.apk_packages) == set(ALPINE_RUSTUP_PACKAGES)
    assert host.ran_shells == [doas(RUSTUP_LINK_COMMAND)]


async def test_bin_cleanup_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"rustup": [""]},
        shell_results={
            sudo(BIN_CLEANUP_COMMAND): {
                "exit_status": 4,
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
    assert error.command == BIN_CLEANUP_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "cleanup failed"
    assert host.apt_packages == {}
    assert host.ran_shells == [sudo(BIN_CLEANUP_COMMAND)]


async def test_user_tree_cleanup_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(BIN_CLEANUP_COMMAND): dict(OK),
            USER_TREE_CLEANUP_COMMAND: {
                "exit_status": 5,
                "stdout": "",
                "stderr": "tree failed",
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
    assert error.command == USER_TREE_CLEANUP_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "tree failed"
    assert host.ran_shells == [
        sudo(BIN_CLEANUP_COMMAND),
        USER_TREE_CLEANUP_COMMAND,
    ]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(RustupProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(RUSTUP_DOWNLOAD_COMMAND): dict(OK),
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(RUSTUP_DOWNLOAD_COMMAND),
        SELF_UPDATE_COMMAND,
        DEFAULT_TOOLCHAIN_COMMAND,
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(RustupProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        shell_results={
            sudo(BIN_CLEANUP_COMMAND): dict(OK),
            USER_TREE_CLEANUP_COMMAND: dict(OK),
        },
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(BIN_CLEANUP_COMMAND),
        USER_TREE_CLEANUP_COMMAND,
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        RustupProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(RUSTUP_DOWNLOAD_COMMAND): dict(OK),
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(RUSTUP_DOWNLOAD_COMMAND),
        SELF_UPDATE_COMMAND,
        DEFAULT_TOOLCHAIN_COMMAND,
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(RustupProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = RustupProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        RustupProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_stops_at_ubuntu_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_resolves_fact_and_assumes_action_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome["name"] == "Ubuntu"
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == ["Install rustup"]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 2
    assert action_records[0].unknown is False
    assert action_records[0].assumed is True
    assert action_records[0].estimated is False
    assert action_records[0].outcome == {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    assert action_records[0].barrier.name == "Disable rustup self-update"
    assert action_records[0].barrier.kwargs["command"] == SELF_UPDATE_COMMAND
    assert action_records[1].unknown is False
    assert action_records[1].assumed is True
    assert action_records[1].estimated is True
    assert action_records[1].outcome == {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    assert action_records[1].barrier.name == "Select default Rust toolchain"
    assert action_records[1].barrier.kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert report.merged().log == []


async def test_dry_preview_stops_at_first_action_barrier_without_applying():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.ran_shells == []
    assert planned_requests(report) == []
    records = host_records(report)
    assert len(records) == 1
    assert records[0].unknown is True
    assert isinstance(records[0].barrier, ActionRequest)
    assert records[0].barrier.kwargs["command"] == RUSTUP_DOWNLOAD_COMMAND


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_supported_families_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
