# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``npm.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.provision.npm import NpmProvisionVars
from reemote.provision.npm import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.npm.provision")

PROVISION_ROLE = "npm.provision"
NPM_PROBE_COMMAND = provision_module.NPM_PROBE_COMMAND
UBUNTU_REMOVED_PACKAGES = provision_module.UBUNTU_REMOVED_PACKAGES

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
NPM_FOUND = {"exit_status": 0, "stdout": "/usr/bin/npm\n", "stderr": ""}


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
        NpmProvisionVars,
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
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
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


def assert_unprivileged_shell_request(barrier) -> None:
    assert barrier.action_cls is Shell
    assert barrier.kwargs.get("sudo", False) is False
    assert barrier.kwargs.get("su", False) is False
    assert barrier.kwargs.get("doas", False) is False


async def test_ubuntu_probe_found_npm_installs_only_nodejs():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={NPM_PROBE_COMMAND: dict(NPM_FOUND)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"nodejs"}
    assert host.ran_shells == [NPM_PROBE_COMMAND]
    assert request_names(report, "host1") == ["Install nodejs"]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [ActionRequest]
    assert barriers[0].kwargs["command"] == NPM_PROBE_COMMAND
    assert barriers[0].name == "Probe for npm"
    assert_unprivileged_shell_request(barriers[0])
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == ("nodejs",)
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


@pytest.mark.parametrize("probe", [dict(OK), {"exit_status": 0, "stdout": " \n", "stderr": ""}])
async def test_ubuntu_probe_missing_npm_installs_client_deb(probe):
    inventory = make_inventory()
    host = make_host(inventory[0], shell_results={NPM_PROBE_COMMAND: probe})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"nodejs", "npm"}
    assert host.ran_shells == [NPM_PROBE_COMMAND]
    assert request_names(report, "host1") == ["Install nodejs", "Install npm"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, apt.packages]
    assert [request.kwargs["packages"] for request in requests] == [
        ("nodejs",),
        ("npm",),
    ]
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.su.elevates() is False
        assert request.doas.elevates() is False
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [ActionRequest]
    assert_unprivileged_shell_request(barriers[0])


async def test_redhat_installs_nodejs_and_npm_in_one_request():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"nodejs", "npm"}
    assert host.ran_shells == []
    assert request_names(report, "host1") == ["Install nodejs and npm"]
    assert [record for record in host_records(report) if record.barrier] == []
    request = planned_requests(report)[0]
    assert request.func is dnf.packages
    assert request.kwargs["packages"] == ("nodejs", "npm")
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_ubuntu_removal_purges_packages_without_a_probe():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"nodejs": [""], "npm": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert request_names(report, "host1") == ["Remove nodejs and npm"]
    record = next(record for record in host_records(report) if record.planned)
    assert record.planned.request.func is apt.packages
    assert record.planned.request.kwargs["packages"] == UBUNTU_REMOVED_PACKAGES
    assert record.planned.request.kwargs["present"] is False
    assert record.planned.request.kwargs["purge"] is True
    request = record.planned.request
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False
    assert [record for record in host_records(report) if record.barrier] == []


async def test_redhat_removal_removes_packages():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"nodejs": [""], "npm": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.ran_shells == []
    assert request_names(report, "host1") == ["Remove nodejs and npm"]
    request = planned_requests(report)[0]
    assert request.func is dnf.packages
    assert request.kwargs["packages"] == ("nodejs", "npm")
    assert request.kwargs["present"] is False
    assert "purge" not in request.kwargs
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


@pytest.mark.parametrize("present", [True, False])
async def test_alpine_is_left_alone(present):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.ran_shells == []
    assert report.records == []
    assert request_names(report, "host1") == []


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(NpmProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"nodejs", "npm"}
    assert request_names(report, "host1") == ["Install nodejs and npm"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(NpmProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"nodejs": [""], "npm": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == ["Remove nodejs and npm"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        NpmProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"nodejs", "npm"}
    assert request_names(report, "host1") == ["Install nodejs and npm"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(NpmProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = NpmProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        NpmProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_shell_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            NPM_PROBE_COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "probe failed",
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
    assert error.command == NPM_PROBE_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "probe failed"
    assert host.apt_packages == {"nodejs": [""]}
    assert host.ran_shells == [NPM_PROBE_COMMAND]


async def test_dry_preview_plans_ubuntu_install_and_stops_at_probe_barrier():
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
    assert [plan.request.name for plan in planned] == ["Install nodejs"]
    barriers = [record for record in host_records(report) if record.barrier]
    assert len(barriers) == 1
    assert barriers[0].unknown is True
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == NPM_PROBE_COMMAND
    assert report.merged().log == []


async def test_full_preview_ubuntu_over_reports_install_npm():
    """F7: the assumed empty probe output plans ``Install npm`` as well."""
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert not any(record.truncated for record in report.records)
    assert not any(record.unknown for record in report.records)
    planned_records = [record for record in report.records if record.planned]
    assert [record.planned.request.name for record in planned_records] == [
        "Install nodejs",
        "Install npm",
    ]
    assert [record.planned.request.func for record in planned_records] == [
        apt.packages,
        apt.packages,
    ]
    assert [record.estimated for record in planned_records] == [False, True]
    barriers = [record for record in host_records(report) if record.barrier]
    assert len(barriers) == 1
    assert barriers[0].assumed is True
    assert barriers[0].estimated is False
    assert isinstance(barriers[0].barrier, ActionRequest)
    assert barriers[0].barrier.kwargs["command"] == NPM_PROBE_COMMAND
    assert barriers[0].outcome == {"exit_status": 0, "stdout": "", "stderr": ""}


async def test_dry_preview_shows_redhat_package_plan_without_applying():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert len(planned) == 1
    assert planned[0].request.name == "Install nodejs and npm"
    assert planned[0].request.func is dnf.packages


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_supported_families_match_the_module_example():
    assert provision_module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
