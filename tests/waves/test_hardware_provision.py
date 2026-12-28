# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``hardware.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.hardware import HardwareProvisionVars
from reemote.provision.hardware import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.hardware.provision")

PROVISION_ROLE = "hardware.provision"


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
    remove_base_tools: bool = False,
):
    """Resolve the wave's role variables with an optional call-site override."""
    return resolve_vars(
        HardwareProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={
            "present": present,
            "remove_base_tools": remove_base_tools,
        },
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


@pytest.mark.parametrize(
    ("family", "expected_packages", "expected_name"),
    [
        ("Ubuntu", {"util-linux", "procps"}, "Install util-linux and procps"),
        (
            "RedHat",
            {"util-linux", "procps-ng"},
            "Install util-linux and procps-ng",
        ),
        ("Alpine", {"util-linux", "procps"}, "Install util-linux and procps"),
    ],
)
async def test_families_install_tools(family, expected_packages, expected_name):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    if family == "Ubuntu":
        installed = set(host.apt_packages)
    elif family == "RedHat":
        installed = set(host.packages)
    else:
        installed = set(host.apk_packages)
    assert installed == expected_packages
    assert request_names(report, "host1") == [expected_name]
    assert [record.barrier for record in host_records(report) if record.barrier] == []
    request = planned_requests(report)[0]
    if family == "Alpine":
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
    else:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    assert request.su.elevates() is False


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_families_remove_tools_when_base_tools_enabled(family):
    inventory = make_inventory(family)
    if family == "Ubuntu":
        host = make_host(
            inventory[0],
            apt_packages={"util-linux": [""], "procps": [""]},
        )
        expected_name = "Remove util-linux and procps"
    elif family == "RedHat":
        host = make_host(
            inventory[0],
            packages={"util-linux": [""], "procps-ng": [""]},
        )
        expected_name = "Remove util-linux and procps-ng"
    else:
        host = make_host(
            inventory[0],
            apk_packages={"util-linux": [""], "procps": [""]},
        )
        expected_name = "Remove util-linux and procps"

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False, True)),
        host_factory=lambda entry: host,
    )

    if family == "Ubuntu":
        assert host.apt_packages == {}
    elif family == "RedHat":
        assert host.packages == {}
    else:
        assert host.apk_packages == {}
    assert request_names(report, "host1") == [expected_name]
    request = planned_requests(report)[0]
    if family == "Ubuntu":
        assert request.kwargs["packages"] == provision_module.UBUNTU_HARDWARE_PACKAGES
        assert request.kwargs["present"] is False
        assert request.kwargs["purge"] is True
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    elif family == "RedHat":
        assert request.kwargs["packages"] == provision_module.REDHAT_HARDWARE_PACKAGES
        assert request.kwargs["present"] is False
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    else:
        assert request.kwargs["packages"] == provision_module.ALPINE_HARDWARE_PACKAGES
        assert request.kwargs["present"] is False
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
    assert request.su.elevates() is False


async def test_deprovision_without_base_tools_is_a_noop():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"util-linux": [""], "procps": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"util-linux", "procps"}
    assert request_names(report, "host1") == []
    assert host_records(report) == []


def test_present_defaults_to_true_and_base_tools_are_kept():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(HardwareProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    assert vars_set["host1"].remove_base_tools is False


async def test_present_defaults_to_true_installs():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(HardwareProvisionVars, PROVISION_ROLE, inventory)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"util-linux", "procps-ng"}
    assert request_names(report, "host1") == ["Install util-linux and procps-ng"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {
        PROVISION_ROLE: {"present": False, "remove_base_tools": True}
    }
    vars_set = resolve_vars(HardwareProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    assert vars_set["host1"].remove_base_tools is True

    host = make_host(
        inventory[0],
        packages={"util-linux": [""], "procps-ng": [""]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == ["Remove util-linux and procps-ng"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        HardwareProvisionVars,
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

    assert set(host.packages) == {"util-linux", "procps-ng"}
    assert request_names(report, "host1") == ["Install util-linux and procps-ng"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(HardwareProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_remove_base_tools_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"remove_base_tools": value}}
    with pytest.raises(ValidationError):
        resolve_vars(HardwareProvisionVars, PROVISION_ROLE, inventory)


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
    assert planned[0].request.name == "Install util-linux and procps-ng"
    assert report.merged().log == []


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


async def test_alpine_virtual_procps_converges_across_two_runs():
    """Alpine's ``procps`` is a ``p:`` provide of installed ``procps-ng``.

    Neither run may re-plan ``Install util-linux and procps`` once the
    provider package is installed.
    """
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            "util-linux": ["2.42.4-r3"],
            "procps-ng": ["4.0.7-r2"],
        },
    )
    host.apk_provides = [
        {"capability": "procps", "name": "procps-ng", "version": "4.0.7-r2"}
    ]

    for _ in range(2):
        report, _hosts = await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )
        planned = [record.planned for record in host_records(report) if record.planned]
        assert len(planned) == 1
        assert planned[0].changed is False
