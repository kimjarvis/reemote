# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``iptables.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.provision.iptables import IptablesProvisionVars
from reemote.provision.iptables import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.iptables.provision")

PROVISION_ROLE = "iptables.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
IPTABLES_PACKAGES = provision_module.IPTABLES_PACKAGES
KEEP_PACKAGES = provision_module.KEEP_PACKAGES
REMOVED_PACKAGES = provision_module.REMOVED_PACKAGES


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
        IptablesProvisionVars,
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
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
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


def assert_elevated_by_sudo(request) -> None:
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert IPTABLES_PACKAGES == ("iptables", "ipset")
    assert KEEP_PACKAGES == ("iptables",)
    assert REMOVED_PACKAGES == ("ipset",)


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = IptablesProvisionVars()
    assert model.present is True
    assert hash(model) == hash(IptablesProvisionVars(present=True))
    with pytest.raises(ValidationError):
        IptablesProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


async def test_ubuntu_installs_iptables_and_ipset():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"iptables", "ipset"}
    assert request_names(report) == ["Install iptables and ipset"]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == IPTABLES_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by_sudo(request)
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_redhat_installs_iptables_and_ipset():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"iptables", "ipset"}
    assert request_names(report) == ["Install iptables and ipset"]
    request = planned_requests(report)[0]
    assert request.func is dnf.packages
    assert request.kwargs["packages"] == IPTABLES_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by_sudo(request)
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_ubuntu_removal_purges_ipset_and_keeps_iptables():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"iptables": [""], "ipset": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"iptables": [""]}
    assert request_names(report) == ["Remove ipset"]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == REMOVED_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert_elevated_by_sudo(request)


async def test_redhat_removal_removes_ipset_and_keeps_iptables():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"iptables": [""], "ipset": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"iptables": [""]}
    assert request_names(report) == ["Remove ipset"]
    request = planned_requests(report)[0]
    assert request.func is dnf.packages
    assert request.kwargs["packages"] == REMOVED_PACKAGES
    assert request.kwargs["present"] is False
    assert "purge" not in request.kwargs
    assert_elevated_by_sudo(request)


@pytest.mark.parametrize("present", [True, False])
async def test_alpine_is_left_untouched(present):
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apt_packages={"ipset": [""]},
        packages={"ipset": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"ipset": [""]}
    assert host.packages == {"ipset": [""]}
    assert host_records(report) == []
    assert request_names(report) == []


@pytest.mark.parametrize("present", [True, False])
def test_unsupported_family_yields_no_stage_items(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(IptablesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"iptables", "ipset"}
    assert request_names(report) == ["Install iptables and ipset"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(IptablesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"iptables": [""], "ipset": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"iptables": [""]}
    assert request_names(report) == ["Remove ipset"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        IptablesProvisionVars,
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

    assert set(host.packages) == {"iptables", "ipset"}
    assert request_names(report) == ["Install iptables and ipset"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(IptablesProvisionVars, PROVISION_ROLE, inventory)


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
    assert planned[0].request.name == "Install iptables and ipset"
