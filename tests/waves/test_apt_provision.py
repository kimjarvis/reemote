# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``apt.provision`` wave."""

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.apt import AptProvisionVars
from reemote.provision.apt import provision as provision_wave
from tests.simulated_host import SimulatedHost

PROVISION_ROLE = "apt.provision"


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
        AptProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.apt_packages = apt_packages or {}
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


async def test_ubuntu_installs_software_properties_common():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"software-properties-common"}
    assert request_names(report) == [
        "Install software-properties-common (apt-add-repository)"
    ]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == ("software-properties-common",)
    assert request.kwargs.get("present", True) is True
    assert request.sudo.elevates() is True
    assert request.doas.elevates() is False
    assert request.su.elevates() is False
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_ubuntu_removes_software_properties_common():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0], apt_packages={"software-properties-common": [""]}
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report) == [
        "Remove software-properties-common (apt-add-repository)"
    ]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == ("software-properties-common",)
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert request.sudo.elevates() is True
    assert request.doas.elevates() is False
    assert request.su.elevates() is False


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
@pytest.mark.parametrize("present", [True, False])
async def test_unsupported_families_are_left_untouched(family, present):
    inventory = make_inventory(family)
    host = make_host(inventory[0], apt_packages={"software-properties-common": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"software-properties-common": [""]}
    assert host_records(report) == []
    assert request_names(report) == []


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
@pytest.mark.parametrize("present", [True, False])
def test_unsupported_families_yield_no_stage_items(family, present):
    inventory = make_inventory(family)
    deploy = provision_wave(provision_vars(inventory, present))
    assert list(deploy(Host(name="host1", family=family))) == []


async def test_present_defaults_to_true():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(AptProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"software-properties-common"}
    assert request_names(report) == [
        "Install software-properties-common (apt-add-repository)"
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(AptProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0], apt_packages={"software-properties-common": [""]}
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report) == [
        "Remove software-properties-common (apt-add-repository)"
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        AptProvisionVars,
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

    assert set(host.apt_packages) == {"software-properties-common"}
    assert request_names(report) == [
        "Install software-properties-common (apt-add-repository)"
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(AptProvisionVars, PROVISION_ROLE, inventory)


def test_unknown_role_variable_key_is_rejected():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"extra": True}}
    with pytest.raises(ValueError):
        resolve_vars(AptProvisionVars, PROVISION_ROLE, inventory)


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
    assert planned[0].request.name == (
        "Install software-properties-common (apt-add-repository)"
    )


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
