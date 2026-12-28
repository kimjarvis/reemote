# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``files.provision`` wave."""

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.provision.files import FilesProvisionVars
from reemote.provision.files import provision as provision_wave
from tests.simulated_host import SimulatedHost

PROVISION_ROLE = "files.provision"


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
        FilesProvisionVars,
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
    host.apt_packages = apt_packages or {}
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
    ("family", "store_name", "tool_name"),
    [
        ("Ubuntu", "apt_packages", "sudo"),
        ("Alpine", "apk_packages", "doas"),
    ],
)
async def test_supported_families_install_curl(family, store_name, tool_name):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(getattr(host, store_name)) == {"curl"}
    assert request_names(report, "host1") == ["Install curl"]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == ("curl",)
    assert request.kwargs.get("present", True) is True
    if tool_name == "sudo":
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    else:
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
    assert request.su.elevates() is False
    assert [record.barrier for record in host_records(report) if record.barrier] == []


@pytest.mark.parametrize(
    ("family", "store_name", "tool_name"),
    [
        ("Ubuntu", "apt_packages", "sudo"),
        ("Alpine", "apk_packages", "doas"),
    ],
)
async def test_supported_families_remove_curl(family, store_name, tool_name):
    inventory = make_inventory(family)
    host = make_host(inventory[0], **{store_name: {"curl": [""]}})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, store_name) == {}
    assert request_names(report, "host1") == ["Remove curl"]
    request = planned_requests(report)[0]
    assert request.kwargs["packages"] == ("curl",)
    assert request.kwargs["present"] is False
    if family == "Ubuntu":
        assert request.kwargs["purge"] is True
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
    else:
        assert "purge" not in request.kwargs
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
    assert request.su.elevates() is False


@pytest.mark.parametrize("present", [True, False])
async def test_redhat_is_left_untouched(present):
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], apt_packages={"curl": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"curl": [""]}
    assert host.packages == {}
    assert host_records(report) == []
    assert request_names(report, "host1") == []


async def test_present_defaults_to_true():
    inventory = make_inventory("Ubuntu")
    vars_set = resolve_vars(FilesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"curl"}
    assert request_names(report, "host1") == ["Install curl"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(FilesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(inventory[0], apt_packages={"curl": [""]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove curl"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        FilesProvisionVars,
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

    assert set(host.apt_packages) == {"curl"}
    assert request_names(report, "host1") == ["Install curl"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(FilesProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("family", ["Ubuntu", "Alpine"])
async def test_dry_preview_shows_package_plan_without_applying(family):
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
    assert planned[0].request.name == "Install curl"


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
