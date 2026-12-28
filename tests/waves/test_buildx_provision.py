# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``buildx.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.provision.buildx import BuildxProvisionVars
from reemote.provision.buildx import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.buildx.provision")

PROVISION_ROLE = "buildx.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
UBUNTU_BUILDX_PACKAGES = provision_module.UBUNTU_BUILDX_PACKAGES
REDHAT_BUILDX_PACKAGES = provision_module.REDHAT_BUILDX_PACKAGES
ALPINE_BUILDX_PACKAGES = provision_module.ALPINE_BUILDX_PACKAGES
DNF_REPO_ID = provision_module.DNF_REPO_ID
DNF_REPO_BASEURL = provision_module.DNF_REPO_BASEURL
DNF_REPO_DESCRIPTION = provision_module.DNF_REPO_DESCRIPTION
DNF_REPO_GPGKEY = provision_module.DNF_REPO_GPGKEY
DNF_REPO_PATH = f"/etc/yum.repos.d/{DNF_REPO_ID}.repo"
ALPINE_DAEMON_CONFIG_PATH = provision_module.ALPINE_DAEMON_CONFIG_PATH
ALPINE_DAEMON_CONFIG = provision_module.ALPINE_DAEMON_CONFIG
ALPINE_DAEMON_BACKUP_COMMAND = provision_module.ALPINE_DAEMON_BACKUP_COMMAND
ALPINE_DAEMON_RESTORE_COMMAND = provision_module.ALPINE_DAEMON_RESTORE_COMMAND
SOCKET_QUIESCE_COMMAND = provision_module.SOCKET_QUIESCE_COMMAND
STORAGE_STATE_RECORD_COMMAND = provision_module.STORAGE_STATE_RECORD_COMMAND
STORAGE_CLEANUP_COMMAND = provision_module.STORAGE_CLEANUP_COMMAND
UNIT_STATE_RESET_COMMAND = provision_module.UNIT_STATE_RESET_COMMAND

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
        BuildxProvisionVars,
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
    services: dict | None = None,
    enabled_services: set | None = None,
    openrc_service_states: dict | None = None,
    openrc_runlevels: dict | None = None,
    remote_files: dict | None = None,
    existing_files: set | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.openrc_service_states = openrc_service_states or {}
    host.openrc_runlevels = openrc_runlevels or {}
    host.remote_files = remote_files or {}
    host.existing_files = set(existing_files or ())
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


def barrier_names(report, hostname: str = "host1") -> list[str]:
    return [
        record.barrier.name
        for record in host_records(report, hostname)
        if record.barrier
    ]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


# --- Ubuntu -------------------------------------------------------------------


async def test_ubuntu_install_records_storage_installs_and_starts_docker():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={sudo(STORAGE_STATE_RECORD_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [sudo(STORAGE_STATE_RECORD_COMMAND)]
    assert set(host.apt_packages) == set(UBUNTU_BUILDX_PACKAGES)
    assert host.services["docker.service"] == "active"
    assert "docker.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install Docker Engine and the Buildx plugin",
        "Start and enable the Docker daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, systemd.service]
    assert requests[0].kwargs["packages"] == UBUNTU_BUILDX_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "docker"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == ["Record Docker storage state"]


async def test_ubuntu_deprovision_quiesces_purges_and_resets_state():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={
            "docker.io": ["24.0.7-0ubuntu4"],
            "docker-buildx": ["0.12.1-0ubuntu1"],
        },
        services={"docker.service": "active"},
        enabled_services={"docker.service"},
        shell_results={
            sudo(SOCKET_QUIESCE_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(UNIT_STATE_RESET_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [
        sudo(SOCKET_QUIESCE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
        sudo(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove Docker Engine and the Buildx plugin",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == UBUNTU_BUILDX_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["purge"] is True
    assert_elevated_by(requests[0], "sudo")
    assert barrier_names(report) == [
        "Quiesce the Docker systemd units",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]


# --- RedHat -------------------------------------------------------------------


async def test_redhat_install_adds_repo_installs_ce_and_starts_docker():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={sudo(STORAGE_STATE_RECORD_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [sudo(STORAGE_STATE_RECORD_COMMAND)]
    assert set(host.packages) == set(REDHAT_BUILDX_PACKAGES)
    assert set(host.apt_packages) == set()
    assert host.services["docker.service"] == "active"
    assert "docker.service" in host.enabled_services
    assert DNF_REPO_PATH in host.remote_files
    repo_text = host.remote_files[DNF_REPO_PATH].decode("utf-8")
    assert f"[{DNF_REPO_ID}]" in repo_text
    assert f"baseurl={DNF_REPO_BASEURL}" in repo_text
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine and the Buildx plugin",
        "Start and enable the Docker daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.repo,
        dnf.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["src"] == DNF_REPO_ID
    assert requests[0].kwargs["baseurl"] == DNF_REPO_BASEURL
    assert requests[0].kwargs["description"] == DNF_REPO_DESCRIPTION
    assert requests[0].kwargs["gpgkey"] == DNF_REPO_GPGKEY
    assert requests[1].kwargs["packages"] == REDHAT_BUILDX_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["service"] == "docker"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == ["Record Docker storage state"]


async def test_redhat_deprovision_removes_packages_then_repo():
    inventory = make_inventory("RedHat")
    packages = {name: ["26.0.0-1.el9"] for name in REDHAT_BUILDX_PACKAGES}
    host = make_host(
        inventory[0],
        packages=packages,
        services={"docker.service": "active"},
        enabled_services={"docker.service"},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(SOCKET_QUIESCE_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(UNIT_STATE_RESET_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert DNF_REPO_PATH not in host.remote_files
    assert DNF_REPO_PATH not in host.existing_files
    assert host.ran_shells == [
        sudo(SOCKET_QUIESCE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
        sudo(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove Docker Engine and the Buildx plugin",
        "Remove the Docker CE repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, dnf.repo]
    assert requests[0].kwargs["packages"] == REDHAT_BUILDX_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["src"] == DNF_REPO_ID
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Quiesce the Docker systemd units",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]


# --- Alpine -------------------------------------------------------------------


async def test_alpine_install_snapshots_config_installs_and_starts_openrc():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(STORAGE_STATE_RECORD_COMMAND): OK,
            doas(ALPINE_DAEMON_BACKUP_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        doas(STORAGE_STATE_RECORD_COMMAND),
        doas(ALPINE_DAEMON_BACKUP_COMMAND),
    ]
    assert set(host.apk_packages) == set(ALPINE_BUILDX_PACKAGES)
    assert host.remote_files[ALPINE_DAEMON_CONFIG_PATH] == (
        ALPINE_DAEMON_CONFIG.encode("utf-8")
    )
    assert ALPINE_DAEMON_CONFIG_PATH in host.existing_files
    assert host.openrc_service_states["default"]["docker"] == "started"
    assert "docker" in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install Docker and the Buildx plugin",
        "Write the Alpine Docker daemon config",
        "Start and enable the Docker daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        openrc.service,
    ]
    assert requests[0].kwargs["packages"] == ALPINE_BUILDX_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["content"] == ALPINE_DAEMON_CONFIG
    assert requests[1].kwargs["dest"] == ALPINE_DAEMON_CONFIG_PATH
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["service"] == "docker"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Record Docker storage state",
        "Snapshot the Alpine Docker daemon config",
    ]


async def test_alpine_deprovision_stops_service_removes_apk_and_restores():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            "docker": ["27.3.1-r0"],
            "docker-cli-buildx": ["0.17.1-r0"],
        },
        openrc_service_states={"default": {"docker": "started"}},
        openrc_runlevels={"default": ["docker"]},
        shell_results={
            doas(SOCKET_QUIESCE_COMMAND): OK,
            doas(ALPINE_DAEMON_RESTORE_COMMAND): OK,
            doas(STORAGE_CLEANUP_COMMAND): OK,
            doas(UNIT_STATE_RESET_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert "docker" not in host.openrc_service_states.get("default", {})
    assert "docker" not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [
        doas(SOCKET_QUIESCE_COMMAND),
        doas(ALPINE_DAEMON_RESTORE_COMMAND),
        doas(STORAGE_CLEANUP_COMMAND),
        doas(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable the Docker daemon",
        "Remove Docker and the Buildx plugin",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    assert requests[0].kwargs["service"] == "docker"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_BUILDX_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Quiesce the Docker systemd units",
        "Restore the Alpine Docker daemon config",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]


# --- shell failures -----------------------------------------------------------


async def test_failed_storage_record_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_STATE_RECORD_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "disk on fire",
            }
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
    assert error.command == STORAGE_STATE_RECORD_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "disk on fire"
    assert host.apt_packages == {}
    assert host.services == {}
    assert host.ran_shells == [sudo(STORAGE_STATE_RECORD_COMMAND)]


async def test_failed_alpine_daemon_backup_raises_before_install():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(STORAGE_STATE_RECORD_COMMAND): OK,
            doas(ALPINE_DAEMON_BACKUP_COMMAND): {
                "exit_status": 5,
                "stdout": "",
                "stderr": "no space left on device",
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
    assert error.command == ALPINE_DAEMON_BACKUP_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "no space left on device"
    assert host.apk_packages == {}
    assert ALPINE_DAEMON_CONFIG_PATH not in host.remote_files
    assert host.ran_shells == [
        doas(STORAGE_STATE_RECORD_COMMAND),
        doas(ALPINE_DAEMON_BACKUP_COMMAND),
    ]


async def test_failed_alpine_daemon_restore_raises_before_cleanup():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            "docker": ["27.3.1-r0"],
            "docker-cli-buildx": ["0.17.1-r0"],
        },
        openrc_service_states={"default": {"docker": "started"}},
        openrc_runlevels={"default": ["docker"]},
        shell_results={
            doas(SOCKET_QUIESCE_COMMAND): OK,
            doas(ALPINE_DAEMON_RESTORE_COMMAND): {
                "exit_status": 7,
                "stdout": "",
                "stderr": "restore broke",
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
    assert error.command == ALPINE_DAEMON_RESTORE_COMMAND
    assert error.exit_status == 7
    assert error.stderr == "restore broke"
    assert host.apk_packages == {}
    assert "docker" not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [
        doas(SOCKET_QUIESCE_COMMAND),
        doas(ALPINE_DAEMON_RESTORE_COMMAND),
    ]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(BuildxProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(STORAGE_STATE_RECORD_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_BUILDX_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine and the Buildx plugin",
        "Start and enable the Docker daemon",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(BuildxProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={name: ["26.0.0-1.el9"] for name in REDHAT_BUILDX_PACKAGES},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(SOCKET_QUIESCE_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(UNIT_STATE_RESET_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert DNF_REPO_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Remove Docker Engine and the Buildx plugin",
        "Remove the Docker CE repository",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        BuildxProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(STORAGE_STATE_RECORD_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_BUILDX_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine and the Buildx plugin",
        "Start and enable the Docker daemon",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(BuildxProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = BuildxProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        BuildxProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_stops_at_first_action_barrier_without_applying():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert host.ran_shells == []
    assert planned_requests(report) == []
    records = host_records(report)
    assert len(records) == 1
    barrier = records[0]
    assert barrier.unknown is True
    assert isinstance(barrier.barrier, ActionRequest)
    assert barrier.barrier.kwargs["command"] == STORAGE_STATE_RECORD_COMMAND


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_supported_families_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")


def test_redhat_repo_definition_is_shared_with_podman():
    podman_module = importlib.import_module("reemote.provision.podman.provision")
    assert DNF_REPO_ID == "reemote-podman-docker-ce"
    assert DNF_REPO_ID is podman_module.DNF_REPO_ID
    assert DNF_REPO_BASEURL is podman_module.DNF_REPO_BASEURL
    assert DNF_REPO_DESCRIPTION is podman_module.DNF_REPO_DESCRIPTION
    assert DNF_REPO_GPGKEY is podman_module.DNF_REPO_GPGKEY
    assert DNF_REPO_PATH == "/etc/yum.repos.d/reemote-podman-docker-ce.repo"
