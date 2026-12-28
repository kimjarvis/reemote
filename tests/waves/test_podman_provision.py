# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``podman.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.provision.podman import PodmanProvisionVars
from reemote.provision.podman import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.podman.provision")

PROVISION_ROLE = "podman.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
BECOME_METHODS = provision_module.BECOME_METHODS
UBUNTU_PACKAGES = provision_module.UBUNTU_PACKAGES
REDHAT_PACKAGES = provision_module.REDHAT_PACKAGES
ALPINE_PACKAGES = provision_module.ALPINE_PACKAGES
DNF_REPO_ID = provision_module.DNF_REPO_ID
DNF_REPO_BASEURL = provision_module.DNF_REPO_BASEURL
DNF_REPO_DESCRIPTION = provision_module.DNF_REPO_DESCRIPTION
DNF_REPO_GPGKEY = provision_module.DNF_REPO_GPGKEY
DNF_REPO_PATH = f"/etc/yum.repos.d/{DNF_REPO_ID}.repo"
ALPINE_FIREWALL_CONFIG = provision_module.ALPINE_FIREWALL_CONFIG
ALPINE_FIREWALL_CONFIG_PATH = provision_module.ALPINE_FIREWALL_CONFIG_PATH
STORAGE_SETUP_COMMAND = provision_module.STORAGE_SETUP_COMMAND
SEED_CONTEXTS_COMMAND = provision_module.SEED_CONTEXTS_COMMAND
CONTEXT_CLEANUP_COMMAND = provision_module.CONTEXT_CLEANUP_COMMAND
ALPINE_FIREWALL_CLEANUP_COMMAND = provision_module.ALPINE_FIREWALL_CLEANUP_COMMAND
STORAGE_CONFIG_TEARDOWN_COMMAND = provision_module.STORAGE_CONFIG_TEARDOWN_COMMAND
STORAGE_CLEANUP_COMMAND = provision_module.STORAGE_CLEANUP_COMMAND
MODPROBE_REMOVE_OVERLAY_COMMAND = provision_module.MODPROBE_REMOVE_OVERLAY_COMMAND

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
        PodmanProvisionVars,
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


async def test_ubuntu_install_packages_starts_socket_and_runs_feeder_shells():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): OK,
            sudo(SEED_CONTEXTS_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert host.services["podman.socket"] == "active"
    assert "podman.socket" in host.enabled_services
    assert host.ran_shells == [
        sudo(STORAGE_SETUP_COMMAND),
        sudo(SEED_CONTEXTS_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Install podman and docker-compose-v2",
        "Start and enable the Podman API socket",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, systemd.service]
    assert requests[0].kwargs["packages"] == UBUNTU_PACKAGES
    assert requests[0].kwargs["no_recommends"] is True
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "podman.socket"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Set up the Podman storage driver",
        "Seed the demo Podman contexts",
    ]
    assert_shell_barriers(
        report,
        [
            (STORAGE_SETUP_COMMAND, "sudo"),
            (SEED_CONTEXTS_COMMAND, "sudo"),
        ],
    )


async def test_ubuntu_deprovision_cleans_stops_and_purges():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: ["1.0-1"] for name in UBUNTU_PACKAGES},
        services={"podman.socket": "active"},
        enabled_services={"podman.socket"},
        shell_results={
            sudo(CONTEXT_CLEANUP_COMMAND): OK,
            sudo(STORAGE_CONFIG_TEARDOWN_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(MODPROBE_REMOVE_OVERLAY_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services["podman.socket"] != "active"
    assert "podman.socket" not in host.enabled_services
    assert host.ran_shells == [
        sudo(CONTEXT_CLEANUP_COMMAND),
        sudo(STORAGE_CONFIG_TEARDOWN_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
        sudo(MODPROBE_REMOVE_OVERLAY_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable the Podman API socket",
        "Remove podman and docker-compose-v2",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, apt.packages]
    assert requests[0].kwargs["service"] == "podman.socket"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == UBUNTU_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Remove the seeded demo Podman contexts",
        "Restore the saved storage configuration",
        "Clean up Podman runtime storage",
        "Unload the overlay kernel module",
    ]
    assert_shell_barriers(
        report,
        [
            (CONTEXT_CLEANUP_COMMAND, "sudo"),
            (STORAGE_CONFIG_TEARDOWN_COMMAND, "sudo"),
            (STORAGE_CLEANUP_COMMAND, "sudo"),
            (MODPROBE_REMOVE_OVERLAY_COMMAND, "sudo"),
        ],
    )


# --- RedHat -------------------------------------------------------------------


async def test_redhat_install_adds_repo_installs_and_starts_socket():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): OK,
            sudo(SEED_CONTEXTS_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_PACKAGES)
    assert set(host.apt_packages) == set()
    assert host.services["podman.socket"] == "active"
    assert "podman.socket" in host.enabled_services
    assert DNF_REPO_PATH in host.remote_files
    repo_text = host.remote_files[DNF_REPO_PATH].decode("utf-8")
    assert f"[{DNF_REPO_ID}]" in repo_text
    assert f"baseurl={DNF_REPO_BASEURL}" in repo_text
    assert host.ran_shells == [
        sudo(STORAGE_SETUP_COMMAND),
        sudo(SEED_CONTEXTS_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install podman and docker-compose-plugin",
        "Start and enable the Podman API socket",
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
    assert requests[1].kwargs["packages"] == REDHAT_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["service"] == "podman.socket"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert_shell_barriers(
        report,
        [
            (STORAGE_SETUP_COMMAND, "sudo"),
            (SEED_CONTEXTS_COMMAND, "sudo"),
        ],
    )


async def test_redhat_deprovision_stops_removes_packages_then_repo():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={name: ["5.0.0-1.el9"] for name in REDHAT_PACKAGES},
        services={"podman.socket": "active"},
        enabled_services={"podman.socket"},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(CONTEXT_CLEANUP_COMMAND): OK,
            sudo(STORAGE_CONFIG_TEARDOWN_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(MODPROBE_REMOVE_OVERLAY_COMMAND): OK,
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
    assert request_names(report, "host1") == [
        "Stop and disable the Podman API socket",
        "Remove podman and docker-compose-plugin",
        "Remove the Docker CE repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
        dnf.repo,
    ]
    assert requests[0].kwargs["service"] == "podman.socket"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == REDHAT_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["src"] == DNF_REPO_ID
    assert requests[2].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")


# --- Alpine -------------------------------------------------------------------


async def test_alpine_install_packages_writes_dropin_and_starts_openrc():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={
            doas(STORAGE_SETUP_COMMAND): OK,
            doas(SEED_CONTEXTS_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_PACKAGES)
    assert host.remote_files[ALPINE_FIREWALL_CONFIG_PATH] == (
        ALPINE_FIREWALL_CONFIG.encode("utf-8")
    )
    assert ALPINE_FIREWALL_CONFIG_PATH in host.existing_files
    assert host.file_stats[ALPINE_FIREWALL_CONFIG_PATH]["mode"] == 644
    assert host.openrc_service_states["default"]["podman"] == "started"
    assert "podman" in host.openrc_runlevels["default"]
    assert host.ran_shells == [
        doas(STORAGE_SETUP_COMMAND),
        doas(SEED_CONTEXTS_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Install podman, nftables and docker-cli-compose",
        "Select nftables as Podman's firewall driver",
        "Start and enable the Podman API service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        openrc.service,
    ]
    assert requests[0].kwargs["packages"] == ALPINE_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["content"] == ALPINE_FIREWALL_CONFIG
    assert requests[1].kwargs["dest"] == ALPINE_FIREWALL_CONFIG_PATH
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["service"] == "podman"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")
    assert_shell_barriers(
        report,
        [
            (STORAGE_SETUP_COMMAND, "doas"),
            (SEED_CONTEXTS_COMMAND, "doas"),
        ],
    )


async def test_alpine_deprovision_removes_dropin_stops_service_and_removes_apk():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={name: ["5.0.0-r0"] for name in ALPINE_PACKAGES},
        openrc_service_states={"default": {"podman": "started"}},
        openrc_runlevels={"default": ["podman"]},
        shell_results={
            doas(CONTEXT_CLEANUP_COMMAND): OK,
            doas(ALPINE_FIREWALL_CLEANUP_COMMAND): OK,
            doas(STORAGE_CONFIG_TEARDOWN_COMMAND): OK,
            doas(STORAGE_CLEANUP_COMMAND): OK,
            doas(MODPROBE_REMOVE_OVERLAY_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert "podman" not in host.openrc_service_states.get("default", {})
    assert "podman" not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [
        doas(CONTEXT_CLEANUP_COMMAND),
        doas(ALPINE_FIREWALL_CLEANUP_COMMAND),
        doas(STORAGE_CONFIG_TEARDOWN_COMMAND),
        doas(STORAGE_CLEANUP_COMMAND),
        doas(MODPROBE_REMOVE_OVERLAY_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable the Podman API service",
        "Remove podman, nftables and docker-cli-compose",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    assert requests[0].kwargs["service"] == "podman"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Remove the seeded demo Podman contexts",
        "Remove the Alpine firewall drop-in",
        "Restore the saved storage configuration",
        "Clean up Podman runtime storage",
        "Unload the overlay kernel module",
    ]
    assert_shell_barriers(
        report,
        [
            (CONTEXT_CLEANUP_COMMAND, "doas"),
            (ALPINE_FIREWALL_CLEANUP_COMMAND, "doas"),
            (STORAGE_CONFIG_TEARDOWN_COMMAND, "doas"),
            (STORAGE_CLEANUP_COMMAND, "doas"),
            (MODPROBE_REMOVE_OVERLAY_COMMAND, "doas"),
        ],
    )


# --- shell failures -----------------------------------------------------------


async def test_failed_storage_setup_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "storage setup broke",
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
    assert error.command == STORAGE_SETUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "storage setup broke"
    assert host.ran_shells == [sudo(STORAGE_SETUP_COMMAND)]


async def test_failed_seed_contexts_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): OK,
            sudo(SEED_CONTEXTS_COMMAND): {
                "exit_status": 4,
                "stdout": "",
                "stderr": "srv read-only",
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
    assert error.command == SEED_CONTEXTS_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "srv read-only"
    assert host.ran_shells == [
        sudo(STORAGE_SETUP_COMMAND),
        sudo(SEED_CONTEXTS_COMMAND),
    ]


async def test_failed_storage_cleanup_raises_before_overlay_unload():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={name: ["5.0.0-1.el9"] for name in REDHAT_PACKAGES},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(CONTEXT_CLEANUP_COMMAND): OK,
            sudo(STORAGE_CONFIG_TEARDOWN_COMMAND): OK,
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
    assert host.ran_shells == [
        sudo(CONTEXT_CLEANUP_COMMAND),
        sudo(STORAGE_CONFIG_TEARDOWN_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
    ]


async def test_failed_alpine_firewall_cleanup_raises_before_package_removal():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={name: ["5.0.0-r0"] for name in ALPINE_PACKAGES},
        shell_results={
            doas(CONTEXT_CLEANUP_COMMAND): OK,
            doas(ALPINE_FIREWALL_CLEANUP_COMMAND): {
                "exit_status": 6,
                "stdout": "",
                "stderr": "drop-in busy",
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
    assert error.command == ALPINE_FIREWALL_CLEANUP_COMMAND
    assert error.exit_status == 6
    assert error.stderr == "drop-in busy"
    assert set(host.apk_packages) == set(ALPINE_PACKAGES)
    assert host.ran_shells == [
        doas(CONTEXT_CLEANUP_COMMAND),
        doas(ALPINE_FIREWALL_CLEANUP_COMMAND),
    ]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(PodmanProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): OK,
            sudo(SEED_CONTEXTS_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install podman and docker-compose-plugin",
        "Start and enable the Podman API socket",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(PodmanProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={name: ["5.0.0-1.el9"] for name in REDHAT_PACKAGES},
        remote_files={DNF_REPO_PATH: f"[{DNF_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={DNF_REPO_PATH},
        shell_results={
            sudo(CONTEXT_CLEANUP_COMMAND): OK,
            sudo(STORAGE_CONFIG_TEARDOWN_COMMAND): OK,
            sudo(STORAGE_CLEANUP_COMMAND): OK,
            sudo(MODPROBE_REMOVE_OVERLAY_COMMAND): OK,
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
        "Stop and disable the Podman API socket",
        "Remove podman and docker-compose-plugin",
        "Remove the Docker CE repository",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        PodmanProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={
            sudo(STORAGE_SETUP_COMMAND): OK,
            sudo(SEED_CONTEXTS_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_PACKAGES)
    assert request_names(report, "host1") == [
        "Add the Docker CE repository",
        "Install podman and docker-compose-plugin",
        "Start and enable the Podman API socket",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(PodmanProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = PodmanProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        PodmanProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_plans_packages_and_stops_at_first_shell_barrier():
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
    assert [request.name for request in planned_requests(report)] == [
        "Install podman and docker-compose-v2",
        "Start and enable the Podman API socket",
    ]
    records = host_records(report)
    last = records[-1]
    assert last.unknown is True
    assert isinstance(last.barrier, ActionRequest)
    assert last.barrier.action_cls is Shell
    assert last.barrier.kwargs["command"] == STORAGE_SETUP_COMMAND
    assert last.barrier.kwargs.get("sudo") is True
    assert "doas" not in last.barrier.kwargs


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
    assert provision_module.ALPINE_FIREWALL_CONFIG_PATH == (
        "/etc/containers/containers.conf.d/reemote-podman-nftables.conf"
    )
    assert "/srv/reemote-build" in SEED_CONTEXTS_COMMAND
    assert "/srv/reemote-compose" in SEED_CONTEXTS_COMMAND


def test_docker_ce_repo_definition_is_the_shared_podman_id():
    assert DNF_REPO_ID == "reemote-podman-docker-ce"
    assert DNF_REPO_BASEURL == (
        "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
    )
    assert DNF_REPO_DESCRIPTION == "Docker CE Stable - $basearch"
    assert DNF_REPO_GPGKEY == "https://download.docker.com/linux/centos/gpg"
