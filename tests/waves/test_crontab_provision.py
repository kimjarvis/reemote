# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``crontab.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, openrc, systemd
from reemote.provision.crontab import CrontabProvisionVars
from reemote.provision.crontab import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.crontab.provision")

PROVISION_ROLE = "crontab.provision"
UBUNTU_CRON_PACKAGES = provision_module.UBUNTU_CRON_PACKAGES
REDHAT_CRON_PACKAGES = provision_module.REDHAT_CRON_PACKAGES
ALPINE_CRON_PACKAGES = provision_module.ALPINE_CRON_PACKAGES
UBUNTU_CRON_UNIT = provision_module.UBUNTU_CRON_UNIT
REDHAT_CRON_UNIT = provision_module.REDHAT_CRON_UNIT
ALPINE_CRON_SERVICE = provision_module.ALPINE_CRON_SERVICE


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
        CrontabProvisionVars,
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
    services: dict | None = None,
    enabled_services: set | None = None,
    openrc_service_states: dict | None = None,
    openrc_runlevels: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.openrc_service_states = openrc_service_states or {}
    host.openrc_runlevels = openrc_runlevels or {}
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


async def test_ubuntu_install_installs_cron_and_starts_service():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_CRON_PACKAGES)
    assert host.services[f"{UBUNTU_CRON_UNIT}.service"] == "active"
    assert f"{UBUNTU_CRON_UNIT}.service" in host.enabled_services
    assert request_names(report, "host1") == ["Install cron", "Enable and start cron"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, systemd.service]
    assert requests[0].kwargs["packages"] == UBUNTU_CRON_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == UBUNTU_CRON_UNIT
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
        assert request.su.elevates() is False


async def test_ubuntu_deprovision_stops_service_and_purges_package():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"cron": ["3.0-1ubuntu1"]},
        services={"cron.service": "active"},
        enabled_services={"cron.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services["cron.service"] == "inactive"
    assert "cron.service" not in host.enabled_services
    assert request_names(report, "host1") == [
        "Stop and disable cron",
        "Remove cron",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, apt.packages]
    assert requests[0].kwargs["service"] == UBUNTU_CRON_UNIT
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == UBUNTU_CRON_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
        assert request.su.elevates() is False


async def test_redhat_install_installs_cronie_and_starts_service():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_CRON_PACKAGES)
    assert host.services[f"{REDHAT_CRON_UNIT}.service"] == "active"
    assert f"{REDHAT_CRON_UNIT}.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install cronie",
        "Enable and start crond",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, systemd.service]
    assert requests[0].kwargs["packages"] == REDHAT_CRON_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == REDHAT_CRON_UNIT
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
        assert request.su.elevates() is False


async def test_redhat_deprovision_stops_service_and_removes_package():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"cronie": ["1.5.7-1.el9"]},
        services={"crond.service": "active"},
        enabled_services={"crond.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services["crond.service"] == "inactive"
    assert "crond.service" not in host.enabled_services
    assert request_names(report, "host1") == [
        "Stop and disable crond",
        "Remove cronie",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, dnf.packages]
    assert requests[0].kwargs["service"] == REDHAT_CRON_UNIT
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == REDHAT_CRON_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
        assert request.su.elevates() is False


async def test_alpine_install_installs_busybox_suid_and_starts_crond():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_CRON_PACKAGES)
    assert host.openrc_service_states["default"][ALPINE_CRON_SERVICE] == "started"
    assert ALPINE_CRON_SERVICE in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install busybox-suid",
        "Enable and start crond",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apk.packages, openrc.service]
    assert requests[0].kwargs["packages"] == ALPINE_CRON_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == ALPINE_CRON_SERVICE
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
        assert request.su.elevates() is False


async def test_alpine_deprovision_stops_service_and_removes_package():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"busybox-suid": ["1.37.0-r18"]},
        openrc_service_states={"default": {ALPINE_CRON_SERVICE: "started"}},
        openrc_runlevels={"default": [ALPINE_CRON_SERVICE]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert ALPINE_CRON_SERVICE not in host.openrc_service_states.get("default", {})
    assert ALPINE_CRON_SERVICE not in host.openrc_runlevels.get("default", [])
    assert request_names(report, "host1") == [
        "Stop and disable crond",
        "Remove busybox-suid",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    assert requests[0].kwargs["service"] == ALPINE_CRON_SERVICE
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_CRON_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert request.doas.elevates() is True
        assert request.sudo.elevates() is False
        assert request.su.elevates() is False


async def test_converged_host_plans_no_changes():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"cron": ["3.0-1ubuntu1"]},
        services={"cron.service": "active"},
        enabled_services={"cron.service"},
    )

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"cron": ["3.0-1ubuntu1"]}
    assert host.services["cron.service"] == "active"
    assert "cron.service" in host.enabled_services


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(CrontabProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_CRON_PACKAGES)
    assert request_names(report, "host1") == [
        "Install cronie",
        "Enable and start crond",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(CrontabProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"cronie": ["1.5.7-1.el9"]},
        services={"crond.service": "active"},
        enabled_services={"crond.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == [
        "Stop and disable crond",
        "Remove cronie",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        CrontabProvisionVars,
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

    assert set(host.packages) == set(REDHAT_CRON_PACKAGES)
    assert request_names(report, "host1") == [
        "Install cronie",
        "Enable and start crond",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(CrontabProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_plans_requests_without_applying():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apk_packages == {}
    assert host.openrc_service_states == {}
    assert host.openrc_runlevels == {}
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install busybox-suid",
        "Enable and start crond",
    ]
    assert [plan.request.func for plan in planned] == [apk.packages, openrc.service]


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
