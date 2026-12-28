# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``lxd.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import dnf, snap, systemd
from reemote.provision.lxd import LxdProvisionVars
from reemote.provision.lxd import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.lxd.provision")

PROVISION_ROLE = "lxd.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
LXD_PACKAGES = provision_module.LXD_PACKAGES
LXD_CHANNEL = provision_module.LXD_CHANNEL
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
SNAPD_PACKAGES = provision_module.SNAPD_PACKAGES
INIT_COMMAND = provision_module.INIT_COMMAND
GROUP_COMMAND = provision_module.GROUP_COMMAND
SNAP_SETUP_COMMAND = provision_module.SNAP_SETUP_COMMAND
GROUP_UNSET_COMMAND = provision_module.GROUP_UNSET_COMMAND
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = provision_module.SNAP_SIDE_EFFECTS_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
SNAPD_SOCKET_UNIT = "snapd.socket"
SNAPD_UNIT = "snapd.service"


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


def snap_info(name: str, channel: str = LXD_CHANNEL) -> dict:
    return {
        "name": name,
        "publisher": "",
        "snap_id": "",
        "channel": channel,
        "version": "",
    }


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
        LxdProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
    snap_package_info: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.snap_package_info = snap_package_info or {}
    host.shell_results = shell_results or {}
    return host


def request_names(report, hostname: str = "host1") -> list[str]:
    return [entry.name for entry in report.merged().log if entry.host == hostname]


def host_records(report, hostname: str = "host1") -> list:
    return [record for record in report.records if record.host == hostname]


def planned_requests(report, hostname: str = "host1") -> list:
    return [
        record.planned.request
        for record in host_records(report, hostname)
        if record.planned
    ]


def barrier_names(report, hostname: str = "host1") -> list[str]:
    return [
        record.barrier.name
        for record in host_records(report, hostname)
        if record.barrier
    ]


def assert_elevated_by(request, tool: str = "sudo") -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


# --- Supported families -------------------------------------------------------


def test_supported_families_are_ubuntu_and_redhat():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


# --- Ubuntu provisioning ------------------------------------------------------


async def test_ubuntu_install_installs_snap_initializes_and_grants_group():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(INIT_COMMAND): OK,
            sudo(GROUP_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert host.snap_package_info["lxd"]["channel"] == LXD_CHANNEL
    assert host.ran_shells == [sudo(INIT_COMMAND), sudo(GROUP_COMMAND)]
    assert request_names(report) == ["Install lxd"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [snap.package]
    assert requests[0].kwargs["packages"] == LXD_PACKAGES
    assert requests[0].kwargs["channel"] == LXD_CHANNEL
    assert "present" not in requests[0].kwargs
    assert_elevated_by(requests[0])
    assert barrier_names(report) == [
        "Initialize the LXD daemon",
        "Add the login user to the lxd group",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [ActionRequest, ActionRequest]
    assert [barrier.action_cls for barrier in barriers] == [Shell, Shell]
    assert barriers[0].kwargs["command"] == INIT_COMMAND
    assert barriers[1].kwargs["command"] == GROUP_COMMAND
    for barrier in barriers:
        assert barrier.kwargs.get("sudo") is True


# --- RedHat provisioning ------------------------------------------------------


async def test_redhat_install_adds_epel_snapd_brings_snapd_up_and_installs_snap():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): OK,
            sudo(INIT_COMMAND): OK,
            sudo(GROUP_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(EPEL_PACKAGES) | set(SNAPD_PACKAGES)
    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert host.snap_package_info["lxd"]["channel"] == LXD_CHANNEL
    assert host.ran_shells == [
        sudo(SNAP_SETUP_COMMAND),
        sudo(INIT_COMMAND),
        sudo(GROUP_COMMAND),
    ]
    assert request_names(report) == [
        "Install EPEL repository",
        "Install snapd",
        "Install lxd",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        snap.package,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["packages"] == SNAPD_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["packages"] == LXD_PACKAGES
    assert requests[2].kwargs["channel"] == LXD_CHANNEL
    assert "present" not in requests[2].kwargs
    for request in requests:
        assert_elevated_by(request)
    assert barrier_names(report) == [
        "Read configured DNF repositories",
        "Bring snapd up for LXD",
        "Initialize the LXD daemon",
        "Add the login user to the lxd group",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [
        FactRequest,
        ActionRequest,
        ActionRequest,
        ActionRequest,
    ]
    action_barriers = [
        barrier for barrier in barriers if isinstance(barrier, ActionRequest)
    ]
    assert [barrier.action_cls for barrier in action_barriers] == [
        Shell,
        Shell,
        Shell,
    ]
    assert [barrier.kwargs["command"] for barrier in action_barriers] == [
        SNAP_SETUP_COMMAND,
        INIT_COMMAND,
        GROUP_COMMAND,
    ]
    for barrier in action_barriers:
        assert barrier.kwargs.get("sudo") is True


async def test_redhat_snap_setup_failure_raises_command_error_before_snap():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "snapd failed",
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
    assert error.command == SNAP_SETUP_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "snapd failed"
    assert host.snap_package_info == {}
    assert host.ran_shells == [sudo(SNAP_SETUP_COMMAND)]


async def test_ubuntu_init_failure_raises_command_error_before_group_grant():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(INIT_COMMAND): {
                "exit_status": 2,
                "stdout": "",
                "stderr": "init failed",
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
    assert error.command == INIT_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "init failed"
    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert host.ran_shells == [sudo(INIT_COMMAND)]


async def test_ubuntu_group_grant_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(INIT_COMMAND): OK,
            sudo(GROUP_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "group failed",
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
    assert error.command == GROUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "group failed"
    assert host.ran_shells == [sudo(INIT_COMMAND), sudo(GROUP_COMMAND)]


# --- Deprovisioning -----------------------------------------------------------


async def test_ubuntu_deprovision_ungrants_group_and_removes_snap():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"curl": [""]},
        snap_package_info={"lxd": snap_info("lxd")},
        shell_results={sudo(GROUP_UNSET_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.snap_package_info == {}
    assert host.packages == {"curl": [""]}
    assert host.ran_shells == [sudo(GROUP_UNSET_COMMAND)]
    assert request_names(report) == ["Remove lxd"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [snap.package]
    assert requests[0].kwargs["packages"] == LXD_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert_elevated_by(requests[0])
    assert barrier_names(report) == ["Remove the login user from the lxd group"]
    barrier = next(record.barrier for record in host_records(report) if record.barrier)
    assert isinstance(barrier, ActionRequest)
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == GROUP_UNSET_COMMAND
    assert barrier.kwargs.get("sudo") is True


async def test_redhat_deprovision_removes_snap_units_packages_and_side_effects():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            **{name: [""] for name in SNAPD_PACKAGES},
            **{name: [""] for name in EPEL_PACKAGES},
        },
        services={SNAPD_SOCKET_UNIT: "active", SNAPD_UNIT: "active"},
        enabled_services={SNAPD_SOCKET_UNIT, SNAPD_UNIT},
        snap_package_info={"lxd": snap_info("lxd")},
        shell_results={
            sudo(GROUP_UNSET_COMMAND): OK,
            sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.snap_package_info == {}
    assert host.packages == {}
    assert host.services == {
        SNAPD_SOCKET_UNIT: "inactive",
        SNAPD_UNIT: "inactive",
    }
    assert host.enabled_services == set()
    assert host.ran_shells == [
        sudo(GROUP_UNSET_COMMAND),
        sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND),
    ]
    assert request_names(report) == [
        "Remove lxd",
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd and epel-release",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        snap.package,
        systemd.service,
        systemd.service,
        dnf.packages,
    ]
    assert requests[0].kwargs["packages"] == LXD_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["service"] == "snapd.socket"
    assert requests[1].kwargs["running"] is False
    assert requests[1].kwargs["enabled"] is False
    assert requests[2].kwargs["service"] == "snapd"
    assert requests[2].kwargs["running"] is False
    assert requests[2].kwargs["enabled"] is False
    assert requests[3].kwargs["packages"] == SNAPD_PACKAGES + EPEL_PACKAGES
    assert requests[3].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request)
    assert barrier_names(report) == [
        "Remove the login user from the lxd group",
        "Remove the snapd symlink and LXD wrappers",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [ActionRequest, ActionRequest]
    assert [barrier.kwargs["command"] for barrier in barriers] == [
        GROUP_UNSET_COMMAND,
        SNAP_SIDE_EFFECTS_CLEANUP_COMMAND,
    ]
    for barrier in barriers:
        assert barrier.kwargs.get("sudo") is True


async def test_group_unset_failure_raises_command_error_before_snap_removal():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        snap_package_info={"lxd": snap_info("lxd")},
        shell_results={
            sudo(GROUP_UNSET_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "unset failed",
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
    assert error.command == GROUP_UNSET_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "unset failed"
    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert host.ran_shells == [sudo(GROUP_UNSET_COMMAND)]


async def test_redhat_side_effects_cleanup_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            **{name: [""] for name in SNAPD_PACKAGES},
            **{name: [""] for name in EPEL_PACKAGES},
        },
        services={SNAPD_SOCKET_UNIT: "active", SNAPD_UNIT: "active"},
        enabled_services={SNAPD_SOCKET_UNIT, SNAPD_UNIT},
        snap_package_info={"lxd": snap_info("lxd")},
        shell_results={
            sudo(GROUP_UNSET_COMMAND): OK,
            sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND): {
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
    assert error.command == SNAP_SIDE_EFFECTS_CLEANUP_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "cleanup failed"
    assert host.snap_package_info == {}
    assert host.packages == {}
    assert host.ran_shells == [
        sudo(GROUP_UNSET_COMMAND),
        sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND),
    ]


# --- Role variables -----------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(LxdProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(INIT_COMMAND): OK, sudo(GROUP_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert "Install lxd" in request_names(report)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(LxdProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        snap_package_info={"lxd": snap_info("lxd")},
        shell_results={sudo(GROUP_UNSET_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.snap_package_info == {}
    assert request_names(report) == ["Remove lxd"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        LxdProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(INIT_COMMAND): OK, sudo(GROUP_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert "Install lxd" in request_names(report)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(LxdProvisionVars, PROVISION_ROLE, inventory)


# --- Dry previews -------------------------------------------------------------


async def test_dry_preview_ubuntu_plans_snap_then_stops_at_init_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.snap_package_info == {}
    assert host.ran_shells == []
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == ["Install lxd"]
    assert report.merged().log == []
    unknown = [record for record in report.records if record.unknown]
    assert len(unknown) == 1
    assert isinstance(unknown[0].barrier, ActionRequest)
    assert unknown[0].barrier.name == "Initialize the LXD daemon"
    assert unknown[0].barrier.kwargs["command"] == INIT_COMMAND


async def test_dry_preview_redhat_stops_at_epel_repo_fact_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.snap_package_info == {}
    assert host.ran_shells == []
    planned = [record.planned for record in report.records if record.planned]
    assert planned == []
    assert report.merged().log == []
    unknown = [record for record in report.records if record.unknown]
    assert len(unknown) == 1
    assert isinstance(unknown[0].barrier, FactRequest)
    assert unknown[0].barrier.fact_cls is dnf.DnfRepositories


async def test_dry_preview_redhat_with_barriers_plans_packages_without_epel_when_present():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])
    host.repositories = [
        {
            "repoid": "epel",
            "name": "EPEL",
            "options": {"enabled": "1"},
            "filename": "/etc/yum.repos.d/epel.repo",
        }
    ]

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.packages == {}
    assert report.merged().log == []
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned][:2] == [
        "Install snapd",
        "Install lxd",
    ]


async def test_dry_preview_deprovision_stops_at_group_barrier():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        snap_package_info={"lxd": snap_info("lxd")},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.snap_package_info) == set(LXD_PACKAGES)
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.name == "Remove the login user from the lxd group"
    assert barrier.kwargs["command"] == GROUP_UNSET_COMMAND
    assert report.merged().log == []
