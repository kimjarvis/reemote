# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``docker_compose_v2.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.provision.docker_compose_v2 import DockerComposeV2ProvisionVars
from reemote.provision.docker_compose_v2 import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.docker_compose_v2.provision")

PROVISION_ROLE = "docker_compose_v2.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
BECOME_METHODS = provision_module.BECOME_METHODS
UBUNTU_DOCKER_COMPOSE_PACKAGES = provision_module.UBUNTU_DOCKER_COMPOSE_PACKAGES
REDHAT_DOCKER_COMPOSE_PACKAGES = provision_module.REDHAT_DOCKER_COMPOSE_PACKAGES
ALPINE_DOCKER_COMPOSE_PACKAGES = provision_module.ALPINE_DOCKER_COMPOSE_PACKAGES
DNF_REPO_ID = provision_module.DNF_REPO_ID
DNF_REPO_BASEURL = provision_module.DNF_REPO_BASEURL
DNF_REPO_DESCRIPTION = provision_module.DNF_REPO_DESCRIPTION
DNF_REPO_GPGKEY = provision_module.DNF_REPO_GPGKEY
DNF_REPO_PATH = f"/etc/yum.repos.d/{DNF_REPO_ID}.repo"
ALPINE_DAEMON_CONFIG_PATH = provision_module.ALPINE_DAEMON_CONFIG_PATH
ALPINE_DAEMON_CONFIG = provision_module.ALPINE_DAEMON_CONFIG
ALPINE_DAEMON_BACKUP_COMMAND = provision_module.ALPINE_DAEMON_BACKUP_COMMAND
ALPINE_DAEMON_RESTORE_COMMAND = provision_module.ALPINE_DAEMON_RESTORE_COMMAND
PROJECT_DOWN_COMMAND = provision_module.PROJECT_DOWN_COMMAND
PROJECT_STATE_RECORD_COMMAND = provision_module.PROJECT_STATE_RECORD_COMMAND
PROJECT_CLEANUP_COMMAND = provision_module.PROJECT_CLEANUP_COMMAND
SEED_PROJECT_COMMAND = provision_module.SEED_PROJECT_COMMAND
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
        DockerComposeV2ProvisionVars,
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


def assert_shell_barriers(report, expected: list[tuple[str, str]]) -> None:
    """The host parked on exactly these elevated shell actions, in order."""
    records = [record for record in host_records(report) if record.barrier]
    assert len(records) == len(expected)
    for record, (command, tool) in zip(records, expected):
        barrier = record.barrier
        assert isinstance(barrier, ActionRequest)
        assert barrier.action_cls is Shell
        assert barrier.kwargs["command"] == command
        for name in ("sudo", "doas", "su"):
            assert barrier.kwargs.get(name, False) is (name == tool)


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


# --- Ubuntu -------------------------------------------------------------------


async def test_ubuntu_install_records_state_installs_and_starts_docker():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_STATE_RECORD_COMMAND): OK,
            sudo(PROJECT_STATE_RECORD_COMMAND): OK,
            sudo(SEED_PROJECT_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(STORAGE_STATE_RECORD_COMMAND),
        sudo(PROJECT_STATE_RECORD_COMMAND),
        sudo(SEED_PROJECT_COMMAND),
    ]
    assert set(host.apt_packages) == set(UBUNTU_DOCKER_COMPOSE_PACKAGES)
    assert host.services["docker.service"] == "active"
    assert "docker.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install Docker Engine, Compose v2 and Buildx",
        "Start and enable the Docker daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, systemd.service]
    assert requests[0].kwargs["packages"] == UBUNTU_DOCKER_COMPOSE_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "docker"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Record Docker storage state",
        "Record the demo project state",
        "Seed the demo Compose project",
    ]
    assert_shell_barriers(
        report,
        [
            (STORAGE_STATE_RECORD_COMMAND, "sudo"),
            (PROJECT_STATE_RECORD_COMMAND, "sudo"),
            (SEED_PROJECT_COMMAND, "sudo"),
        ],
    )


async def test_ubuntu_deprovision_tears_down_project_quiesces_purges_and_resets():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={
            name: ["1.0-1"] for name in UBUNTU_DOCKER_COMPOSE_PACKAGES
        },
        services={"docker.service": "active"},
        enabled_services={"docker.service"},
        shell_results={
            sudo(PROJECT_DOWN_COMMAND): OK,
            sudo(PROJECT_CLEANUP_COMMAND): OK,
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
        sudo(PROJECT_DOWN_COMMAND),
        sudo(PROJECT_CLEANUP_COMMAND),
        sudo(SOCKET_QUIESCE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
        sudo(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove Docker Engine, Compose v2 and Buildx",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == UBUNTU_DOCKER_COMPOSE_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["purge"] is True
    assert_elevated_by(requests[0], "sudo")
    assert barrier_names(report) == [
        "Stop the demo Compose project",
        "Remove the seeded demo project files",
        "Quiesce the Docker systemd units",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]
    assert_shell_barriers(
        report,
        [
            (PROJECT_DOWN_COMMAND, "sudo"),
            (PROJECT_CLEANUP_COMMAND, "sudo"),
            (SOCKET_QUIESCE_COMMAND, "sudo"),
            (STORAGE_CLEANUP_COMMAND, "sudo"),
            (UNIT_STATE_RESET_COMMAND, "sudo"),
        ],
    )


# --- RedHat -------------------------------------------------------------------


async def test_redhat_install_adds_repo_installs_ce_and_starts_docker():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_STATE_RECORD_COMMAND): OK,
            sudo(PROJECT_STATE_RECORD_COMMAND): OK,
            sudo(SEED_PROJECT_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(STORAGE_STATE_RECORD_COMMAND),
        sudo(PROJECT_STATE_RECORD_COMMAND),
        sudo(SEED_PROJECT_COMMAND),
    ]
    assert set(host.packages) == set(REDHAT_DOCKER_COMPOSE_PACKAGES)
    assert set(host.apt_packages) == set()
    assert host.services["docker.service"] == "active"
    assert "docker.service" in host.enabled_services
    assert DNF_REPO_PATH in host.remote_files
    repo_text = host.remote_files[DNF_REPO_PATH].decode("utf-8")
    assert f"[{DNF_REPO_ID}]" in repo_text
    assert f"baseurl={DNF_REPO_BASEURL}" in repo_text
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine, Compose v2 and Buildx",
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
    assert requests[1].kwargs["packages"] == REDHAT_DOCKER_COMPOSE_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["service"] == "docker"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Record Docker storage state",
        "Record the demo project state",
        "Seed the demo Compose project",
    ]
    assert_shell_barriers(
        report,
        [
            (STORAGE_STATE_RECORD_COMMAND, "sudo"),
            (PROJECT_STATE_RECORD_COMMAND, "sudo"),
            (SEED_PROJECT_COMMAND, "sudo"),
        ],
    )


async def test_redhat_deprovision_removes_packages_then_repo():
    inventory = make_inventory("RedHat")
    packages = {name: ["26.0.0-1.el9"] for name in REDHAT_DOCKER_COMPOSE_PACKAGES}
    host = make_host(
        inventory[0],
        packages=packages,
        services={"docker.service": "active"},
        enabled_services={"docker.service"},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(PROJECT_DOWN_COMMAND): OK,
            sudo(PROJECT_CLEANUP_COMMAND): OK,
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
        sudo(PROJECT_DOWN_COMMAND),
        sudo(PROJECT_CLEANUP_COMMAND),
        sudo(SOCKET_QUIESCE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
        sudo(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove Docker Engine, Compose v2 and Buildx",
        "Remove the Docker CE repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, dnf.repo]
    assert requests[0].kwargs["packages"] == REDHAT_DOCKER_COMPOSE_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["src"] == DNF_REPO_ID
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Stop the demo Compose project",
        "Remove the seeded demo project files",
        "Quiesce the Docker systemd units",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]
    assert_shell_barriers(
        report,
        [
            (PROJECT_DOWN_COMMAND, "sudo"),
            (PROJECT_CLEANUP_COMMAND, "sudo"),
            (SOCKET_QUIESCE_COMMAND, "sudo"),
            (STORAGE_CLEANUP_COMMAND, "sudo"),
            (UNIT_STATE_RESET_COMMAND, "sudo"),
        ],
    )


# --- Alpine -------------------------------------------------------------------


async def test_alpine_install_snapshots_config_installs_and_starts_openrc():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(STORAGE_STATE_RECORD_COMMAND): OK,
            doas(PROJECT_STATE_RECORD_COMMAND): OK,
            doas(ALPINE_DAEMON_BACKUP_COMMAND): OK,
            doas(SEED_PROJECT_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        doas(STORAGE_STATE_RECORD_COMMAND),
        doas(PROJECT_STATE_RECORD_COMMAND),
        doas(ALPINE_DAEMON_BACKUP_COMMAND),
        doas(SEED_PROJECT_COMMAND),
    ]
    assert set(host.apk_packages) == set(ALPINE_DOCKER_COMPOSE_PACKAGES)
    assert host.remote_files[ALPINE_DAEMON_CONFIG_PATH] == (
        ALPINE_DAEMON_CONFIG.encode("utf-8")
    )
    assert ALPINE_DAEMON_CONFIG_PATH in host.existing_files
    assert host.file_stats[ALPINE_DAEMON_CONFIG_PATH]["mode"] == 644
    assert host.openrc_service_states["default"]["docker"] == "started"
    assert "docker" in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install Docker, Compose v2 and Buildx",
        "Write the Alpine Docker daemon config",
        "Start and enable the Docker daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        openrc.service,
    ]
    assert requests[0].kwargs["packages"] == ALPINE_DOCKER_COMPOSE_PACKAGES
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
        "Record the demo project state",
        "Snapshot the Alpine Docker daemon config",
        "Seed the demo Compose project",
    ]
    assert_shell_barriers(
        report,
        [
            (STORAGE_STATE_RECORD_COMMAND, "doas"),
            (PROJECT_STATE_RECORD_COMMAND, "doas"),
            (ALPINE_DAEMON_BACKUP_COMMAND, "doas"),
            (SEED_PROJECT_COMMAND, "doas"),
        ],
    )


async def test_alpine_deprovision_stops_service_removes_apk_and_restores():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            name: ["1.0-r0"] for name in ALPINE_DOCKER_COMPOSE_PACKAGES
        },
        openrc_service_states={"default": {"docker": "started"}},
        openrc_runlevels={"default": ["docker"]},
        shell_results={
            doas(PROJECT_DOWN_COMMAND): OK,
            doas(PROJECT_CLEANUP_COMMAND): OK,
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
        doas(PROJECT_DOWN_COMMAND),
        doas(PROJECT_CLEANUP_COMMAND),
        doas(SOCKET_QUIESCE_COMMAND),
        doas(ALPINE_DAEMON_RESTORE_COMMAND),
        doas(STORAGE_CLEANUP_COMMAND),
        doas(UNIT_STATE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable the Docker daemon",
        "Remove Docker, Compose v2 and Buildx",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    assert requests[0].kwargs["service"] == "docker"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_DOCKER_COMPOSE_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Stop the demo Compose project",
        "Remove the seeded demo project files",
        "Quiesce the Docker systemd units",
        "Restore the Alpine Docker daemon config",
        "Clean up Docker storage recorded at provision time",
        "Reset Docker unit state",
    ]
    assert_shell_barriers(
        report,
        [
            (PROJECT_DOWN_COMMAND, "doas"),
            (PROJECT_CLEANUP_COMMAND, "doas"),
            (SOCKET_QUIESCE_COMMAND, "doas"),
            (ALPINE_DAEMON_RESTORE_COMMAND, "doas"),
            (STORAGE_CLEANUP_COMMAND, "doas"),
            (UNIT_STATE_RESET_COMMAND, "doas"),
        ],
    )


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
            doas(PROJECT_STATE_RECORD_COMMAND): OK,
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
    assert ALPINE_DAEMON_CONFIG_PATH not in host.existing_files
    assert host.ran_shells == [
        doas(STORAGE_STATE_RECORD_COMMAND),
        doas(PROJECT_STATE_RECORD_COMMAND),
        doas(ALPINE_DAEMON_BACKUP_COMMAND),
    ]


async def test_failed_deprovision_storage_cleanup_raises_before_unit_reset():
    inventory = make_inventory("RedHat")
    packages = {name: ["26.0.0-1.el9"] for name in REDHAT_DOCKER_COMPOSE_PACKAGES}
    host = make_host(
        inventory[0],
        packages=packages,
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(PROJECT_DOWN_COMMAND): OK,
            sudo(PROJECT_CLEANUP_COMMAND): OK,
            sudo(SOCKET_QUIESCE_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): {
                "exit_status": 7,
                "stdout": "",
                "stderr": "cleanup broke",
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
    assert error.command == STORAGE_CLEANUP_COMMAND
    assert error.exit_status == 7
    assert error.stderr == "cleanup broke"
    assert host.packages == {}
    assert DNF_REPO_PATH not in host.remote_files
    assert host.ran_shells == [
        sudo(PROJECT_DOWN_COMMAND),
        sudo(PROJECT_CLEANUP_COMMAND),
        sudo(SOCKET_QUIESCE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
    ]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(DockerComposeV2ProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_STATE_RECORD_COMMAND): OK,
            sudo(PROJECT_STATE_RECORD_COMMAND): OK,
            sudo(SEED_PROJECT_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_DOCKER_COMPOSE_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine, Compose v2 and Buildx",
        "Start and enable the Docker daemon",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(DockerComposeV2ProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={name: ["26.0.0-1.el9"] for name in REDHAT_DOCKER_COMPOSE_PACKAGES},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(PROJECT_DOWN_COMMAND): OK,
            sudo(PROJECT_CLEANUP_COMMAND): OK,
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
        "Remove Docker Engine, Compose v2 and Buildx",
        "Remove the Docker CE repository",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        DockerComposeV2ProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_STATE_RECORD_COMMAND): OK,
            sudo(PROJECT_STATE_RECORD_COMMAND): OK,
            sudo(SEED_PROJECT_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_DOCKER_COMPOSE_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install Docker Engine, Compose v2 and Buildx",
        "Start and enable the Docker daemon",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(DockerComposeV2ProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = DockerComposeV2ProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        DockerComposeV2ProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_stops_at_first_action_barrier_without_preview_barriers():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=False,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert host.ran_shells == []
    assert planned_requests(report) == []
    assert report.merged().log == []
    records = host_records(report)
    assert len(records) == 1
    barrier = records[0]
    assert barrier.unknown is True
    assert isinstance(barrier.barrier, ActionRequest)
    assert barrier.barrier.action_cls is Shell
    assert barrier.barrier.kwargs["command"] == STORAGE_STATE_RECORD_COMMAND
    assert barrier.barrier.kwargs.get("sudo") is True
    assert "doas" not in barrier.barrier.kwargs


async def test_dry_preview_assumes_action_barriers_and_plans_downstream():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert host.ran_shells == []
    assert report.merged().log == []
    planned = [record for record in host_records(report) if record.planned]
    assert [record.planned.request.name for record in planned] == [
        "Install Docker Engine, Compose v2 and Buildx",
        "Start and enable the Docker daemon",
    ]
    assert [record.planned.request.func for record in planned] == [
        apt.packages,
        systemd.service,
    ]
    assert [record.estimated for record in planned] == [True, True]
    assert_shell_barriers(
        report,
        [
            (STORAGE_STATE_RECORD_COMMAND, "sudo"),
            (PROJECT_STATE_RECORD_COMMAND, "sudo"),
            (SEED_PROJECT_COMMAND, "sudo"),
        ],
    )
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [record.barrier.name for record in action_records] == [
        "Record Docker storage state",
        "Record the demo project state",
        "Seed the demo Compose project",
    ]
    assert [record.estimated for record in action_records] == [False, True, True]
    assert all(
        record.assumed is True
        and record.unknown is False
        and record.outcome == {"exit_status": 0, "stdout": "", "stderr": ""}
        for record in action_records
    )


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("family", ["Archlinux", "Debian"])
def test_family_guard_returns_before_first_yield(family, present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []


def test_supported_families_and_helpers_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert BECOME_METHODS == {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
    assert provision_module._privilege("Ubuntu") == {"sudo": True}
    assert provision_module._privilege("RedHat") == {"sudo": True}
    assert provision_module._privilege("Alpine") == {"doas": True}
    assert provision_module.PROJECT_DIRECTORY == "/srv/app"
    assert "/srv/app/compose.yaml" in SEED_PROJECT_COMMAND


def test_redhat_repo_definition_is_shared_with_podman():
    podman_module = importlib.import_module("reemote.provision.podman.provision")
    assert DNF_REPO_ID == "reemote-podman-docker-ce"
    assert DNF_REPO_ID is podman_module.DNF_REPO_ID
    assert DNF_REPO_BASEURL is podman_module.DNF_REPO_BASEURL
    assert DNF_REPO_DESCRIPTION is podman_module.DNF_REPO_DESCRIPTION
    assert DNF_REPO_GPGKEY is podman_module.DNF_REPO_GPGKEY
    assert DNF_REPO_PATH == "/etc/yum.repos.d/reemote-podman-docker-ce.repo"
