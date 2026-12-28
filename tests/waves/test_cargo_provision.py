# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``cargo.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import server
from reemote.provision.cargo import CargoProvisionVars
from reemote.provision.cargo import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.cargo.provision")

PROVISION_ROLE = "cargo.provision"
SELF_UPDATE_COMMAND = provision_module.SELF_UPDATE_COMMAND
DEFAULT_TOOLCHAIN_COMMAND = provision_module.DEFAULT_TOOLCHAIN_COMMAND
TOOLCHAIN_CLEANUP_COMMAND = provision_module.TOOLCHAIN_CLEANUP_COMMAND
UBUNTU_PURGE_PACKAGES = provision_module.UBUNTU_PURGE_PACKAGES

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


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
        CargoProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    major: str | None = "24.04",
    apt_packages: dict | None = None,
    packages: dict | None = None,
    apk_packages: dict | None = None,
    shell_results: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.linux_distribution = {
        "name": "Ubuntu",
        "family": "Ubuntu",
        "major": major,
        "minor": "",
        "release_meta": {},
    }
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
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


async def test_ubuntu_modern_installs_rustup_and_runs_rustup_steps():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="26.04",
        shell_results={
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"rustup", "gcc"}
    assert host.ran_shells == [SELF_UPDATE_COMMAND, DEFAULT_TOOLCHAIN_COMMAND]
    assert request_names(report, "host1") == ["Install rustup"]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [
        FactRequest,
        ActionRequest,
        ActionRequest,
    ]
    assert barriers[0].fact_cls is server.LinuxDistribution
    assert_unprivileged_shell_request(barriers[1])
    assert_unprivileged_shell_request(barriers[2])
    request = planned_requests(report)[0]
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


@pytest.mark.parametrize("major", ["22.04", None, "noble"])
async def test_ubuntu_legacy_or_unreadable_major_installs_plain_cargo(major):
    inventory = make_inventory()
    host = make_host(inventory[0], major=major)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"cargo", "gcc"}
    assert host.ran_shells == []
    assert request_names(report, "host1") == ["Install cargo"]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [barrier.fact_cls for barrier in barriers] == [server.LinuxDistribution]
    request = planned_requests(report)[0]
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
async def test_other_families_install_and_remove(family):
    install_inventory = make_inventory(family)
    install_host = make_host(install_inventory[0])

    install_report, _ = await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: install_host,
    )

    if family == "RedHat":
        assert set(install_host.packages) == {"cargo", "gcc"}
    else:
        assert set(install_host.apk_packages) == {"cargo", "gcc", "musl-dev"}
    assert request_names(install_report, "host1") == ["Install cargo"]
    install_request = planned_requests(install_report)[0]
    if family == "RedHat":
        assert install_request.sudo.elevates() is True
        assert install_request.doas.elevates() is False
    else:
        assert install_request.doas.elevates() is True
        assert install_request.sudo.elevates() is False
    assert install_request.su.elevates() is False

    remove_inventory = make_inventory(family)
    if family == "RedHat":
        remove_host = make_host(
            remove_inventory[0],
            packages={"cargo": [""], "gcc": [""]},
        )
    else:
        remove_host = make_host(
            remove_inventory[0],
            apk_packages={"cargo": [""], "gcc": [""], "musl-dev": [""]},
        )

    remove_report, _ = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: remove_host,
    )

    if family == "RedHat":
        assert remove_host.packages == {}
    else:
        assert remove_host.apk_packages == {}
    expected_name = (
        "Remove cargo and gcc"
        if family == "RedHat"
        else "Remove cargo, gcc and musl-dev"
    )
    assert request_names(remove_report, "host1") == [expected_name]
    remove_request = planned_requests(remove_report)[0]
    if family == "RedHat":
        assert remove_request.sudo.elevates() is True
        assert remove_request.doas.elevates() is False
    else:
        assert remove_request.doas.elevates() is True
        assert remove_request.sudo.elevates() is False
    assert remove_request.su.elevates() is False


async def test_ubuntu_removal_purges_packages_and_cleans_toolchain_trees():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"rustup": [""], "gcc": [""], "cargo": [""]},
        shell_results={TOOLCHAIN_CLEANUP_COMMAND: dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [TOOLCHAIN_CLEANUP_COMMAND]
    assert request_names(report, "host1") == ["Remove rustup, cargo and gcc"]
    record = next(record for record in host_records(report) if record.planned)
    assert record.planned.request.kwargs["packages"] == UBUNTU_PURGE_PACKAGES
    assert record.planned.request.kwargs["present"] is False
    assert record.planned.request.kwargs["purge"] is True
    request = record.planned.request
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False
    eligible_barriers = [
        record.barrier for record in host_records(report) if record.barrier
    ]
    assert len(eligible_barriers) == 1
    assert_unprivileged_shell_request(eligible_barriers[0])


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(CargoProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"cargo", "gcc"}
    assert request_names(report, "host1") == ["Install cargo"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(CargoProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"cargo": [""], "gcc": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == ["Remove cargo and gcc"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        CargoProvisionVars,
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

    assert set(host.packages) == {"cargo", "gcc"}
    assert request_names(report, "host1") == ["Install cargo"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(CargoProvisionVars, PROVISION_ROLE, inventory)


async def test_shell_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        shell_results={
            SELF_UPDATE_COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "rustup failed",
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
    assert error.command == SELF_UPDATE_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "rustup failed"


async def test_default_toolchain_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        shell_results={
            SELF_UPDATE_COMMAND: dict(OK),
            DEFAULT_TOOLCHAIN_COMMAND: {
                "exit_status": 2,
                "stdout": "",
                "stderr": "toolchain failed",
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
    assert error.command == DEFAULT_TOOLCHAIN_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "toolchain failed"
    assert host.ran_shells == [SELF_UPDATE_COMMAND, DEFAULT_TOOLCHAIN_COMMAND]


async def test_cleanup_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"rustup": [""], "gcc": [""], "cargo": [""]},
        shell_results={
            TOOLCHAIN_CLEANUP_COMMAND: {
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
    assert error.command == TOOLCHAIN_CLEANUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "cleanup failed"
    assert host.apt_packages == {}
    assert host.ran_shells == [TOOLCHAIN_CLEANUP_COMMAND]


async def test_dry_preview_stops_at_ubuntu_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_resolves_fact_and_assumes_action_barriers():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome["name"] == "Ubuntu"
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == ["Install rustup"]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [record.barrier.name for record in action_records] == [
        "Disable rustup self-update",
        "Select default Rust toolchain",
    ]
    assert all(
        record.assumed is True
        and record.unknown is False
        and record.outcome == {"exit_status": 0, "stdout": "", "stderr": ""}
        for record in action_records
    )
    assert [record.estimated for record in action_records] == [False, True]
    assert action_records[0].barrier.kwargs["command"] == SELF_UPDATE_COMMAND
    assert action_records[1].barrier.kwargs["command"] == DEFAULT_TOOLCHAIN_COMMAND
    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert report.merged().log == []


async def test_dry_preview_shows_package_plan_without_applying():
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
    assert planned[0].request.name == "Install cargo"


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
