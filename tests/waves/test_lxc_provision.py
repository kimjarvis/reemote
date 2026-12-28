# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``lxc.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf, lxc, server, systemd
from reemote.provision.lxc import LxcProvisionVars
from reemote.provision.lxc import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.lxc.provision")

PROVISION_ROLE = "lxc.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
UBUNTU_PACKAGES = provision_module.UBUNTU_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
REDHAT_PACKAGES = provision_module.REDHAT_PACKAGES
BRIDGE_UNIT = provision_module.BRIDGE_UNIT
BRIDGE_PROBE_COMMAND = provision_module.BRIDGE_PROBE_COMMAND
BRIDGE_SETUP_COMMAND = provision_module.BRIDGE_SETUP_COMMAND
LXC_NET_PROBE = provision_module.LXC_NET_PROBE
FIXTURE_CONTAINER = provision_module.FIXTURE_CONTAINER
FIXTURE_TEMPLATE = provision_module.FIXTURE_TEMPLATE
FIXTURE_TEMPLATE_ARGS = provision_module.FIXTURE_TEMPLATE_ARGS

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
BRIDGE_UNIT_NAME = f"{BRIDGE_UNIT}.service"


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
        LxcProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
    command_paths: dict | None = None,
    elevated_lxc_containers: dict | None = None,
    elevated_lxc_snapshots: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.command_paths = command_paths or {}
    host.elevated_lxc_containers = elevated_lxc_containers or {}
    host.elevated_lxc_snapshots = elevated_lxc_snapshots or {}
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


async def test_ubuntu_install_installs_packages_starts_bridge_and_ensures_container():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={sudo(BRIDGE_PROBE_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert host.services[BRIDGE_UNIT_NAME] == "active"
    assert BRIDGE_UNIT_NAME in host.enabled_services
    assert host.ran_shells == [sudo(BRIDGE_PROBE_COMMAND)]
    assert host.elevated_lxc_containers[FIXTURE_CONTAINER]["state"] == "RUNNING"
    assert request_names(report) == [
        "Install classic LXC",
        "Start the LXC bridge",
        f"Ensure {FIXTURE_CONTAINER}",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.packages,
        systemd.service,
        lxc.container,
    ]
    assert requests[0].kwargs["packages"] == UBUNTU_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == BRIDGE_UNIT
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    assert requests[2].kwargs["container_name"] == FIXTURE_CONTAINER
    assert requests[2].kwargs["template"] == FIXTURE_TEMPLATE
    assert requests[2].kwargs["template_args"] == FIXTURE_TEMPLATE_ARGS
    assert requests[2].kwargs["running"] is True
    assert "present" not in requests[2].kwargs
    for request in requests:
        assert_elevated_by(request)
    assert barrier_names(report) == ["Probe the LXC bridge"]
    barrier = next(record.barrier for record in host_records(report) if record.barrier)
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == BRIDGE_PROBE_COMMAND
    assert barrier.kwargs.get("sudo") is True


async def test_ubuntu_install_runs_bridge_setup_script_when_bridge_is_missing():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(BRIDGE_PROBE_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "",
            },
            sudo(BRIDGE_SETUP_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(BRIDGE_PROBE_COMMAND),
        sudo(BRIDGE_SETUP_COMMAND),
    ]
    assert barrier_names(report) == [
        "Probe the LXC bridge",
        "Start the LXC bridge script",
    ]
    assert host.elevated_lxc_containers[FIXTURE_CONTAINER]["state"] == "RUNNING"
    assert request_names(report)[-1] == f"Ensure {FIXTURE_CONTAINER}"


async def test_bridge_setup_failure_raises_command_error_before_container():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(BRIDGE_PROBE_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "",
            },
            sudo(BRIDGE_SETUP_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "lxc-net failed",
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
    assert error.command == BRIDGE_SETUP_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "lxc-net failed"
    assert host.elevated_lxc_containers == {}
    assert host.ran_shells == [
        sudo(BRIDGE_PROBE_COMMAND),
        sudo(BRIDGE_SETUP_COMMAND),
    ]


# --- RedHat provisioning ------------------------------------------------------


async def test_redhat_install_probes_kernel_installs_epel_and_lxc():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(LXC_NET_PROBE): OK,
            sudo(BRIDGE_PROBE_COMMAND): OK,
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(EPEL_PACKAGES) | set(REDHAT_PACKAGES)
    assert host.ran_shells == [
        sudo(LXC_NET_PROBE),
        sudo(BRIDGE_PROBE_COMMAND),
    ]
    assert host.services[BRIDGE_UNIT_NAME] == "active"
    assert BRIDGE_UNIT_NAME in host.enabled_services
    assert host.elevated_lxc_containers[FIXTURE_CONTAINER]["state"] == "RUNNING"
    assert request_names(report) == [
        "Install EPEL repository",
        "Install classic LXC",
        "Start the LXC bridge",
        f"Ensure {FIXTURE_CONTAINER}",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        systemd.service,
        lxc.container,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["packages"] == REDHAT_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["service"] == BRIDGE_UNIT
    for request in requests:
        assert_elevated_by(request)
    assert barrier_names(report) == [
        "Probe kernel LXC bridge support",
        "Read configured DNF repositories",
        "Probe the LXC bridge",
    ]
    barriers = [
        record.barrier
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [barrier.action_cls for barrier in barriers] == [Shell, Shell]
    assert barriers[0].kwargs["command"] == LXC_NET_PROBE
    assert barriers[0].kwargs.get("sudo") is True


async def test_redhat_blocked_kernel_skips_without_error_or_requests():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(LXC_NET_PROBE): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "modprobe: FATAL: Module iptable_nat not found\n",
            },
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert host.elevated_lxc_containers == {}
    assert host.ran_shells == [sudo(LXC_NET_PROBE)]
    assert request_names(report) == []
    assert planned_requests(report) == []
    records = host_records(report)
    assert len(records) == 1
    record = records[0]
    assert isinstance(record.barrier, ActionRequest)
    assert record.barrier.name == "Probe kernel LXC bridge support"
    assert record.outcome["exit_status"] == 1


# --- Deprovisioning -----------------------------------------------------------


async def test_ubuntu_deprovision_removes_snapshots_destroys_stops_and_purges():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
        command_paths={"lxc-ls": "/usr/bin/lxc-ls"},
        elevated_lxc_containers={
            FIXTURE_CONTAINER: {
                "state": "RUNNING",
                "ipv4": "10.0.3.5",
                "autostart": "0",
            }
        },
        elevated_lxc_snapshots={FIXTURE_CONTAINER: ["snap0", "snap1"]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services[BRIDGE_UNIT_NAME] == "inactive"
    assert BRIDGE_UNIT_NAME not in host.enabled_services
    assert host.elevated_lxc_containers == {}
    assert host.elevated_lxc_snapshots == {}
    assert host.ran_shells == []
    assert request_names(report) == [
        f"Remove the snap0 snapshot of {FIXTURE_CONTAINER}",
        f"Remove the snap1 snapshot of {FIXTURE_CONTAINER}",
        f"Destroy {FIXTURE_CONTAINER}",
        "Stop the LXC bridge",
        "Remove classic LXC",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        lxc.snapshot,
        lxc.snapshot,
        lxc.container,
        systemd.service,
        apt.packages,
    ]
    assert [request.kwargs["snapshot_name"] for request in requests[:2]] == [
        "snap0",
        "snap1",
    ]
    for request in requests[:2]:
        assert request.kwargs["container_name"] == FIXTURE_CONTAINER
        assert request.kwargs["present"] is False
    assert requests[2].kwargs["container_name"] == FIXTURE_CONTAINER
    assert requests[2].kwargs["present"] is False
    assert requests[3].kwargs["service"] == BRIDGE_UNIT
    assert requests[3].kwargs["running"] is False
    assert requests[3].kwargs["enabled"] is False
    assert requests[4].kwargs["packages"] == UBUNTU_PACKAGES
    assert requests[4].kwargs["present"] is False
    assert requests[4].kwargs["purge"] is True
    for request in requests:
        assert_elevated_by(request)
    assert barrier_names(report) == [
        "Check whether the LXC tools are installed",
        "List LXC containers",
        f"List the snapshots of {FIXTURE_CONTAINER}",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [
        FactRequest,
        FactRequest,
        FactRequest,
    ]
    assert barriers[0].fact_cls is server.Which
    assert barriers[1].fact_cls is lxc.LxcContainers
    assert barriers[2].fact_cls is lxc.LxcSnapshots


async def test_ubuntu_deprovision_without_tools_skips_container_steps():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
        elevated_lxc_containers={
            FIXTURE_CONTAINER: {
                "state": "RUNNING",
                "ipv4": "10.0.3.5",
                "autostart": "0",
            }
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services[BRIDGE_UNIT_NAME] == "inactive"
    assert BRIDGE_UNIT_NAME not in host.enabled_services
    assert FIXTURE_CONTAINER in host.elevated_lxc_containers
    assert request_names(report) == ["Stop the LXC bridge", "Remove classic LXC"]
    assert [request.func for request in planned_requests(report)] == [
        systemd.service,
        apt.packages,
    ]
    assert barrier_names(report) == ["Check whether the LXC tools are installed"]


async def test_ubuntu_deprovision_with_tools_but_no_fixture_skips_snapshots():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
        command_paths={"lxc-ls": "/usr/bin/lxc-ls"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services[BRIDGE_UNIT_NAME] == "inactive"
    assert request_names(report) == [
        f"Destroy {FIXTURE_CONTAINER}",
        "Stop the LXC bridge",
        "Remove classic LXC",
    ]
    assert barrier_names(report) == [
        "Check whether the LXC tools are installed",
        "List LXC containers",
    ]


async def test_redhat_deprovision_removes_epel_with_lxc_packages():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            **{name: [""] for name in REDHAT_PACKAGES},
            **{name: [""] for name in EPEL_PACKAGES},
        },
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services[BRIDGE_UNIT_NAME] == "inactive"
    assert BRIDGE_UNIT_NAME not in host.enabled_services
    assert request_names(report) == [
        "Stop the LXC bridge",
        "Remove classic LXC and EPEL",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
    ]
    assert requests[1].kwargs["packages"] == REDHAT_PACKAGES + EPEL_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request)


# --- Role variables -----------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(LxcProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(BRIDGE_PROBE_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert "Install classic LXC" in request_names(report)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(LxcProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report) == ["Stop the LXC bridge", "Remove classic LXC"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        LxcProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(BRIDGE_PROBE_COMMAND): OK},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert "Install classic LXC" in request_names(report)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(LxcProvisionVars, PROVISION_ROLE, inventory)


# --- Dry previews -------------------------------------------------------------


async def test_dry_preview_ubuntu_plans_packages_and_service_then_stops_at_probe():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.ran_shells == []
    assert host.elevated_lxc_containers == {}
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install classic LXC",
        "Start the LXC bridge",
    ]
    assert report.merged().log == []
    unknown = [record for record in report.records if record.unknown]
    assert len(unknown) == 1
    assert isinstance(unknown[0].barrier, ActionRequest)
    assert unknown[0].barrier.name == "Probe the LXC bridge"
    assert unknown[0].barrier.kwargs["command"] == BRIDGE_PROBE_COMMAND


async def test_dry_preview_redhat_stops_at_capability_probe():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.services == {}
    assert host.ran_shells == []
    assert host.elevated_lxc_containers == {}
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.name == "Probe kernel LXC bridge support"
    assert barrier.kwargs["command"] == LXC_NET_PROBE


async def test_dry_preview_deprovision_stops_at_which_fact():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
        services={BRIDGE_UNIT_NAME: "active"},
        enabled_services={BRIDGE_UNIT_NAME},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert host.services[BRIDGE_UNIT_NAME] == "active"
    assert BRIDGE_UNIT_NAME in host.enabled_services
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, FactRequest)
    assert barrier.fact_cls is server.Which
    assert barrier.args == ("lxc-ls",)
    assert report.merged().log == []
