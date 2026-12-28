# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``firewalld.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import dnf, server, systemd
from reemote.provision.firewalld import FirewalldProvisionVars
from reemote.provision.firewalld import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.firewalld.provision")

PROVISION_ROLE = "firewalld.provision"
FIREWALLD_PACKAGE = provision_module.FIREWALLD_PACKAGE
FIREWALLD_PACKAGES = provision_module.FIREWALLD_PACKAGES
FIREWALLD_UNIT = provision_module.FIREWALLD_UNIT
XT_SET_MODULE = provision_module.XT_SET_MODULE

XT_SET_MODULE_INFO = {"size": "16384", "instances": 1, "state": "Live"}


def make_inventory(family: str = "RedHat", host: str = "host1") -> list[dict]:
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
        FirewalldProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
    kernel_modules: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.kernel_modules = kernel_modules or {}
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


def barrier_records(report, hostname: str = "host1") -> list:
    return [record for record in host_records(report, hostname) if record.barrier]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


async def test_redhat_install_installs_package_and_starts_service():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FIREWALLD_PACKAGES)
    assert host.services[f"{FIREWALLD_UNIT}.service"] == "active"
    assert f"{FIREWALLD_UNIT}.service" in host.enabled_services
    assert barrier_records(report) == []
    assert request_names(report, "host1") == [
        "Install firewalld",
        "Enable and start firewalld",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, systemd.service]
    install_request, service_request = requests
    assert install_request.kwargs["packages"] == FIREWALLD_PACKAGES
    assert "present" not in install_request.kwargs
    assert service_request.kwargs["service"] == FIREWALLD_UNIT
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_install_is_idempotent():
    inventory = make_inventory()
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

    assert set(host.packages) == set(FIREWALLD_PACKAGES)
    assert host.services[f"{FIREWALLD_UNIT}.service"] == "active"
    assert all(
        record.log.changed is False
        for record in host_records(second_report)
        if record.log is not None
    )


async def test_redhat_deprovision_stops_service_unloads_xt_set_and_removes_package():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={FIREWALLD_PACKAGE: ["2.3.1-1.el9"]},
        services={f"{FIREWALLD_UNIT}.service": "active"},
        enabled_services={f"{FIREWALLD_UNIT}.service"},
        kernel_modules={XT_SET_MODULE: dict(XT_SET_MODULE_INFO)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services[f"{FIREWALLD_UNIT}.service"] == "inactive"
    assert f"{FIREWALLD_UNIT}.service" not in host.enabled_services
    assert XT_SET_MODULE not in host.kernel_modules
    assert request_names(report, "host1") == [
        "Stop and disable firewalld",
        "Unload xt_set before removing ipset",
        "Remove firewalld",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        server.modprobe,
        dnf.packages,
    ]
    stop_request, module_request, remove_request = requests
    assert stop_request.kwargs["service"] == FIREWALLD_UNIT
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert module_request.kwargs["module"] == XT_SET_MODULE
    assert module_request.kwargs["present"] is False
    assert remove_request.kwargs["packages"] == FIREWALLD_PACKAGES
    assert remove_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_deprovision_without_firewalld_skips_module_unload():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        kernel_modules={XT_SET_MODULE: dict(XT_SET_MODULE_INFO)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert XT_SET_MODULE in host.kernel_modules
    assert request_names(report, "host1") == [
        "Stop and disable firewalld",
        "Remove firewalld",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, dnf.packages]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages


async def test_redhat_install_then_deprovision_reverses_state():
    install_inventory = make_inventory()
    host = make_host(install_inventory[0])
    await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: host,
    )
    host.services[f"{FIREWALLD_UNIT}.service"] = "active"
    host.enabled_services.add(f"{FIREWALLD_UNIT}.service")
    host.kernel_modules[XT_SET_MODULE] = dict(XT_SET_MODULE_INFO)

    remove_inventory = make_inventory()
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services[f"{FIREWALLD_UNIT}.service"] == "inactive"
    assert f"{FIREWALLD_UNIT}.service" not in host.enabled_services
    assert XT_SET_MODULE not in host.kernel_modules
    assert request_names(report, "host1") == [
        "Stop and disable firewalld",
        "Unload xt_set before removing ipset",
        "Remove firewalld",
    ]


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(FirewalldProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FIREWALLD_PACKAGES)
    assert request_names(report, "host1") == [
        "Install firewalld",
        "Enable and start firewalld",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(FirewalldProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(
        inventory[0],
        packages={FIREWALLD_PACKAGE: ["2.3.1-1.el9"]},
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        FirewalldProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(FIREWALLD_PACKAGES)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(FirewalldProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_shows_package_plan_without_applying():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.services == {}
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install firewalld",
        "Enable and start firewalld",
    ]


async def test_dry_preview_stops_at_deprovision_fact_barrier():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={FIREWALLD_PACKAGE: ["2.3.1-1.el9"]},
        services={f"{FIREWALLD_UNIT}.service": "active"},
        enabled_services={f"{FIREWALLD_UNIT}.service"},
        kernel_modules={XT_SET_MODULE: dict(XT_SET_MODULE_INFO)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {FIREWALLD_PACKAGE: ["2.3.1-1.el9"]}
    assert XT_SET_MODULE in host.kernel_modules
    records = host_records(report)
    assert records
    assert records[-1].unknown is True
    assert records[-1].barrier.fact_cls is dnf.DnfPackages


@pytest.mark.parametrize("family", ["Ubuntu", "Alpine"])
async def test_other_families_are_left_alone(family):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services == {}
    assert report.records == []
    assert request_names(report, "host1") == []


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
