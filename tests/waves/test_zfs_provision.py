# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``zfs.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.provision.zfs import ZfsProvisionVars
from reemote.provision.zfs import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.zfs.provision")

PROVISION_ROLE = "zfs.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
REDHAT_ZFS_PACKAGES = provision_module.REDHAT_ZFS_PACKAGES
UBUNTU_ZFS_PACKAGES = provision_module.UBUNTU_ZFS_PACKAGES
REDHAT_REMOVED_PACKAGES = provision_module.REDHAT_REMOVED_PACKAGES
REDHAT_REPO_COMMAND = provision_module.REDHAT_REPO_COMMAND
REDHAT_CAPABILITY_COMMAND = provision_module.REDHAT_CAPABILITY_COMMAND
MODPROBE_COMMAND = provision_module.MODPROBE_COMMAND
POOL_COMMAND = provision_module.POOL_COMMAND
POOL_TEARDOWN_COMMAND = provision_module.POOL_TEARDOWN_COMMAND
CAPABILITY_PROBE_NAME = provision_module.CAPABILITY_PROBE_NAME
POOL_TEARDOWN_NAME = provision_module.POOL_TEARDOWN_NAME

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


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
        ZfsProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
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


def barrier_records(report, hostname: str = "host1") -> list:
    return [record for record in host_records(report, hostname) if record.barrier]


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


def test_alpine_host_is_never_contacted():
    deploy = provision_wave(provision_vars(make_inventory("Alpine"), True))
    host = Host(name="alpine1", family="Alpine")
    assert list(deploy(host)) == []


# --- Ubuntu provisioning ------------------------------------------------------


async def test_ubuntu_install_installs_package_and_brings_up_pool():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODPROBE_COMMAND): dict(OK),
            sudo(POOL_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)
    assert host.ran_shells == [sudo(MODPROBE_COMMAND), sudo(POOL_COMMAND)]
    assert request_names(report) == ["Install zfsutils-linux"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == UBUNTU_ZFS_PACKAGES
    assert "present" not in requests[0].kwargs
    assert_elevated_by(requests[0])
    assert barrier_names(report) == [
        "Load the zfs kernel module",
        "Create the tank ZFS pool",
    ]
    barriers = [record.barrier for record in barrier_records(report)]
    assert all(isinstance(barrier, ActionRequest) for barrier in barriers)
    assert [barrier.action_cls for barrier in barriers] == [Shell, Shell]
    assert barriers[0].kwargs["command"] == MODPROBE_COMMAND
    assert barriers[1].kwargs["command"] == POOL_COMMAND
    assert all(barrier.kwargs.get("sudo") is True for barrier in barriers)


async def test_ubuntu_modprobe_failure_raises_before_pool():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODPROBE_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "modprobe failed",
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
    assert error.command == MODPROBE_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "modprobe failed"
    assert host.ran_shells == [sudo(MODPROBE_COMMAND)]
    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)


async def test_ubuntu_pool_failure_raises():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODPROBE_COMMAND): dict(OK),
            sudo(POOL_COMMAND): {
                "exit_status": 2,
                "stdout": "",
                "stderr": "zpool failed",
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
    assert error.command == POOL_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "zpool failed"


# --- RedHat provisioning ------------------------------------------------------


async def test_redhat_install_adds_repo_probes_installs_and_brings_up_pool():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(REDHAT_REPO_COMMAND): dict(OK),
            sudo(REDHAT_CAPABILITY_COMMAND): dict(OK),
            sudo(MODPROBE_COMMAND): dict(OK),
            sudo(POOL_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_ZFS_PACKAGES)
    assert host.ran_shells == [
        sudo(REDHAT_REPO_COMMAND),
        sudo(REDHAT_CAPABILITY_COMMAND),
        sudo(MODPROBE_COMMAND),
        sudo(POOL_COMMAND),
    ]
    assert request_names(report) == ["Install zfs"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == REDHAT_ZFS_PACKAGES
    assert "present" not in requests[0].kwargs
    assert_elevated_by(requests[0])
    assert barrier_names(report) == [
        "Add the zfsonlinux repository",
        CAPABILITY_PROBE_NAME,
        "Load the zfs kernel module",
        "Create the tank ZFS pool",
    ]
    barriers = [record.barrier for record in barrier_records(report)]
    assert [barrier.kwargs["command"] for barrier in barriers] == [
        REDHAT_REPO_COMMAND,
        REDHAT_CAPABILITY_COMMAND,
        MODPROBE_COMMAND,
        POOL_COMMAND,
    ]
    assert all(barrier.kwargs.get("sudo") is True for barrier in barriers)


async def test_redhat_blocked_kernel_skips_without_error_or_requests():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(REDHAT_REPO_COMMAND): dict(OK),
            sudo(REDHAT_CAPABILITY_COMMAND): {
                "exit_status": 1,
                "stdout": "3 of 20 kmod-zfs kernel symbols are not provided by kernel 6.12\n",
                "stderr": "",
            },
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.ran_shells == [
        sudo(REDHAT_REPO_COMMAND),
        sudo(REDHAT_CAPABILITY_COMMAND),
    ]
    assert request_names(report) == []
    assert planned_requests(report) == []
    records = host_records(report)
    assert len(records) == 2
    probe = records[1]
    assert isinstance(probe.barrier, ActionRequest)
    assert probe.barrier.name == CAPABILITY_PROBE_NAME
    assert probe.outcome["exit_status"] == 1


async def test_redhat_repo_failure_raises_before_probe():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(REDHAT_REPO_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "dnf repo failed",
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
    assert error.command == REDHAT_REPO_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "dnf repo failed"
    assert host.ran_shells == [sudo(REDHAT_REPO_COMMAND)]
    assert host.packages == {}


# --- Deprovisioning -----------------------------------------------------------


async def test_ubuntu_deprovision_tears_down_pool_then_purges():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_ZFS_PACKAGES},
        shell_results={sudo(POOL_TEARDOWN_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [sudo(POOL_TEARDOWN_COMMAND)]
    assert request_names(report) == ["Remove zfsutils-linux"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == UBUNTU_ZFS_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["purge"] is True
    assert_elevated_by(requests[0])
    assert barrier_names(report) == [POOL_TEARDOWN_NAME]
    barrier = barrier_records(report)[0].barrier
    assert barrier.kwargs["command"] == POOL_TEARDOWN_COMMAND
    assert barrier.kwargs.get("sudo") is True


async def test_redhat_deprovision_tears_down_pool_then_removes_packages():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={name: [""] for name in REDHAT_REMOVED_PACKAGES},
        shell_results={sudo(POOL_TEARDOWN_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.ran_shells == [sudo(POOL_TEARDOWN_COMMAND)]
    assert request_names(report) == ["Remove zfs, zfs-release and epel-release"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == REDHAT_REMOVED_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert "purge" not in requests[0].kwargs
    assert_elevated_by(requests[0])
    assert barrier_names(report) == [POOL_TEARDOWN_NAME]


async def test_deprovision_teardown_failure_raises_before_package_removal():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_ZFS_PACKAGES},
        shell_results={
            sudo(POOL_TEARDOWN_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "zpool destroy failed",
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
    assert error.command == POOL_TEARDOWN_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "zpool destroy failed"
    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)
    assert host.ran_shells == [sudo(POOL_TEARDOWN_COMMAND)]


# --- Role variables -----------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(ZfsProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODPROBE_COMMAND): dict(OK),
            sudo(POOL_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)
    assert "Install zfsutils-linux" in request_names(report)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(ZfsProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_ZFS_PACKAGES},
        shell_results={sudo(POOL_TEARDOWN_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report) == ["Remove zfsutils-linux"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        ZfsProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODPROBE_COMMAND): dict(OK),
            sudo(POOL_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)
    assert "Install zfsutils-linux" in request_names(report)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(ZfsProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = ZfsProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        ZfsProvisionVars(extra_field=True)  # type: ignore[call-arg]


# --- Dry previews -------------------------------------------------------------


async def test_dry_preview_ubuntu_plans_package_and_stops_at_modprobe_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == []
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == ["Install zfsutils-linux"]
    assert report.merged().log == []
    unknown = [record for record in report.records if record.unknown]
    assert len(unknown) == 1
    assert isinstance(unknown[0].barrier, ActionRequest)
    assert unknown[0].barrier.name == "Load the zfs kernel module"
    assert unknown[0].barrier.kwargs["command"] == MODPROBE_COMMAND


async def test_dry_preview_redhat_stops_at_repository_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.name == "Add the zfsonlinux repository"
    assert barrier.kwargs["command"] == REDHAT_REPO_COMMAND


async def test_dry_preview_deprovision_stops_at_teardown_barrier():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_ZFS_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.apt_packages) == set(UBUNTU_ZFS_PACKAGES)
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.name == POOL_TEARDOWN_NAME
    assert barrier.kwargs["command"] == POOL_TEARDOWN_COMMAND
