# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``flatpak.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.provision.flatpak import FlatpakProvisionVars
from reemote.provision.flatpak import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.flatpak.provision")

PROVISION_ROLE = "flatpak.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
FLATPAK_PACKAGES = provision_module.FLATPAK_PACKAGES
REMOTE_ADD_COMMAND = provision_module.REMOTE_ADD_COMMAND
REMOTE_DELETE_COMMAND = provision_module.REMOTE_DELETE_COMMAND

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
        FlatpakProvisionVars,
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


def barrier_records(report, hostname: str = "host1") -> list:
    return [record for record in host_records(report, hostname) if record.barrier]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


# --- install ------------------------------------------------------------------


async def test_ubuntu_install_installs_package_and_adds_remote():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={sudo(REMOTE_ADD_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(FLATPAK_PACKAGES)
    assert host.ran_shells == [sudo(REMOTE_ADD_COMMAND)]
    assert request_names(report, "host1") == ["Install flatpak"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == FLATPAK_PACKAGES
    assert "present" not in requests[0].kwargs
    assert "allowerasing" not in requests[0].kwargs
    assert_elevated_by(requests[0], "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.action_cls is Shell
    assert barriers[0].barrier.kwargs["command"] == REMOTE_ADD_COMMAND
    assert barriers[0].barrier.kwargs["sudo"] is True
    assert barriers[0].barrier.name == "Add the flathub remote"


async def test_redhat_install_uses_allowerasing_and_adds_remote():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={sudo(REMOTE_ADD_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FLATPAK_PACKAGES)
    assert host.ran_shells == [sudo(REMOTE_ADD_COMMAND)]
    assert request_names(report, "host1") == ["Install flatpak"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == FLATPAK_PACKAGES
    assert requests[0].kwargs["allowerasing"] is True
    assert "present" not in requests[0].kwargs
    assert_elevated_by(requests[0], "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == REMOTE_ADD_COMMAND
    assert barriers[0].barrier.kwargs["sudo"] is True


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_deprovision_removes_remote_then_package():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"flatpak": ["1.14.4-1"]},
        shell_results={sudo(REMOTE_DELETE_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [sudo(REMOTE_DELETE_COMMAND)]
    assert request_names(report, "host1") == ["Remove flatpak"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages]
    assert requests[0].kwargs["packages"] == FLATPAK_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["purge"] is True
    assert_elevated_by(requests[0], "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == REMOTE_DELETE_COMMAND
    assert barriers[0].barrier.kwargs["sudo"] is True
    assert barriers[0].barrier.name == "Remove the flathub remote"


async def test_redhat_deprovision_removes_remote_then_package():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"flatpak": ["1.12.9-1.el9"]},
        shell_results={sudo(REMOTE_DELETE_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.ran_shells == [sudo(REMOTE_DELETE_COMMAND)]
    assert request_names(report, "host1") == ["Remove flatpak"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == FLATPAK_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert "allowerasing" not in requests[0].kwargs
    assert_elevated_by(requests[0], "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == REMOTE_DELETE_COMMAND
    assert barriers[0].barrier.kwargs["sudo"] is True


# --- shell failures -----------------------------------------------------------


async def test_failed_remote_add_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(REMOTE_ADD_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "remote add failed",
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
    assert error.command == REMOTE_ADD_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "remote add failed"
    assert set(host.apt_packages) == set(FLATPAK_PACKAGES)
    assert host.ran_shells == [sudo(REMOTE_ADD_COMMAND)]


async def test_failed_remote_delete_raises_before_package_removal():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"flatpak": ["1.14.4-1"]},
        shell_results={
            sudo(REMOTE_DELETE_COMMAND): {
                "exit_status": 4,
                "stdout": "",
                "stderr": "delete failed",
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
    assert error.command == REMOTE_DELETE_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "delete failed"
    assert host.apt_packages == {"flatpak": ["1.14.4-1"]}
    assert host.ran_shells == [sudo(REMOTE_DELETE_COMMAND)]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(FlatpakProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(REMOTE_ADD_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FLATPAK_PACKAGES)
    assert request_names(report, "host1") == ["Install flatpak"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(FlatpakProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"flatpak": ["1.12.9-1.el9"]},
        shell_results={sudo(REMOTE_DELETE_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == ["Remove flatpak"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        FlatpakProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(REMOTE_ADD_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FLATPAK_PACKAGES)
    assert request_names(report, "host1") == ["Install flatpak"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(FlatpakProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = FlatpakProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        FlatpakProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_plans_package_and_stops_at_remote_barrier():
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
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == ["Install flatpak"]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert barriers[0].unknown is True
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == REMOTE_ADD_COMMAND


async def test_dry_preview_deprovision_stops_at_remote_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"flatpak": ["1.12.9-1.el9"]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {"flatpak": ["1.12.9-1.el9"]}
    assert host.ran_shells == []
    assert planned_requests(report) == []
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert barriers[0].unknown is True
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == REMOTE_DELETE_COMMAND


async def test_alpine_is_left_alone():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.ran_shells == []
    assert report.records == []
    assert request_names(report, "host1") == []


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_supported_families_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
