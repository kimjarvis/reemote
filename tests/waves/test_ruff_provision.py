# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``ruff.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, dnf, snap, systemd
from reemote.modules import ruff as ruff_module
from reemote.provision.ruff import RuffProvisionVars
from reemote.provision.ruff import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.ruff.provision")

PROVISION_ROLE = "ruff.provision"
RUFF_VERSION = provision_module.RUFF_VERSION
UV_SNAPS = provision_module.UV_SNAPS
UV_PACKAGES = provision_module.UV_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
SNAPD_PACKAGES = provision_module.SNAPD_PACKAGES
PATH_LINK_COMMANDS = provision_module.PATH_LINK_COMMANDS
PATH_LINK_CLEANUP_COMMANDS = provision_module.PATH_LINK_CLEANUP_COMMANDS
UV_DATA_CLEANUP_COMMAND = provision_module.UV_DATA_CLEANUP_COMMAND
SNAP_SETUP_COMMAND = provision_module.SNAP_SETUP_COMMAND
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    provision_module.SNAP_SIDE_EFFECTS_CLEANUP_COMMAND
)

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


def snap_entry(name: str = "astral-uv") -> dict:
    return {
        "name": name,
        "publisher": "",
        "snap_id": "",
        "channel": "latest/stable",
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
        RuffProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    packages: dict | None = None,
    apk_packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
    snap_package_info: dict | None = None,
    ruff_version: str = "",
    ruff_path: str = "",
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.snap_package_info = snap_package_info or {}
    host.ruff_version = ruff_version
    host.ruff_path = ruff_path
    host.shell_results = shell_results or {}
    return host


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


def shell_barriers(report, hostname: str = "host1") -> list[ActionRequest]:
    return [
        record.barrier
        for record in host_records(report, hostname)
        if isinstance(record.barrier, ActionRequest)
    ]


def assert_elevated_by(request, tool: str | None) -> None:
    """Exactly the expected escalation tool (or none) is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def assert_shell_request(barrier: ActionRequest, command: str, tool: str | None) -> None:
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == command
    for name in ("sudo", "doas", "su"):
        assert barrier.kwargs.get(name, False) is (name == tool)


# --- install ------------------------------------------------------------------


async def test_ubuntu_install_installs_uv_snap_ruff_and_links_path():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        shell_results={PATH_LINK_COMMANDS["Ubuntu"]: dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.snap_package_info) == set(UV_SNAPS)
    assert host.ruff_version == RUFF_VERSION
    assert host.ruff_path == "/usr/local/bin/ruff"
    assert host.ran_shells == [PATH_LINK_COMMANDS["Ubuntu"]]
    assert request_names(report, "host1") == ["Install uv", "Install ruff"]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        snap.package,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == UV_SNAPS
    assert requests[0].kwargs["classic"] is True
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["version"] == RUFF_VERSION
    assert requests[1].kwargs["installer"] == "uv"
    assert "present" not in requests[1].kwargs
    assert_elevated_by(requests[0], "sudo")
    assert_elevated_by(requests[1], None)

    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Link ruff onto the system PATH"
    assert_shell_request(barriers[0], PATH_LINK_COMMANDS["Ubuntu"], None)


async def test_redhat_install_brings_up_snapd_installs_uv_ruff_and_links_path():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): dict(OK),
            PATH_LINK_COMMANDS["RedHat"]: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "snapd"}
    assert set(host.snap_package_info) == set(UV_SNAPS)
    assert host.ruff_version == RUFF_VERSION
    assert host.ruff_path == "/usr/local/bin/ruff"
    assert host.ran_shells == [
        sudo(SNAP_SETUP_COMMAND),
        PATH_LINK_COMMANDS["RedHat"],
    ]
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install snapd",
        "Install uv",
        "Install ruff",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        snap.package,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["packages"] == SNAPD_PACKAGES
    assert requests[2].kwargs["packages"] == UV_SNAPS
    assert requests[2].kwargs["classic"] is True
    assert requests[3].kwargs["version"] == RUFF_VERSION
    assert requests[3].kwargs["installer"] == "uv"
    for request in requests:
        assert "present" not in request.kwargs
    for request in requests[:3]:
        assert_elevated_by(request, "sudo")
    assert_elevated_by(requests[3], None)

    barriers = shell_barriers(report)
    assert len(barriers) == 2
    assert barriers[0].name == "Enable snapd and expose the uv snap"
    assert_shell_request(barriers[0], SNAP_SETUP_COMMAND, "sudo")
    assert barriers[1].name == "Link ruff onto the system PATH"
    assert_shell_request(barriers[1], PATH_LINK_COMMANDS["RedHat"], None)


async def test_alpine_install_installs_uv_apk_ruff_and_links_path():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results={PATH_LINK_COMMANDS["Alpine"]: dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(UV_PACKAGES)
    assert host.ruff_version == RUFF_VERSION
    assert host.ruff_path == "/usr/local/bin/ruff"
    assert host.ran_shells == [PATH_LINK_COMMANDS["Alpine"]]
    assert request_names(report, "host1") == ["Install uv", "Install ruff"]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == UV_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["version"] == RUFF_VERSION
    assert requests[1].kwargs["installer"] == "uv"
    assert_elevated_by(requests[0], "doas")
    assert_elevated_by(requests[1], None)

    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Link ruff onto the system PATH"
    assert_shell_request(barriers[0], PATH_LINK_COMMANDS["Alpine"], None)


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_deprovision_removes_ruff_unlinks_and_removes_uv_snap():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        snap_package_info={"astral-uv": snap_entry()},
        ruff_version=RUFF_VERSION,
        ruff_path="/usr/local/bin/ruff",
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["Ubuntu"]: dict(OK),
            UV_DATA_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ruff_version == ""
    assert host.ruff_path == ""
    assert host.snap_package_info == {}
    assert host.ran_shells == [
        PATH_LINK_CLEANUP_COMMANDS["Ubuntu"],
        UV_DATA_CLEANUP_COMMAND,
    ]
    assert request_names(report, "host1") == ["Remove ruff", "Remove uv"]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        snap.package,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["installer"] == "uv"
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == UV_SNAPS
    assert_elevated_by(requests[0], None)
    assert_elevated_by(requests[1], "sudo")

    barriers = shell_barriers(report)
    assert [barrier.name for barrier in barriers] == [
        "Remove the provisioner's ruff PATH symlink",
        "Clean up uv user data",
    ]
    assert_shell_request(
        barriers[0], PATH_LINK_CLEANUP_COMMANDS["Ubuntu"], None
    )
    assert_shell_request(barriers[1], UV_DATA_CLEANUP_COMMAND, None)


async def test_redhat_deprovision_removes_ruff_snap_snapd_and_side_effects():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"snapd": [""], "epel-release": [""]},
        services={"snapd.service": "active", "snapd.socket": "active"},
        enabled_services={"snapd.service", "snapd.socket"},
        snap_package_info={"astral-uv": snap_entry()},
        ruff_version=RUFF_VERSION,
        ruff_path="/usr/local/bin/ruff",
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["RedHat"]: dict(OK),
            UV_DATA_CLEANUP_COMMAND: dict(OK),
            sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ruff_version == ""
    assert host.ruff_path == ""
    assert host.snap_package_info == {}
    assert host.packages == {}
    assert host.services["snapd.service"] == "inactive"
    assert host.services["snapd.socket"] == "inactive"
    assert "snapd.service" not in host.enabled_services
    assert "snapd.socket" not in host.enabled_services
    assert host.ran_shells == [
        PATH_LINK_CLEANUP_COMMANDS["RedHat"],
        UV_DATA_CLEANUP_COMMAND,
        sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove ruff",
        "Remove uv",
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd and epel-release",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        snap.package,
        systemd.service,
        systemd.service,
        dnf.packages,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == UV_SNAPS
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["service"] == "snapd.socket"
    assert requests[2].kwargs["running"] is False
    assert requests[2].kwargs["enabled"] is False
    assert requests[3].kwargs["service"] == "snapd"
    assert requests[3].kwargs["running"] is False
    assert requests[3].kwargs["enabled"] is False
    assert requests[4].kwargs["packages"] == ("snapd", "epel-release")
    assert requests[4].kwargs["present"] is False
    assert_elevated_by(requests[0], None)
    for request in requests[1:]:
        assert_elevated_by(request, "sudo")

    barriers = shell_barriers(report)
    assert [barrier.name for barrier in barriers] == [
        "Remove the provisioner's ruff PATH symlink",
        "Clean up uv user data",
        "Clean up the snapd side effects",
    ]
    assert_shell_request(barriers[0], PATH_LINK_CLEANUP_COMMANDS["RedHat"], None)
    assert_shell_request(barriers[1], UV_DATA_CLEANUP_COMMAND, None)
    assert_shell_request(barriers[2], SNAP_SIDE_EFFECTS_CLEANUP_COMMAND, "sudo")


async def test_alpine_deprovision_removes_ruff_then_uv_apk():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"uv": [""]},
        ruff_version=RUFF_VERSION,
        ruff_path="/usr/local/bin/ruff",
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["Alpine"]: dict(OK),
            UV_DATA_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.ruff_version == ""
    assert host.ruff_path == ""
    assert host.apk_packages == {}
    assert host.ran_shells == [
        PATH_LINK_CLEANUP_COMMANDS["Alpine"],
        UV_DATA_CLEANUP_COMMAND,
    ]
    assert request_names(report, "host1") == ["Remove ruff", "Remove uv"]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        apk.packages,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == UV_PACKAGES
    assert_elevated_by(requests[0], None)
    assert_elevated_by(requests[1], "doas")

    barriers = shell_barriers(report)
    assert [barrier.name for barrier in barriers] == [
        "Remove the provisioner's ruff PATH symlink",
        "Clean up uv user data",
    ]
    assert_shell_request(barriers[0], PATH_LINK_CLEANUP_COMMANDS["Alpine"], None)
    assert_shell_request(barriers[1], UV_DATA_CLEANUP_COMMAND, None)


# --- variables ----------------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("Alpine")
    vars_set = resolve_vars(RuffProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={PATH_LINK_COMMANDS["Alpine"]: dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(UV_PACKAGES)
    assert host.ruff_version == RUFF_VERSION
    assert request_names(report, "host1") == ["Install uv", "Install ruff"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(RuffProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apk_packages={"uv": [""]},
        ruff_version=RUFF_VERSION,
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["Alpine"]: dict(OK),
            UV_DATA_CLEANUP_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert host.ruff_version == ""
    assert request_names(report, "host1") == ["Remove ruff", "Remove uv"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        RuffProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={PATH_LINK_COMMANDS["Alpine"]: dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(UV_PACKAGES)
    assert request_names(report, "host1") == ["Install uv", "Install ruff"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(RuffProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = RuffProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        RuffProvisionVars(extra_field=True)  # type: ignore[call-arg]


# --- shell failures -----------------------------------------------------------


async def test_snap_setup_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "snapd setup failed",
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
    assert error.stderr == "snapd setup failed"
    assert host.ran_shells == [sudo(SNAP_SETUP_COMMAND)]


async def test_path_link_failure_raises_command_error():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        shell_results={
            PATH_LINK_COMMANDS["Ubuntu"]: {
                "exit_status": 2,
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
    assert error.command == PATH_LINK_COMMANDS["Ubuntu"]
    assert error.exit_status == 2
    assert error.stderr == "link failed"
    assert host.ran_shells == [PATH_LINK_COMMANDS["Ubuntu"]]
    assert host.snap_package_info
    assert host.ruff_version == RUFF_VERSION


async def test_deprovision_uv_data_cleanup_failure_raises_command_error():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        snap_package_info={"astral-uv": snap_entry()},
        ruff_version=RUFF_VERSION,
        ruff_path="/usr/local/bin/ruff",
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["Ubuntu"]: dict(OK),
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
    assert host.ran_shells == [
        PATH_LINK_CLEANUP_COMMANDS["Ubuntu"],
        UV_DATA_CLEANUP_COMMAND,
    ]
    assert host.ruff_version == ""
    assert set(host.snap_package_info) == set(UV_SNAPS)


async def test_redhat_side_effects_cleanup_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"snapd": [""], "epel-release": [""]},
        services={"snapd.service": "active", "snapd.socket": "active"},
        enabled_services={"snapd.service", "snapd.socket"},
        snap_package_info={"astral-uv": snap_entry()},
        ruff_version=RUFF_VERSION,
        ruff_path="/usr/local/bin/ruff",
        shell_results={
            PATH_LINK_CLEANUP_COMMANDS["RedHat"]: dict(OK),
            UV_DATA_CLEANUP_COMMAND: dict(OK),
            sudo(SNAP_SIDE_EFFECTS_CLEANUP_COMMAND): {
                "exit_status": 4,
                "stdout": "",
                "stderr": "side-effect cleanup failed",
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
    assert error.stderr == "side-effect cleanup failed"
    assert host.packages == {}
    assert host.services["snapd.service"] == "inactive"
    assert host.services["snapd.socket"] == "inactive"


# --- dry preview and family guard --------------------------------------------


async def test_dry_preview_shows_package_plan_without_applying():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.snap_package_info == {}
    assert host.ruff_version == ""
    assert host.ran_shells == []
    assert report.merged().log == []
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == ["Install uv", "Install ruff"]
    unknown = [record for record in host_records(report) if record.unknown]
    assert len(unknown) == 1
    barrier = unknown[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == PATH_LINK_COMMANDS["Ubuntu"]


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
