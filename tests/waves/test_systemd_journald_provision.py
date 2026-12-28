# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``systemd_journald.provision`` wave."""

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.systemd_journald import SystemdJournaldProvisionVars
from reemote.provision.systemd_journald import provision as provision_wave
from tests.simulated_host import SimulatedHost

PROVISION_ROLE = "systemd_journald.provision"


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
        SystemdJournaldProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(entry: dict) -> SimulatedHost:
    return SimulatedHost.from_inventory(entry)


def host_records(report, hostname: str = "host1") -> list:
    return [record for record in report.records if record.host == hostname]


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat"])
@pytest.mark.parametrize("present", [True, False])
async def test_supported_families_are_explicit_no_ops(family, present):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host_records(report) == []
    assert report.merged().log == []
    assert host.packages == {}
    assert host.apt_packages == {}
    assert host.apk_packages == {}
    assert host.ran_shells == []


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat"])
@pytest.mark.parametrize("present", [True, False])
def test_supported_families_yield_no_stage_items(family, present):
    inventory = make_inventory(family)
    deploy = provision_wave(provision_vars(inventory, present))
    assert list(deploy(Host(name="host1", family=family))) == []


@pytest.mark.parametrize("family", ["Alpine", "Archlinux"])
@pytest.mark.parametrize("present", [True, False])
def test_unsupported_families_yield_no_stage_items(family, present):
    inventory = make_inventory("Ubuntu")
    deploy = provision_wave(provision_vars(inventory, present))
    assert list(deploy(Host(name="host1", family=family))) == []


@pytest.mark.parametrize("present", [True, False])
async def test_alpine_is_never_contacted(present):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host_records(report) == []
    assert host.packages == {}
    assert host.ran_shells == []


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(
        SystemdJournaldProvisionVars, PROVISION_ROLE, inventory
    )
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host_records(report) == []


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SystemdJournaldProvisionVars, PROVISION_ROLE, inventory
    )
    assert vars_set["host1"].present is False

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host_records(report) == []


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SystemdJournaldProvisionVars,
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

    assert host_records(report) == []


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(SystemdJournaldProvisionVars, PROVISION_ROLE, inventory)


def test_unknown_role_variable_key_is_rejected():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"extra": True}}
    with pytest.raises(ValueError):
        resolve_vars(SystemdJournaldProvisionVars, PROVISION_ROLE, inventory)


def test_vars_model_is_frozen():
    vars_set = SystemdJournaldProvisionVars()
    with pytest.raises(ValidationError):
        vars_set.present = False


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat"])
@pytest.mark.parametrize("present", [True, False])
async def test_dry_preview_plans_nothing(family, present):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host_records(report) == []
    assert host.packages == {}
    assert host.apt_packages == {}


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
