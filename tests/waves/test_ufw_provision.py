# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``ufw.provision`` wave."""

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.ufw import UfwProvisionVars
from reemote.provision.ufw import provision as provision_wave
from tests.simulated_host import SimulatedHost

PROVISION_ROLE = "ufw.provision"

# (family, SimulatedHost package store, escalation tool, toolchain package,
# install request name, removal request name)
FAMILIES = [
    (
        "Ubuntu",
        "apt_packages",
        "sudo",
        ("ufw",),
        "Install ufw",
        "Remove ufw",
    ),
    (
        "Alpine",
        "apk_packages",
        "doas",
        ("ufw",),
        "Install ufw",
        "Remove ufw",
    ),
]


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
        UfwProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    apk_packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.apk_packages = apk_packages or {}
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


def assert_escalation(request, tool_name: str) -> None:
    if tool_name == "sudo":
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    else:
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
    assert request.su.elevates() is False


@pytest.mark.parametrize(
    ("family", "store_name", "tool_name", "packages", "install_name", "_remove_name"),
    FAMILIES,
)
async def test_supported_families_install_ufw(
    family, store_name, tool_name, packages, install_name, _remove_name
):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(getattr(host, store_name)) == set(packages)
    assert request_names(report, "host1") == [install_name]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == packages
    assert request.kwargs.get("present", True) is True
    assert "purge" not in request.kwargs
    assert_escalation(request, tool_name)
    # A package install needs no fact or action barrier.
    assert [record.barrier for record in host_records(report) if record.barrier] == []


@pytest.mark.parametrize(
    ("family", "store_name", "tool_name", "packages", "_install_name", "remove_name"),
    FAMILIES,
)
async def test_supported_families_remove_ufw(
    family, store_name, tool_name, packages, _install_name, remove_name
):
    inventory = make_inventory(family)
    host = make_host(inventory[0], **{store_name: {packages[0]: [""]}})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, store_name) == {}
    assert request_names(report, "host1") == [remove_name]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == packages
    assert request.kwargs["present"] is False
    if family == "Ubuntu":
        # The Ubuntu half purges, as required for APT removals.
        assert request.kwargs["purge"] is True
    else:
        assert "purge" not in request.kwargs
    assert_escalation(request, tool_name)


async def test_each_host_uses_its_own_package_manager():
    inventory = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ]
    hosts = {entry["host"]: make_host(entry) for entry in inventory}

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: hosts[entry["host"]],
    )

    assert set(hosts["u1"].apt_packages) == {"ufw"}
    assert set(hosts["a1"].apk_packages) == {"ufw"}
    assert request_names(report, "u1") == ["Install ufw"]
    assert request_names(report, "a1") == ["Install ufw"]
    assert all(record.planned is not None for record in report.records)


async def test_converged_host_plans_no_changes():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0], apt_packages={"ufw": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    # Idempotent on apt's installed-packages fact: the request plans no change,
    # so the deb is untouched and nothing is applied.
    assert host.apt_packages == {"ufw": [""]}
    assert request_names(report, "host1") == ["Install ufw"]
    assert [
        record.log
        for record in host_records(report)
        if record.log is not None and record.log.changed
    ] == []


async def test_absent_package_deprovision_plans_no_changes():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    # Fact-gated on the same store the installer rode: nothing to remove and
    # nothing applied.
    assert host.apk_packages == {}
    assert request_names(report, "host1") == ["Remove ufw"]
    assert [
        record.log
        for record in host_records(report)
        if record.log is not None and record.log.changed
    ] == []


async def test_present_defaults_to_true():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(UfwProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"ufw"}
    assert request_names(report, "host1") == ["Install ufw"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(UfwProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(inventory[0], apt_packages={"ufw": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove ufw"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        UfwProvisionVars,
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

    assert set(host.apt_packages) == {"ufw"}
    assert request_names(report, "host1") == ["Install ufw"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(UfwProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize(
    ("family", "install_name"),
    [
        ("Ubuntu", "Install ufw"),
        ("Alpine", "Install ufw"),
    ],
)
async def test_dry_preview_shows_package_plan_without_applying(family, install_name):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.apk_packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert len(planned) == 1
    assert planned[0].request.name == install_name


@pytest.mark.parametrize("family", ["RedHat"])
async def test_other_families_are_left_alone(family):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.apk_packages == {}
    assert report.records == []
    assert request_names(report, "host1") == []


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
