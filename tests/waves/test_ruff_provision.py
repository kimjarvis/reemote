# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``ruff.provision`` wave."""

import importlib
import subprocess

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, dnf, files, server, snap, systemd
from reemote.modules import ruff as ruff_module
from reemote.provision.ruff import RuffProvisionVars
from reemote.provision.ruff import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.ruff.provision")

PROVISION_ROLE = "ruff.provision"
RUFF_VERSION = provision_module.RUFF_VERSION
UV_SNAPS = provision_module.UV_SNAPS
UV_PACKAGES = provision_module.UV_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
SNAPD_PACKAGES = provision_module.SNAPD_PACKAGES
UV_CARRIER_STATE_PATH = provision_module.UV_CARRIER_STATE_PATH
UV_CARRIER_STATE_CONTENT = provision_module.UV_CARRIER_STATE_CONTENT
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
    command_paths: dict | None = None,
    uv_carrier: bool = False,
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
    host.command_paths = command_paths or {}
    if uv_carrier:
        host.remote_files[UV_CARRIER_STATE_PATH] = UV_CARRIER_STATE_CONTENT.encode()
        host.existing_files.add(UV_CARRIER_STATE_PATH)
        host.file_stats[UV_CARRIER_STATE_PATH] = {
            "mode": 644,
            "user": "root",
            "group": "root",
        }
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
    assert host.remote_files[UV_CARRIER_STATE_PATH] == UV_CARRIER_STATE_CONTENT.encode()
    assert request_names(report, "host1") == [
        "Install uv",
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        snap.package,
        files.install,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == UV_SNAPS
    assert requests[0].kwargs["classic"] is True
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["content"] == UV_CARRIER_STATE_CONTENT
    assert requests[1].kwargs["dest"] == UV_CARRIER_STATE_PATH
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["version"] == RUFF_VERSION
    assert requests[2].kwargs["installer"] == "uv"
    assert "present" not in requests[2].kwargs
    assert_elevated_by(requests[0], "sudo")
    assert_elevated_by(requests[1], "sudo")
    assert_elevated_by(requests[2], None)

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
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        snap.package,
        files.install,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["packages"] == SNAPD_PACKAGES
    assert requests[2].kwargs["packages"] == UV_SNAPS
    assert requests[2].kwargs["classic"] is True
    assert requests[3].kwargs["content"] == UV_CARRIER_STATE_CONTENT
    assert requests[3].kwargs["dest"] == UV_CARRIER_STATE_PATH
    assert requests[3].kwargs["mode"] == "0644"
    assert requests[4].kwargs["version"] == RUFF_VERSION
    assert requests[4].kwargs["installer"] == "uv"
    for request in requests:
        assert "present" not in request.kwargs
    for request in requests[:4]:
        assert_elevated_by(request, "sudo")
    assert_elevated_by(requests[4], None)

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
    assert request_names(report, "host1") == [
        "Install uv",
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        ruff_module.installed,
    ]
    assert requests[0].kwargs["packages"] == UV_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["content"] == UV_CARRIER_STATE_CONTENT
    assert requests[1].kwargs["dest"] == UV_CARRIER_STATE_PATH
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["version"] == RUFF_VERSION
    assert requests[2].kwargs["installer"] == "uv"
    assert_elevated_by(requests[0], "doas")
    assert_elevated_by(requests[1], "doas")
    assert_elevated_by(requests[2], None)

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
        uv_carrier=True,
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
    assert UV_CARRIER_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Remove ruff",
        "Remove uv",
        "Remove the uv carrier provisioning marker",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        snap.package,
        files.file,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["installer"] == "uv"
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == UV_SNAPS
    assert requests[2].kwargs["path"] == UV_CARRIER_STATE_PATH
    assert requests[2].kwargs["present"] is False
    assert_elevated_by(requests[0], None)
    assert_elevated_by(requests[1], "sudo")
    assert_elevated_by(requests[2], "sudo")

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
        uv_carrier=True,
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
        "Remove the uv carrier provisioning marker",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        snap.package,
        systemd.service,
        systemd.service,
        dnf.packages,
        files.file,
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
    assert requests[5].kwargs["path"] == UV_CARRIER_STATE_PATH
    assert requests[5].kwargs["present"] is False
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
        uv_carrier=True,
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
    assert request_names(report, "host1") == [
        "Remove ruff",
        "Remove uv",
        "Remove the uv carrier provisioning marker",
    ]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        ruff_module.installed,
        apk.packages,
        files.file,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == UV_PACKAGES
    assert requests[2].kwargs["path"] == UV_CARRIER_STATE_PATH
    assert requests[2].kwargs["present"] is False
    assert_elevated_by(requests[0], None)
    assert_elevated_by(requests[1], "doas")
    assert_elevated_by(requests[2], "doas")

    barriers = shell_barriers(report)
    assert [barrier.name for barrier in barriers] == [
        "Remove the provisioner's ruff PATH symlink",
        "Clean up uv user data",
    ]
    assert_shell_request(barriers[0], PATH_LINK_CLEANUP_COMMANDS["Alpine"], None)
    assert_shell_request(barriers[1], UV_DATA_CLEANUP_COMMAND, None)


async def test_deprovision_preserves_preexisting_uv_without_carrier_marker():
    cases = (
        (
            "Ubuntu",
            {"snap_package_info": {"astral-uv": snap_entry()}},
        ),
        (
            "RedHat",
            {
                "packages": {"snapd": [""], "epel-release": [""]},
                "services": {
                    "snapd.service": "active",
                    "snapd.socket": "active",
                },
                "enabled_services": {"snapd.service", "snapd.socket"},
                "snap_package_info": {"astral-uv": snap_entry()},
            },
        ),
        (
            "Alpine",
            {"apk_packages": {"uv": [""]}},
        ),
    )
    for family, host_kwargs in cases:
        inventory = make_inventory(family)
        host = make_host(
            inventory[0],
            ruff_version=RUFF_VERSION,
            ruff_path="/usr/local/bin/ruff",
            shell_results={PATH_LINK_CLEANUP_COMMANDS[family]: dict(OK)},
            **host_kwargs,
        )

        report, _hosts = await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry, host=host: host,
        )

        assert host.ruff_version == ""
        assert host.ruff_path == ""
        assert host.ran_shells == [PATH_LINK_CLEANUP_COMMANDS[family]]
        assert UV_DATA_CLEANUP_COMMAND not in host.ran_shells
        assert UV_CARRIER_STATE_PATH not in host.existing_files
        assert UV_CARRIER_STATE_PATH not in host.remote_files
        assert request_names(report, "host1") == ["Remove ruff"]
        requests = planned_requests(report)
        assert [request.func for request in requests] == [ruff_module.installed]
        assert requests[0].kwargs["present"] is False
        assert requests[0].kwargs["installer"] == "uv"
        assert_elevated_by(requests[0], None)
        if family == "Ubuntu":
            assert set(host.snap_package_info) == set(UV_SNAPS)
        elif family == "RedHat":
            assert set(host.packages) == {"snapd", "epel-release"}
            assert host.services["snapd.service"] == "active"
            assert host.services["snapd.socket"] == "active"
            assert "snapd.service" in host.enabled_services
            assert "snapd.socket" in host.enabled_services
            assert set(host.snap_package_info) == set(UV_SNAPS)
        else:
            assert set(host.apk_packages) == set(UV_PACKAGES)


@pytest.mark.parametrize(
    "uv_bin",
    [".local/bin/uv", ".cargo/bin/uv"],
)
def test_uv_data_cleanup_preserves_standalone_uv_data(
    tmp_path, monkeypatch, uv_bin
):
    monkeypatch.setenv("HOME", str(tmp_path))
    standalone = tmp_path / uv_bin
    standalone.parent.mkdir(parents=True)
    standalone.write_text("#!/bin/sh\n", encoding="utf-8")
    standalone.chmod(0o755)
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "ruff").write_text("#!/bin/sh\n", encoding="utf-8")
    data_dirs = (
        tmp_path / ".local" / "share" / "uv",
        tmp_path / ".cache" / "uv",
        tmp_path / ".config" / "uv",
    )
    for path in data_dirs:
        path.mkdir(parents=True)
        (path / "marker").write_text("x", encoding="utf-8")

    result = subprocess.run(
        ["sh", "-c", UV_DATA_CLEANUP_COMMAND],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not (bin_dir / "ruff").exists()
    assert standalone.exists()
    for path in data_dirs:
        assert path.exists()
    if uv_bin.startswith(".cargo/"):
        assert not bin_dir.exists()
    else:
        assert bin_dir.exists()


def test_uv_data_cleanup_removes_data_without_standalone_uv(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ruff").write_text("#!/bin/sh\n", encoding="utf-8")
    data_dirs = (
        tmp_path / ".local" / "share" / "uv",
        tmp_path / ".cache" / "uv",
        tmp_path / ".config" / "uv",
    )
    for path in data_dirs:
        path.mkdir(parents=True)
        (path / "marker").write_text("x", encoding="utf-8")

    result = subprocess.run(
        ["sh", "-c", UV_DATA_CLEANUP_COMMAND],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not bin_dir.exists()
    for path in data_dirs:
        assert not path.exists()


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
    assert request_names(report, "host1") == [
        "Install uv",
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]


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
        uv_carrier=True,
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert host.ruff_version == ""
    assert UV_CARRIER_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Remove ruff",
        "Remove uv",
        "Remove the uv carrier provisioning marker",
    ]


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
    assert request_names(report, "host1") == [
        "Install uv",
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]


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
        uv_carrier=True,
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
    assert UV_CARRIER_STATE_PATH in host.existing_files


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
        uv_carrier=True,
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


async def test_existing_uv_command_skips_carrier_installation():
    for family in ("Ubuntu", "RedHat", "Alpine"):
        inventory = make_inventory(family)
        host = make_host(
            inventory[0],
            command_paths={"uv": "/usr/local/bin/uv"},
            shell_results={PATH_LINK_COMMANDS[family]: dict(OK)},
        )

        report, _hosts = await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry, host=host: host,
        )

        assert host.snap_package_info == {}
        assert host.apk_packages == {}
        assert host.packages == {}
        assert host.ran_shells == [PATH_LINK_COMMANDS[family]]
        assert host.ruff_version == RUFF_VERSION
        assert host.ruff_path == "/usr/local/bin/ruff"
        assert UV_CARRIER_STATE_PATH not in host.existing_files
        assert UV_CARRIER_STATE_PATH not in host.remote_files
        assert request_names(report, "host1") == ["Install ruff"]
        requests = planned_requests(report)
        assert [request.func for request in requests] == [ruff_module.installed]
        assert requests[0].kwargs["version"] == RUFF_VERSION
        assert requests[0].kwargs["installer"] == "uv"
        assert_elevated_by(requests[0], None)


async def test_dry_preview_stops_at_uv_which_fact_barrier_without_preview():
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
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    barrier = records[0].barrier
    assert isinstance(barrier, FactRequest)
    assert barrier.fact_cls is server.Which
    assert barrier.args == ("uv",)
    assert barrier.name == "Check whether uv is already installed"


async def test_dry_preview_shows_package_plan_without_applying():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.snap_package_info == {}
    assert host.ruff_version == ""
    assert host.ran_shells == []
    assert report.merged().log == []
    fact_records = [
        record for record in host_records(report) if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome is None
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install uv",
        "Record the provisioning-installed uv carrier",
        "Install ruff",
    ]
    assert [plan.request.func for plan in planned] == [
        snap.package,
        files.install,
        ruff_module.installed,
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is False
    assert action_records[0].assumed is True
    assert action_records[0].estimated is False
    barrier = action_records[0].barrier
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == PATH_LINK_COMMANDS["Ubuntu"]


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
