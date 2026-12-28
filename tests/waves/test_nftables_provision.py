# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``nftables.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files
from reemote.provision.nftables import NftablesProvisionVars
from reemote.provision.nftables import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.nftables.provision")

PROVISION_ROLE = "nftables.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
NFTABLES_PACKAGES = provision_module.NFTABLES_PACKAGES
MARKER_PATH = provision_module.MARKER_PATH
MARKER_CONTENT = provision_module.MARKER_CONTENT

FAMILIES = {
    "Ubuntu": {
        "package_func": apt.packages,
        "fact_cls": apt.AptPackages,
        "fact_name": "Read installed APT packages",
        "state": "apt_packages",
        "tool": "sudo",
    },
    "RedHat": {
        "package_func": dnf.packages,
        "fact_cls": dnf.DnfPackages,
        "fact_name": "Read installed DNF packages",
        "state": "packages",
        "tool": "sudo",
    },
    "Alpine": {
        "package_func": apk.packages,
        "fact_cls": apk.ApkInstalledPackages,
        "fact_name": "Read installed APK packages",
        "state": "apk_packages",
        "tool": "doas",
    },
}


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
        NftablesProvisionVars,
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
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    return host


def seed_installed(host: SimulatedHost, family: str) -> None:
    """Seed ``nftables`` as already installed in the family's package store."""
    getattr(host, FAMILIES[family]["state"])["nftables"] = ["1.0"]


def seed_marker(host: SimulatedHost) -> None:
    """Seed the provisioning marker file as a regular file on the host."""
    host.remote_files[MARKER_PATH] = MARKER_CONTENT.encode()
    host.existing_files.add(MARKER_PATH)
    host.file_stats[MARKER_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(MARKER_CONTENT),
    }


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


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert NFTABLES_PACKAGES == ("nftables",)
    assert MARKER_PATH == "/var/lib/reemote-nftables-installed"
    assert MARKER_CONTENT == "nftables was installed by provision_nftables\n"


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = NftablesProvisionVars()
    assert model.present is True
    assert hash(model) == hash(NftablesProvisionVars(present=True))
    with pytest.raises(ValidationError):
        NftablesProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_install_missing_package_installs_and_records_marker(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(getattr(host, config["state"])) == {"nftables"}
    assert host.remote_files[MARKER_PATH] == MARKER_CONTENT.encode()
    assert MARKER_PATH in host.existing_files
    assert MARKER_PATH in host.file_stats
    assert request_names(report, "host1") == [
        "Install nftables",
        "Record provisioning-installed nftables",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is config["fact_cls"]
    assert barriers[0].barrier.name == config["fact_name"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        config["package_func"],
        files.install,
    ]
    install_request, marker_request = requests
    assert install_request.kwargs["packages"] == NFTABLES_PACKAGES
    assert "present" not in install_request.kwargs
    assert marker_request.kwargs["dest"] == MARKER_PATH
    assert marker_request.kwargs["content"] == MARKER_CONTENT
    assert marker_request.kwargs["mode"] == "0644"
    for request in requests:
        assert_elevated_by(request, config["tool"])


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_install_preexisting_package_does_not_record_marker(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])
    seed_installed(host, family)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert "nftables" in getattr(host, config["state"])
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert MARKER_PATH not in host.file_stats
    requests = planned_requests(report)
    assert [request.func for request in requests] == [config["package_func"]]
    assert [request.name for request in requests] == ["Install nftables"]
    assert_elevated_by(requests[0], config["tool"])
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert barriers[0].barrier.fact_cls is config["fact_cls"]


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_install_then_deprovision_removes_package_and_marker(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, config["state"]) == {}
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert MARKER_PATH not in host.file_stats
    assert request_names(report, "host1") == [
        "Remove provisioning-installed nftables",
        "Remove the nftables provisioning marker",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.File
    assert barriers[0].barrier.args == (MARKER_PATH,)
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        config["package_func"],
        files.file,
    ]
    remove_request, marker_request = requests
    assert remove_request.kwargs["packages"] == NFTABLES_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert remove_request.kwargs.get("purge", False) is (family == "Ubuntu")
    assert marker_request.kwargs["path"] == MARKER_PATH
    assert marker_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, config["tool"])


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_deprovision_without_marker_preserves_preexisting_package(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])
    seed_installed(host, family)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert "nftables" in getattr(host, config["state"])
    assert MARKER_PATH not in host.file_stats
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.File
    assert barriers[0].barrier.args == (MARKER_PATH,)


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(NftablesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert "nftables" in host.packages
    assert [request.name for request in planned_requests(report)] == [
        "Install nftables",
        "Record provisioning-installed nftables",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(NftablesProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(inventory[0], packages={"nftables": ["1.0"]})
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert MARKER_PATH not in host.file_stats
    assert request_names(report, "host1") == [
        "Remove provisioning-installed nftables",
        "Remove the nftables provisioning marker",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        NftablesProvisionVars,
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

    assert "nftables" in host.packages
    assert [request.name for request in planned_requests(report)] == [
        "Install nftables",
        "Record provisioning-installed nftables",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(NftablesProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat", "Alpine"])
async def test_dry_preview_stops_at_install_fact_barrier(family):
    config = FAMILIES[family]
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert getattr(host, config["state"]) == {}
    assert MARKER_PATH not in host.existing_files
    assert report.records
    assert all(record.planned is None for record in report.records)
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is config["fact_cls"]


async def test_dry_preview_resolves_fact_and_plans_install_and_marker():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.apt_packages == {}
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert report.merged().log == []
    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome == []
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install nftables",
        "Record provisioning-installed nftables",
    ]
    assert [plan.request.func for plan in planned] == [apt.packages, files.install]


async def test_dry_preview_deprovision_stops_at_marker_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0], apt_packages={"nftables": ["1.0"]})
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {"nftables": ["1.0"]}
    assert MARKER_PATH in host.file_stats
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert records[0].barrier.fact_cls is files.File
    assert records[0].barrier.args == (MARKER_PATH,)
    assert planned_requests(report) == []


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
