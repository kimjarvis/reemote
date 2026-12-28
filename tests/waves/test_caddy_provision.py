# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``caddy.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apk, apt, caddy, dnf, files, server, systemd
from reemote.provision.caddy import CaddyProvisionVars
from reemote.provision.caddy import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.caddy.provision")

PROVISION_ROLE = "caddy.provision"
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
EPEL_STATE_PATH = provision_module.EPEL_STATE_PATH
EPEL_STATE_CONTENT = provision_module.EPEL_STATE_CONTENT
CADDY_PACKAGES = provision_module.CADDY_PACKAGES
CADDY_KEYRING_PATH = provision_module.CADDY_KEYRING_PATH
CADDY_REPO_SRC = provision_module.CADDY_REPO_SRC
CADDY_REPO_FILENAME = provision_module.CADDY_REPO_FILENAME
CADDY_KEYID = provision_module.CADDY_KEYID
CADDY_KEY_DEST = provision_module.CADDY_KEY_DEST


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
        CaddyProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    major: str | None = "24.04",
    apt_packages: dict | None = None,
    packages: dict | None = None,
    apk_packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    distro_family = {
        "Ubuntu": "Debian",
        "RedHat": "RedHat",
        "Alpine": "Alpine",
    }[entry["family"]]
    host.linux_distribution = {
        "name": entry["family"],
        "family": distro_family,
        "major": major,
        "minor": "",
        "release_meta": {},
    }
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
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


def barriers_of(report, hostname: str = "host1") -> list:
    return [
        record.barrier
        for record in host_records(report, hostname)
        if record.barrier
    ]


async def test_ubuntu_archive_install_uses_archive_package():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"caddy"}
    assert request_names(report, "host1") == ["Install Caddy"]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [
        server.LinuxDistribution,
        apt.AptPackages,
    ]
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is caddy.packages
    assert request.kwargs["update"] is True
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_ubuntu_archive_install_converged_skips_index_refresh():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major="24.04",
        apt_packages={"caddy": ["2.6.2-6ubuntu0.24.04.3"]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {"caddy": ["2.6.2-6ubuntu0.24.04.3"]}
    request = planned_requests(report)[0]
    assert request.func is caddy.packages
    assert request.kwargs["update"] is False


@pytest.mark.parametrize("major", ["22.04", None, "noble"])
async def test_ubuntu_legacy_or_unreadable_major_adds_vendor_repo(major):
    inventory = make_inventory()
    host = make_host(inventory[0], major=major)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"caddy"}
    assert CADDY_KEYRING_PATH in host.existing_files
    assert host.apt_sources
    assert request_names(report, "host1") == [
        "Add Caddy signing key",
        "Add Caddy APT repository",
        "Install Caddy",
    ]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [
        server.LinuxDistribution,
        apt.AptPackages,
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.key,
        apt.repo,
        caddy.packages,
    ]
    assert requests[0].kwargs["dest"] == CADDY_KEY_DEST
    assert requests[0].kwargs["keyid"] == CADDY_KEYID
    assert requests[1].kwargs["src"] == CADDY_REPO_SRC
    assert requests[1].kwargs["filename"] == CADDY_REPO_FILENAME
    assert requests[2].kwargs["update"] is True
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.su.elevates() is False
        assert request.doas.elevates() is False


async def test_ubuntu_vendor_install_then_deprovision_reverses_state():
    install_inventory = make_inventory()
    host = make_host(install_inventory[0], major="22.04")
    await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: host,
    )
    host.services["caddy.service"] = "active"
    host.enabled_services.add("caddy.service")

    remove_inventory = make_inventory()
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.apt_sources == []
    assert CADDY_KEYRING_PATH not in host.existing_files
    assert host.services["caddy.service"] == "inactive"
    assert "caddy.service" not in host.enabled_services
    assert barriers_of(report) == []
    assert request_names(report, "host1") == [
        "Stop and disable caddy",
        "Remove Caddy",
        "Remove the Caddy APT repository",
        "Remove the Caddy signing keyring",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        caddy.packages,
        apt.repo,
        files.file,
    ]
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["present"] is False
    assert requests[2].kwargs["filename"] == CADDY_REPO_FILENAME
    assert requests[3].kwargs["path"] == CADDY_KEYRING_PATH
    assert requests[3].kwargs["present"] is False
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.doas.elevates() is False
        assert request.su.elevates() is False


async def test_redhat_install_adds_epel_marker_and_starts_service():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="9")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "caddy"}
    assert host.remote_files[EPEL_STATE_PATH] == EPEL_STATE_CONTENT.encode()
    assert EPEL_STATE_PATH in host.existing_files
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Record the provisioning-installed EPEL repository",
        "Install Caddy",
        "Start and enable Caddy",
    ]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [dnf.DnfPackages]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        files.install,
        caddy.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["dest"] == EPEL_STATE_PATH
    assert requests[1].kwargs["content"] == EPEL_STATE_CONTENT
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["update"] is True
    assert requests[3].kwargs["service"] == "caddy"
    assert requests[3].kwargs["running"] is True
    assert requests[3].kwargs["enabled"] is True
    for request in requests:
        assert request.sudo.elevates() is True
        assert request.su.elevates() is False
        assert request.doas.elevates() is False


async def test_redhat_install_preserves_preexisting_epel():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={"epel-release": ["9.0"]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "caddy"}
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install Caddy",
        "Start and enable Caddy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        caddy.packages,
        systemd.service,
    ]


async def test_redhat_install_converged_does_not_refresh_index():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={"epel-release": ["9.0"], "caddy": ["2.10.2-1.el9"]},
        services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {
        "epel-release": ["9.0"],
        "caddy": ["2.10.2-1.el9"],
    }
    requests = planned_requests(report)
    caddy_request = next(r for r in requests if r.func is caddy.packages)
    assert caddy_request.kwargs["update"] is False
    assert "Record the provisioning-installed EPEL repository" not in request_names(
        report, "host1"
    )


async def test_redhat_install_then_deprovision_removes_added_epel_and_marker():
    install_inventory = make_inventory("RedHat")
    host = make_host(install_inventory[0], major="9")
    await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: host,
    )

    remove_inventory = make_inventory("RedHat")
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert EPEL_STATE_PATH not in host.existing_files
    assert host.services["caddy.service"] == "inactive"
    assert "caddy.service" not in host.enabled_services
    barriers = barriers_of(report)
    assert len(barriers) == 1 and isinstance(barriers[0], FactRequest)
    assert barriers[0].fact_cls is files.File
    assert barriers[0].args == (EPEL_STATE_PATH,)
    assert request_names(report, "host1") == [
        "Stop and disable caddy",
        "Remove Caddy",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        caddy.packages,
        dnf.packages,
        files.file,
    ]
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["packages"] == EPEL_PACKAGES
    assert requests[2].kwargs["present"] is False
    assert requests[3].kwargs["path"] == EPEL_STATE_PATH
    assert requests[3].kwargs["present"] is False


async def test_redhat_deprovision_preserves_preexisting_epel_when_no_marker():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={"epel-release": ["9.0"], "caddy": ["2.10.2-1.el9"]},
        services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"epel-release": ["9.0"]}
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Stop and disable caddy",
        "Remove Caddy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        caddy.packages,
    ]


async def test_alpine_install_and_remove_use_apk_with_doas():
    install_inventory = make_inventory("Alpine")
    host = make_host(install_inventory[0], major=None)

    install_report, _hosts = await run_waves(
        install_inventory,
        provision_wave(provision_vars(install_inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(CADDY_PACKAGES)
    assert barriers_of(install_report) == []
    assert request_names(install_report, "host1") == ["Install Caddy"]
    install_request = planned_requests(install_report)[0]
    assert install_request.func is apk.packages
    assert install_request.kwargs["packages"] == CADDY_PACKAGES
    assert "present" not in install_request.kwargs
    assert install_request.doas.elevates() is True
    assert install_request.sudo.elevates() is False
    assert install_request.su.elevates() is False

    remove_inventory = make_inventory("Alpine")
    remove_report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert barriers_of(remove_report) == []
    assert request_names(remove_report, "host1") == ["Remove Caddy"]
    remove_request = planned_requests(remove_report)[0]
    assert remove_request.func is apk.packages
    assert remove_request.kwargs["packages"] == CADDY_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert remove_request.doas.elevates() is True
    assert remove_request.sudo.elevates() is False
    assert remove_request.su.elevates() is False


async def test_present_defaults_to_true():
    inventory = make_inventory("Alpine")
    vars_set = resolve_vars(CaddyProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0], major=None)

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(CADDY_PACKAGES)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(CaddyProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(
        inventory[0],
        major=None,
        apk_packages={name: [""] for name in CADDY_PACKAGES},
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        CaddyProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True
    host = make_host(inventory[0], major=None)

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(CADDY_PACKAGES)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(CaddyProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_stops_at_ubuntu_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_shows_alpine_package_plan_without_applying():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], major=None)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apk_packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert len(planned) == 1
    assert planned[0].request.name == "Install Caddy"
    assert planned[0].request.func is apk.packages


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
