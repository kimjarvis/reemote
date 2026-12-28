# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``pip.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apt, dnf, files
from reemote.provision.pip import PipProvisionVars
from reemote.provision.pip import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.pip.provision")

PROVISION_ROLE = "pip.provision"
UBUNTU_PACKAGES = provision_module.UBUNTU_PACKAGES
REDHAT_PACKAGES = provision_module.REDHAT_PACKAGES
REDHAT_REPOS = provision_module.REDHAT_REPOS
REDHAT_REMOVE_PACKAGES = provision_module.REDHAT_REMOVE_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
EPEL_STATE_PATH = provision_module.EPEL_STATE_PATH
EPEL_STATE_CONTENT = provision_module.EPEL_STATE_CONTENT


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
        PipProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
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


def barriers_of(report, hostname: str = "host1") -> list:
    return [
        record.barrier
        for record in host_records(report, hostname)
        if record.barrier
    ]


async def test_ubuntu_install_uses_apt_with_sudo():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert barriers_of(report) == []
    assert request_names(report, "host1") == [
        "Install python3-venv and python3-virtualenv"
    ]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_PACKAGES
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_ubuntu_remove_purges_packages():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: ["1.0"] for name in UBUNTU_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert barriers_of(report) == []
    assert request_names(report, "host1") == [
        "Remove python3-venv and python3-virtualenv"
    ]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_redhat_install_adds_epel_marker_and_enables_crb():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {
        "epel-release",
        "python3-pip-wheel",
        "python3-virtualenv",
    }
    assert host.remote_files[EPEL_STATE_PATH] == EPEL_STATE_CONTENT.encode()
    assert EPEL_STATE_PATH in host.existing_files
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [dnf.DnfRepositories]
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Record the provisioning-installed EPEL repository",
        "Install python3-pip-wheel and python3-virtualenv",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        files.install,
        dnf.packages,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["dest"] == EPEL_STATE_PATH
    assert requests[1].kwargs["content"] == EPEL_STATE_CONTENT
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["packages"] == REDHAT_PACKAGES
    assert requests[2].kwargs["enable_repos"] == REDHAT_REPOS
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.su.elevates() is False
        assert request.doas.elevates() is False


async def test_redhat_install_recognises_altarch_epel_prefix():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release-almalinux-altarch": ["10.0"]},
    )
    host.repositories = [
        {
            "repoid": "epel",
            "name": "EPEL",
            "options": {"enabled": "1"},
            "filename": "/etc/yum.repos.d/epel.repo",
        }
    ]

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert EPEL_STATE_PATH not in host.existing_files
    assert "epel-release" not in host.packages
    assert "epel-release-almalinux-altarch" in host.packages
    assert request_names(report, "host1") == [
        "Install python3-pip-wheel and python3-virtualenv"
    ]
    request = planned_requests(report)[0]
    assert request.func is dnf.packages
    assert request.kwargs["packages"] == REDHAT_PACKAGES
    assert request.kwargs["enable_repos"] == REDHAT_REPOS


async def test_redhat_install_then_deprovision_removes_added_epel_and_marker():
    install_inventory = make_inventory("RedHat")
    host = make_host(install_inventory[0])
    await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: host,
    )

    remove_inventory = make_inventory("RedHat")
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert "python3-virtualenv" not in host.packages
    assert "epel-release" not in host.packages
    assert "python3-pip-wheel" in host.packages
    assert EPEL_STATE_PATH not in host.existing_files
    barriers = barriers_of(report)
    assert len(barriers) == 1 and isinstance(barriers[0], FactRequest)
    assert barriers[0].fact_cls is files.File
    assert barriers[0].args == (EPEL_STATE_PATH,)
    assert request_names(report, "host1") == [
        "Remove python3-virtualenv",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        files.file,
    ]
    assert requests[0].kwargs["packages"] == REDHAT_REMOVE_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["path"] == EPEL_STATE_PATH
    assert requests[2].kwargs["present"] is False
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.su.elevates() is False
        assert request.doas.elevates() is False


async def test_redhat_deprovision_preserves_preexisting_epel_when_no_marker():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            "epel-release": ["9.0"],
            "python3-pip-wheel": ["23.0"],
            "python3-virtualenv": ["20.0"],
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert "python3-virtualenv" not in host.packages
    assert "epel-release" in host.packages
    assert "python3-pip-wheel" in host.packages
    assert request_names(report, "host1") == ["Remove python3-virtualenv"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == REDHAT_REMOVE_PACKAGES
    assert requests[0].kwargs["present"] is False


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(PipProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(PipProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(
        inventory[0],
        apt_packages={name: ["1.0"] for name in UBUNTU_PACKAGES},
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        PipProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(PipProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_shows_ubuntu_package_plan_without_applying():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert len(planned) == 1
    assert planned[0].request.name == "Install python3-venv and python3-virtualenv"
    assert planned[0].request.func is apt.packages


async def test_dry_preview_stops_at_redhat_fact_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is dnf.DnfRepositories


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Alpine")
    assert list(deploy(host)) == []
    arch = Host(name="other", family="Archlinux")
    assert list(deploy(arch)) == []
