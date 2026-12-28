# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``fluent_bit.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apt, dnf, fluent_bit, server
from reemote.provision.fluent_bit import FluentBitProvisionVars
from reemote.provision.fluent_bit import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.fluent_bit.provision")
apt_module = importlib.import_module("reemote.modules.apt.apt")

PROVISION_ROLE = "fluent_bit.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
APT_REPO_FILENAME = provision_module.APT_REPO_FILENAME
APT_REPO_URI_TEMPLATE = provision_module.APT_REPO_URI_TEMPLATE
APT_REPO_COMPONENTS = provision_module.APT_REPO_COMPONENTS
REPO_KEY_URL = provision_module.REPO_KEY_URL
SERVICE_NAME = provision_module.SERVICE_NAME

APT_SOURCES_PATH = f"/etc/apt/sources.list.d/{APT_REPO_FILENAME}.sources"
APT_KEYRING_PATH = f"/etc/apt/keyrings/{APT_REPO_FILENAME}.asc"

KEY_TEXT = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    "\n"
    "mQINBFakeCannedArmoredKeyBodyForOfflineTests0000000000000000000\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)
KEY_BYTES = KEY_TEXT.encode()


@pytest.fixture
def canned_key_fetch(monkeypatch):
    """Replace apt's control-side key fetch with a canned armored-key stub."""
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return KEY_BYTES

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_fetch)
    return fetched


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
        FluentBitProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    codename: str | None = "noble",
    apt_packages: dict | None = None,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable"}
    family = entry["family"]
    if family == "Ubuntu":
        release_meta = {"VERSION_CODENAME": codename} if codename else {}
        host.linux_distribution = {
            "name": "Ubuntu",
            "family": "Debian",
            "major": "24.04",
            "minor": "",
            "release_meta": release_meta,
        }
    else:
        host.linux_distribution = {
            "name": "AlmaLinux",
            "family": "RedHat",
            "major": "10.0",
            "minor": "",
            "release_meta": {},
        }
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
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


def assert_sudo_only(request) -> None:
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_ubuntu_install_adds_vendor_repo_and_installs(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"fluent-bit"}
    assert APT_KEYRING_PATH in host.existing_files
    assert host.remote_files[APT_KEYRING_PATH] == KEY_BYTES
    assert APT_SOURCES_PATH in host.existing_files
    assert any(
        source["url"] == "https://packages.fluentbit.io/ubuntu/noble"
        and source["distribution"] == "noble"
        for source in host.apt_sources
    )
    assert canned_key_fetch == [REPO_KEY_URL]
    assert request_names(report, "host1") == [
        "Add the Fluent Bit repository",
        "Install Fluent Bit",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.sources_file,
        fluent_bit.install,
    ]
    repo_request, install_request = requests
    assert repo_request.kwargs["filename"] == APT_REPO_FILENAME
    assert repo_request.kwargs["types"] == ("deb",)
    assert repo_request.kwargs["uris"] == (
        APT_REPO_URI_TEMPLATE.format(codename="noble"),
    )
    assert repo_request.kwargs["suites"] == ("noble",)
    assert repo_request.kwargs["components"] == APT_REPO_COMPONENTS
    assert repo_request.kwargs["signed_by"] == REPO_KEY_URL
    assert repo_request.kwargs["update_cache"] is True
    assert "present" not in install_request.kwargs
    for request in requests:
        assert_sudo_only(request)
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert [type(barrier) for barrier in barriers] == [FactRequest]
    assert barriers[0].fact_cls is server.LinuxDistribution


async def test_ubuntu_install_is_idempotent(canned_key_fetch):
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

    assert set(host.apt_packages) == {"fluent-bit"}
    assert len(canned_key_fetch) == 2
    assert all(record.unknown is False for record in host_records(second_report))
    assert all(
        record.log.changed is False
        for record in host_records(second_report)
        if record.log is not None
    )


async def test_ubuntu_provision_then_deprovision_reverses_state(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
    )
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert set(host.apt_packages) == {"fluent-bit"}
    assert host.apt_sources

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.apt_sources == []
    assert host.remote_files.get(APT_SOURCES_PATH) is None
    assert APT_SOURCES_PATH not in host.existing_files
    assert APT_KEYRING_PATH not in host.existing_files
    assert host.remote_files.get(APT_KEYRING_PATH) is None
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    assert host.fluent_bit_version == ""
    assert canned_key_fetch == [REPO_KEY_URL]
    assert request_names(report, "host1") == [
        "Stop and disable Fluent Bit",
        "Remove Fluent Bit",
        "Remove the Fluent Bit repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        fluent_bit.service,
        fluent_bit.install,
        apt.sources_file,
    ]
    stop_request, remove_request, repo_request = requests
    assert stop_request.kwargs["service"] == SERVICE_NAME
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert remove_request.kwargs["present"] is False
    assert repo_request.kwargs["filename"] == APT_REPO_FILENAME
    assert repo_request.kwargs["signed_by"] == REPO_KEY_URL
    assert repo_request.kwargs["present"] is False
    assert repo_request.kwargs["update_cache"] is True
    for request in requests:
        assert_sudo_only(request)
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_redhat_install_enables_epel_and_installs():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "fluent-bit"}
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install Fluent Bit",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        fluent_bit.install,
    ]
    epel_request, install_request = requests
    assert epel_request.kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in epel_request.kwargs
    assert "present" not in install_request.kwargs
    for request in requests:
        assert_sudo_only(request)


async def test_redhat_deprovision_keeps_epel_and_removes_fluent_bit():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release": ["9.0-1.el9"], "fluent-bit": ["4.2.0"]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"epel-release": ["9.0-1.el9"]}
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    assert host.fluent_bit_version == ""
    assert request_names(report, "host1") == [
        "Stop and disable Fluent Bit",
        "Remove Fluent Bit",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        fluent_bit.service,
        fluent_bit.install,
    ]
    stop_request, remove_request = requests
    assert stop_request.kwargs["service"] == SERVICE_NAME
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert remove_request.kwargs["present"] is False
    for request in requests:
        assert_sudo_only(request)
    assert [record.barrier for record in host_records(report) if record.barrier] == []


async def test_missing_ubuntu_codename_raises_before_installing(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(inventory[0], codename=None)

    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    assert host.apt_packages == {}
    assert canned_key_fetch == []


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(FluentBitProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "fluent-bit"}
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install Fluent Bit",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(FluentBitProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"epel-release": ["9.0-1.el9"], "fluent-bit": ["4.2.0"]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"epel-release": ["9.0-1.el9"]}
    assert request_names(report, "host1") == [
        "Stop and disable Fluent Bit",
        "Remove Fluent Bit",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        FluentBitProvisionVars,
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

    assert set(host.packages) == {"epel-release", "fluent-bit"}
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install Fluent Bit",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(FluentBitProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_stops_at_ubuntu_fact_barrier(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.apt_sources == []
    assert canned_key_fetch == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_shows_redhat_plan_without_applying():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert planned
    assert planned[0].request.name == "Install EPEL repository"


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
