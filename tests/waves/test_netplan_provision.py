# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``netplan.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.netplan import NetplanProvisionVars
from reemote.provision.netplan import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.netplan.provision")

PROVISION_ROLE = "netplan.provision"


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


def provision_vars(
    inventory: list[dict],
    present: bool = True,
    remove_base_package: bool = False,
):
    """Resolve the wave's role variables with an optional call-site override."""
    return resolve_vars(
        NetplanProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={
            "present": present,
            "remove_base_package": remove_base_package,
        },
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.apt_packages = apt_packages or {}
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


async def test_ubuntu_install_ensures_netplan_io():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"netplan.io"}
    assert request_names(report, "host1") == ["Install netplan.io"]
    assert [record.barrier for record in host_records(report) if record.barrier] == []
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == provision_module.UBUNTU_NETPLAN_PACKAGES
    assert request.kwargs.get("present", True) is True
    assert request.sudo.elevates() is True
    assert request.doas.elevates() is False
    assert request.su.elevates() is False


async def test_ubuntu_remove_purges_when_base_package_enabled():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0], apt_packages={"netplan.io": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove netplan.io"]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == provision_module.UBUNTU_NETPLAN_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert request.sudo.elevates() is True
    assert request.doas.elevates() is False
    assert request.su.elevates() is False


async def test_deprovision_without_base_package_is_a_noop():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0], apt_packages={"netplan.io": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"netplan.io"}
    assert request_names(report, "host1") == []
    assert host_records(report) == []


def test_present_defaults_to_true_and_base_package_is_kept():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(NetplanProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    assert vars_set["host1"].remove_base_package is False


async def test_present_defaults_to_true_installs():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(NetplanProvisionVars, PROVISION_ROLE, inventory)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"netplan.io"}
    assert request_names(report, "host1") == ["Install netplan.io"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {
        PROVISION_ROLE: {"present": False, "remove_base_package": True}
    }
    vars_set = resolve_vars(NetplanProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    assert vars_set["host1"].remove_base_package is True

    host = make_host(inventory[0], apt_packages={"netplan.io": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove netplan.io"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        NetplanProvisionVars,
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

    assert set(host.apt_packages) == {"netplan.io"}
    assert request_names(report, "host1") == ["Install netplan.io"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(NetplanProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_remove_base_package_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"remove_base_package": value}}
    with pytest.raises(ValidationError):
        resolve_vars(NetplanProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_shows_package_plan_without_applying():
    inventory = make_inventory("Ubuntu")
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
    assert planned[0].request.name == "Install netplan.io"
    assert report.merged().log == []


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
async def test_unsupported_family_inventory_is_left_alone(family):
    inventory = make_inventory(family)
    host = make_host(inventory[0], apt_packages={"netplan.io": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"netplan.io"}
    assert host_records(report) == []
    assert report.merged().log == []


@pytest.mark.parametrize("family", ["Archlinux", "RedHat", "Alpine"])
def test_family_guard_returns_before_first_yield(family):
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []
