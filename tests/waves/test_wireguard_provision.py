# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``wireguard.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf
from reemote.provision.wireguard import WireguardProvisionVars
from reemote.provision.wireguard import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.wireguard.provision")

PROVISION_ROLE = "wireguard.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
WIREGUARD_UBUNTU_PACKAGES = provision_module.WIREGUARD_UBUNTU_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
WIREGUARD_REDHAT_PACKAGES = provision_module.WIREGUARD_REDHAT_PACKAGES
WIREGUARD_ALPINE_PACKAGES = provision_module.WIREGUARD_ALPINE_PACKAGES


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
        WireguardProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    apk_packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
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


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert WIREGUARD_UBUNTU_PACKAGES == ("wireguard", "wireguard-tools")
    assert EPEL_PACKAGES == ("epel-release",)
    assert WIREGUARD_REDHAT_PACKAGES == ("wireguard-tools",)
    assert WIREGUARD_ALPINE_PACKAGES == ("wireguard-tools", "wireguard-tools-openrc")


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = WireguardProvisionVars()
    assert model.present is True
    assert hash(model) == hash(WireguardProvisionVars(present=True))
    with pytest.raises(ValidationError):
        WireguardProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


async def test_ubuntu_installs_wireguard_and_tools():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"wireguard", "wireguard-tools"}
    assert request_names(report) == ["Install WireGuard"]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == WIREGUARD_UBUNTU_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by(request, "sudo")
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_ubuntu_removal_purges_wireguard_and_tools():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"wireguard": [""], "wireguard-tools": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report) == ["Remove WireGuard"]
    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == WIREGUARD_UBUNTU_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert_elevated_by(request, "sudo")


async def test_redhat_enables_epel_then_installs_tools():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "wireguard-tools"}
    assert request_names(report) == [
        "Enable EPEL repository",
        "Install WireGuard tools",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, dnf.packages]
    epel_request, tools_request = requests
    assert epel_request.kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in epel_request.kwargs
    assert tools_request.kwargs["packages"] == WIREGUARD_REDHAT_PACKAGES
    assert "present" not in tools_request.kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_redhat_removal_removes_tools_then_epel():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release": [""], "wireguard-tools": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report) == [
        "Remove WireGuard tools",
        "Remove EPEL repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, dnf.packages]
    tools_request, epel_request = requests
    assert tools_request.kwargs["packages"] == WIREGUARD_REDHAT_PACKAGES
    assert tools_request.kwargs["present"] is False
    assert "purge" not in tools_request.kwargs
    assert epel_request.kwargs["packages"] == EPEL_PACKAGES
    assert epel_request.kwargs["present"] is False
    assert "purge" not in epel_request.kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_alpine_installs_wireguard_and_openrc_script():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == {
        "wireguard-tools",
        "wireguard-tools-openrc",
    }
    assert request_names(report) == ["Install WireGuard"]
    request = planned_requests(report)[0]
    assert request.func is apk.packages
    assert request.kwargs["packages"] == WIREGUARD_ALPINE_PACKAGES
    assert "present" not in request.kwargs
    assert_elevated_by(request, "doas")


async def test_alpine_removal_removes_wireguard_and_openrc_script():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"wireguard-tools": [""], "wireguard-tools-openrc": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert request_names(report) == ["Remove WireGuard"]
    request = planned_requests(report)[0]
    assert request.func is apk.packages
    assert request.kwargs["packages"] == WIREGUARD_ALPINE_PACKAGES
    assert request.kwargs["present"] is False
    assert "purge" not in request.kwargs
    assert_elevated_by(request, "doas")


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_repeated_provisioning_is_idempotent(family):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert all(
        record.log.changed is False
        for record in host_records(second_report)
        if record.log is not None
    )


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(WireguardProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "wireguard-tools"}
    assert request_names(report) == [
        "Enable EPEL repository",
        "Install WireGuard tools",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(WireguardProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"epel-release": [""], "wireguard-tools": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report) == [
        "Remove WireGuard tools",
        "Remove EPEL repository",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        WireguardProvisionVars,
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

    assert set(host.packages) == {"epel-release", "wireguard-tools"}
    assert request_names(report) == [
        "Enable EPEL repository",
        "Install WireGuard tools",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(WireguardProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_shows_package_plans_without_applying():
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
    assert [plan.request.name for plan in planned] == [
        "Enable EPEL repository",
        "Install WireGuard tools",
    ]


@pytest.mark.parametrize("present", [True, False])
def test_unsupported_family_yields_no_stage_items(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
