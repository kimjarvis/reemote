# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``systemd_networkd.provision`` wave."""

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.systemd_networkd import SystemdNetworkdProvisionVars
from reemote.provision.systemd_networkd import provision as provision_wave
from tests.simulated_host import SimulatedHost

PROVISION_ROLE = "systemd_networkd.provision"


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
        SystemdNetworkdProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(entry: dict) -> SimulatedHost:
    return SimulatedHost.from_inventory(entry)


@pytest.mark.parametrize("present", [True, False])
async def test_ubuntu_provision_and_deprovision_are_noops(present):
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert report.records == []
    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.ran_shells == []


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
async def test_unsupported_family_inventory_is_left_alone(family):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert report.records == []
    assert report.merged().log == []
    assert host.packages == {}
    assert host.apk_packages == {}


def test_present_defaults_to_true():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(
        SystemdNetworkdProvisionVars, PROVISION_ROLE, inventory
    )
    assert vars_set["host1"].present is True


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SystemdNetworkdProvisionVars, PROVISION_ROLE, inventory
    )
    assert vars_set["host1"].present is False

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert report.records == []
    assert report.merged().log == []


def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SystemdNetworkdProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(SystemdNetworkdProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_yields_no_records():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert report.records == []
    assert report.merged().log == []


@pytest.mark.parametrize("family", ["RedHat", "Alpine", "Archlinux"])
def test_family_guard_returns_before_first_yield(family):
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []


def test_supported_host_deploy_yields_no_items():
    inventory = make_inventory("Ubuntu")
    deploy = provision_wave(provision_vars(inventory, True))
    assert list(deploy(Host(name="host1", family="Ubuntu"))) == []
