# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``caddy.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import (
    apk,
    apt,
    caddy,
    dnf,
    files,
    openrc,
    selinux,
    server,
    systemd,
)
from reemote.modules.files.files import (
    InstallValidateCommand,
    _install_spool_path,
)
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
DEFAULT_LISTEN_PORT = provision_module.DEFAULT_LISTEN_PORT
CADDYFILE_PATH = provision_module.CADDYFILE_PATH
CADDYFILE_STATE_PATH = provision_module.CADDYFILE_STATE_PATH
CADDYFILE_STATE_CONTENT = provision_module.CADDYFILE_STATE_CONTENT
CADDYFILE_VALIDATE = provision_module.CADDYFILE_VALIDATE
SELINUX_PORT_TYPE = provision_module.SELINUX_PORT_TYPE
SELINUX_PORT_STATE_PATH = provision_module.SELINUX_PORT_STATE_PATH


def caddyfile_content(port: int) -> str:
    return f':{port} {{\n\trespond "Caddy provisioned by reemote"\n}}\n'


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
    listen_port: int | None = None,
):
    """Resolve the wave's role variables with optional call-site overrides."""
    overrides: dict = {"present": present}
    if listen_port is not None:
        overrides["listen_port"] = listen_port
    return resolve_vars(
        CaddyProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides=overrides,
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


def log_entry(report, name: str, hostname: str = "host1"):
    return next(
        entry
        for entry in report.merged().log
        if entry.host == hostname and entry.name == name
    )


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
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install Caddy",
        "Start and enable Caddy",
    ]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [
        server.LinuxDistribution,
        apt.AptPackages,
        files.File,
    ]
    assert barriers[2].args == (CADDYFILE_STATE_PATH,)
    requests = planned_requests(report)
    assert len(requests) == 2
    request = requests[0]
    assert request.func is caddy.packages
    assert request.kwargs["update"] is True
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False
    service_request = requests[1]
    assert service_request.func is systemd.service
    assert service_request.kwargs["service"] == "caddy"
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    assert service_request.sudo.elevates() is True
    assert service_request.su.elevates() is False
    assert service_request.doas.elevates() is False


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
        "Start and enable Caddy",
    ]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [
        server.LinuxDistribution,
        apt.AptPackages,
        files.File,
    ]
    assert barriers[2].args == (CADDYFILE_STATE_PATH,)
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.key,
        apt.repo,
        caddy.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["dest"] == CADDY_KEY_DEST
    assert requests[0].kwargs["keyid"] == CADDY_KEYID
    assert requests[1].kwargs["src"] == CADDY_REPO_SRC
    assert requests[1].kwargs["filename"] == CADDY_REPO_FILENAME
    assert requests[2].kwargs["update"] is True
    assert requests[3].kwargs["service"] == "caddy"
    assert requests[3].kwargs["running"] is True
    assert requests[3].kwargs["enabled"] is True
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
    barriers = barriers_of(report)
    assert len(barriers) == 1 and isinstance(barriers[0], FactRequest)
    assert barriers[0].fact_cls is files.File
    assert barriers[0].args == (CADDYFILE_STATE_PATH,)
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
    by_args = {barrier.args: barrier.fact_cls for barrier in barriers}
    assert by_args[(CADDYFILE_STATE_PATH,)] is files.File
    assert by_args[(SELINUX_PORT_STATE_PATH,)] is files.FileContents
    assert any(b.fact_cls is dnf.DnfPackages for b in barriers)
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
    host.repositories = [
        {
            "repoid": "epel",
            "name": "EPEL",
            "options": {"enabled": "1"},
            "filename": "/etc/yum.repos.d/epel.repo",
        }
    ]

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "caddy"}
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Install Caddy",
        "Start and enable Caddy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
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
    host.repositories = [
        {
            "repoid": "epel",
            "name": "EPEL",
            "options": {"enabled": "1"},
            "filename": "/etc/yum.repos.d/epel.repo",
        }
    ]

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
    assert len(barriers) == 3
    assert all(isinstance(barrier, FactRequest) for barrier in barriers)
    assert [barrier.fact_cls for barrier in barriers] == [
        files.File,
        files.File,
        files.FileContents,
    ]
    assert barriers[0].args == (EPEL_STATE_PATH,)
    assert barriers[1].args == (CADDYFILE_STATE_PATH,)
    assert barriers[2].args == (SELINUX_PORT_STATE_PATH,)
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
    assert host.openrc_service_states["default"]["caddy"] == "started"
    assert "caddy" in host.openrc_runlevels["default"]
    install_barriers = barriers_of(install_report)
    assert len(install_barriers) == 1
    assert isinstance(install_barriers[0], FactRequest)
    assert install_barriers[0].fact_cls is files.File
    assert install_barriers[0].args == (CADDYFILE_STATE_PATH,)
    assert request_names(install_report, "host1") == [
        "Install Caddy",
        "Start and enable Caddy",
    ]
    install_requests = planned_requests(install_report)
    assert len(install_requests) == 2
    install_request = install_requests[0]
    assert install_request.func is apk.packages
    assert install_request.kwargs["packages"] == CADDY_PACKAGES
    assert "present" not in install_request.kwargs
    assert install_request.doas.elevates() is True
    assert install_request.sudo.elevates() is False
    assert install_request.su.elevates() is False
    service_request = install_requests[1]
    assert service_request.func is openrc.service
    assert service_request.kwargs["service"] == "caddy"
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    assert "restarted" not in service_request.kwargs
    assert service_request.doas.elevates() is True
    assert service_request.sudo.elevates() is False
    assert service_request.su.elevates() is False

    remove_inventory = make_inventory("Alpine")
    remove_report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    remove_barriers = barriers_of(remove_report)
    assert len(remove_barriers) == 1
    assert isinstance(remove_barriers[0], FactRequest)
    assert remove_barriers[0].fact_cls is files.File
    assert remove_barriers[0].args == (CADDYFILE_STATE_PATH,)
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
        preview_barriers=True,
    )

    assert host.apk_packages == {}
    planned = [record.planned for record in report.records if record.planned]
    assert len(planned) == 2
    assert planned[0].request.name == "Install Caddy"
    assert planned[0].request.func is apk.packages
    assert planned[1].request.name == "Start and enable Caddy"
    assert planned[1].request.func is openrc.service


async def test_default_listen_port_leaves_packaged_caddyfile_untouched():
    for family, major in (("Ubuntu", "24.04"), ("RedHat", "9"), ("Alpine", None)):
        inventory = make_inventory(family)
        host = make_host(inventory[0], major=major)

        report, _hosts = await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry, host=host: host,
        )

        assert CADDYFILE_PATH not in host.remote_files
        assert CADDYFILE_STATE_PATH not in host.existing_files
        assert CADDYFILE_STATE_PATH not in host.remote_files
        assert "Write the Caddyfile" not in request_names(report, "host1")
        if family == "Alpine":
            assert host.openrc_service_states["default"]["caddy"] == "started"
            assert "caddy" in host.openrc_runlevels["default"]
        else:
            assert host.services["caddy.service"] == "active"
            assert "caddy.service" in host.enabled_services


@pytest.mark.parametrize(
    ("family", "major"),
    [("Ubuntu", "24.04"), ("RedHat", "9")],
)
async def test_non_default_listen_port_writes_caddyfile_and_reloads(family, major):
    inventory = make_inventory(family)
    host = make_host(inventory[0], major=major)
    expected = caddyfile_content(8085)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == expected.encode()
    assert host.remote_files[CADDYFILE_STATE_PATH] == CADDYFILE_STATE_CONTENT.encode()
    assert CADDYFILE_STATE_PATH in host.existing_files
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services
    requests = planned_requests(report)
    config_request = next(r for r in requests if r.func is caddy.config)
    assert config_request.name == "Write the Caddyfile"
    assert config_request.kwargs["content"] == expected
    assert config_request.kwargs["reload"] is True
    assert config_request.sudo.elevates() is True
    assert config_request.doas.elevates() is False
    marker_request = next(
        r for r in requests if r.name == "Record the wave-managed Caddyfile"
    )
    assert marker_request.func is files.install
    assert marker_request.kwargs["content"] == CADDYFILE_STATE_CONTENT
    assert marker_request.kwargs["dest"] == CADDYFILE_STATE_PATH
    assert marker_request.kwargs["mode"] == "0644"
    assert marker_request.sudo.elevates() is True
    service_request = next(r for r in requests if r.func is systemd.service)
    assert service_request.kwargs["service"] == "caddy"
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    if family == "Ubuntu":
        assert request_names(report, "host1") == [
            "Install Caddy",
            "Write the Caddyfile",
            "Record the wave-managed Caddyfile",
            "Start and enable Caddy",
        ]
        assert [request.func for request in requests] == [
            caddy.packages,
            caddy.config,
            files.install,
            systemd.service,
        ]
    else:
        assert request_names(report, "host1") == [
            "Install EPEL repository",
            "Record the provisioning-installed EPEL repository",
            "Install Caddy",
            "Label the Caddy listen port for SELinux",
            "Record the wave-managed SELinux port label",
            "Write the Caddyfile",
            "Record the wave-managed Caddyfile",
            "Start and enable Caddy",
        ]
        assert [request.func for request in requests] == [
            dnf.packages,
            files.install,
            caddy.packages,
            selinux.port,
            files.install,
            caddy.config,
            files.install,
            systemd.service,
        ]
        assert host.selinux_ports == {"tcp": {8085: SELINUX_PORT_TYPE}}
        assert host.remote_files[SELINUX_PORT_STATE_PATH] == b"8085\n"
        assert SELINUX_PORT_STATE_PATH in host.existing_files

    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == expected.encode()
    assert log_entry(second_report, "Write the Caddyfile").changed is False
    assert (
        log_entry(second_report, "Record the wave-managed Caddyfile").changed is False
    )
    assert log_entry(second_report, "Start and enable Caddy").changed is False


async def test_non_default_listen_port_on_alpine_writes_file_and_restarts_only_on_change():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], major=None)
    expected = caddyfile_content(8085)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == expected.encode()
    assert host.remote_files[CADDYFILE_STATE_PATH] == CADDYFILE_STATE_CONTENT.encode()
    assert CADDYFILE_STATE_PATH in host.existing_files
    assert host.openrc_service_states["default"]["caddy"] == "started"
    assert "caddy" in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install Caddy",
        "Write the Caddyfile",
        "Record the wave-managed Caddyfile",
        "Start and enable Caddy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        files.install,
        openrc.service,
    ]
    write_request = requests[1]
    assert write_request.name == "Write the Caddyfile"
    assert write_request.kwargs["content"] == expected
    assert write_request.kwargs["dest"] == CADDYFILE_PATH
    assert write_request.kwargs["mode"] == "0644"
    assert write_request.kwargs["validate"] == CADDYFILE_VALIDATE
    assert write_request.doas.elevates() is True
    marker_request = requests[2]
    assert marker_request.name == "Record the wave-managed Caddyfile"
    assert marker_request.kwargs["content"] == CADDYFILE_STATE_CONTENT
    assert marker_request.kwargs["dest"] == CADDYFILE_STATE_PATH
    assert marker_request.kwargs["mode"] == "0644"
    assert marker_request.doas.elevates() is True
    service_request = requests[3]
    assert service_request.name == "Start and enable Caddy"
    assert service_request.kwargs["service"] == "caddy"
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    assert service_request.kwargs["restarted"] is True

    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == expected.encode()
    assert request_names(second_report, "host1") == [
        "Install Caddy",
        "Record the wave-managed Caddyfile",
        "Start and enable Caddy",
    ]
    assert (
        log_entry(second_report, "Record the wave-managed Caddyfile").changed is False
    )
    second_service = next(
        request
        for request in planned_requests(second_report)
        if request.func is openrc.service
    )
    assert "restarted" not in second_service.kwargs


async def test_alpine_caddyfile_validation_failure_leaves_file_and_marker_absent():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], major=None)
    host.fail_validate.add(_install_spool_path(CADDYFILE_PATH))

    with pytest.raises(CommandError):
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True, listen_port=8085)),
            host_factory=lambda entry: host,
        )

    assert CADDYFILE_PATH not in host.remote_files
    assert CADDYFILE_STATE_PATH not in host.existing_files
    assert CADDYFILE_STATE_PATH not in host.remote_files
    assert "caddy" not in host.openrc_runlevels.get("default", [])


async def test_alpine_caddyfile_convergence_validation_failure_preserves_file(
    monkeypatch,
):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], major=None)
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )
    assert host.remote_files[CADDYFILE_PATH] == caddyfile_content(8085).encode()

    service_actions = []
    original = host.set_openrc_service_state

    def record(service: str, action: str) -> None:
        service_actions.append((service, action))
        original(service, action)

    monkeypatch.setattr(host, "set_openrc_service_state", record)
    host.fail_validate.add(_install_spool_path(CADDYFILE_PATH))

    with pytest.raises(CommandError):
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    assert host.remote_files[CADDYFILE_PATH] == caddyfile_content(8085).encode()
    assert CADDYFILE_STATE_PATH in host.existing_files
    assert host.remote_files[CADDYFILE_STATE_PATH] == CADDYFILE_STATE_CONTENT.encode()
    assert service_actions == []


def test_alpine_validate_template_matches_caddy_config():
    spool = _install_spool_path(CADDYFILE_PATH)
    rendered = InstallValidateCommand(
        validate=CADDYFILE_VALIDATE, spool=spool, dest=CADDYFILE_PATH
    ).shell()
    assert rendered == caddy.CaddyConfigValidation.command(spool)


async def test_default_present_preserves_unmanaged_caddyfile():
    inventory = make_inventory()
    host = make_host(inventory[0], major="24.04")
    original = b':80 {\n\trespond "mine"\n}\n'
    host.remote_files[CADDYFILE_PATH] = original

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == original
    assert CADDYFILE_STATE_PATH not in host.existing_files
    assert "Write the Caddyfile" not in request_names(report, "host1")


@pytest.mark.parametrize(
    ("family", "major"),
    [("Ubuntu", "24.04"), ("RedHat", "9"), ("Alpine", None)],
)
async def test_present_default_converges_wave_managed_caddyfile(family, major):
    inventory = make_inventory(family)
    host = make_host(inventory[0], major=major)
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )
    assert host.remote_files[CADDYFILE_PATH] == caddyfile_content(8085).encode()

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == caddyfile_content(
        DEFAULT_LISTEN_PORT
    ).encode()
    assert CADDYFILE_STATE_PATH in host.existing_files
    if family == "Alpine":
        assert host.openrc_service_states["default"]["caddy"] == "started"
        assert "caddy" in host.openrc_runlevels["default"]
        write_request = next(
            r for r in planned_requests(report) if r.name == "Write the Caddyfile"
        )
        assert write_request.kwargs["validate"] == CADDYFILE_VALIDATE
        service_request = next(
            r for r in planned_requests(report) if r.func is openrc.service
        )
        assert service_request.kwargs["restarted"] is True
    else:
        assert host.services["caddy.service"] == "active"
        assert "caddy.service" in host.enabled_services
        config_request = next(
            r for r in planned_requests(report) if r.func is caddy.config
        )
        assert config_request.kwargs["content"] == caddyfile_content(
            DEFAULT_LISTEN_PORT
        )
        assert config_request.kwargs["reload"] is True

    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[CADDYFILE_PATH] == caddyfile_content(
        DEFAULT_LISTEN_PORT
    ).encode()
    if family == "Alpine":
        second_service = next(
            r for r in planned_requests(second_report) if r.func is openrc.service
        )
        assert "restarted" not in second_service.kwargs
    else:
        assert log_entry(second_report, "Write the Caddyfile").changed is False


@pytest.mark.parametrize(
    ("family", "major"),
    [("Ubuntu", "24.04"), ("RedHat", "9"), ("Alpine", None)],
)
async def test_deprovision_removes_wave_managed_caddyfile_and_marker(family, major):
    inventory = make_inventory(family)
    host = make_host(inventory[0], major=major)
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )
    assert CADDYFILE_PATH in host.remote_files
    assert CADDYFILE_STATE_PATH in host.existing_files

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert CADDYFILE_PATH not in host.remote_files
    assert CADDYFILE_PATH not in host.existing_files
    assert CADDYFILE_STATE_PATH not in host.remote_files
    assert CADDYFILE_STATE_PATH not in host.existing_files
    if family == "Ubuntu":
        assert request_names(report, "host1") == [
            "Stop and disable caddy",
            "Remove Caddy",
            "Remove the Caddyfile",
            "Remove the Caddyfile provisioning marker",
            "Remove the Caddy APT repository",
            "Remove the Caddy signing keyring",
        ]
        assert [request.func for request in planned_requests(report)] == [
            systemd.service,
            caddy.packages,
            files.file,
            files.file,
            apt.repo,
            files.file,
        ]
    elif family == "RedHat":
        assert request_names(report, "host1") == [
            "Stop and disable caddy",
            "Remove Caddy",
            "Remove the wave-managed SELinux port label",
            "Remove the SELinux port provisioning marker",
            "Remove the Caddyfile",
            "Remove the Caddyfile provisioning marker",
            "Remove the provisioning-installed EPEL repository",
            "Remove the EPEL provisioning marker",
        ]
        assert [request.func for request in planned_requests(report)] == [
            systemd.service,
            caddy.packages,
            selinux.port,
            files.file,
            files.file,
            files.file,
            dnf.packages,
            files.file,
        ]
        assert host.selinux_ports == {}
        assert SELINUX_PORT_STATE_PATH not in host.remote_files
    else:
        assert request_names(report, "host1") == [
            "Remove Caddy",
            "Remove the Caddyfile",
            "Remove the Caddyfile provisioning marker",
        ]
        assert [request.func for request in planned_requests(report)] == [
            apk.packages,
            files.file,
            files.file,
        ]

    reinstall_inventory = make_inventory(family)
    reinstall_report, _hosts = await run_waves(
        reinstall_inventory,
        provision_wave(provision_vars(reinstall_inventory, True)),
        host_factory=lambda entry: host,
    )

    assert CADDYFILE_PATH not in host.remote_files
    assert "Write the Caddyfile" not in request_names(reinstall_report, "host1")
    assert CADDYFILE_STATE_PATH not in host.existing_files


async def test_redhat_selinux_label_precedes_caddy_config_and_is_idempotent():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="10")

    first, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    label_entry = log_entry(first, "Label the Caddy listen port for SELinux")
    assert label_entry.changed is True
    label_request = next(
        r for r in planned_requests(first) if r.func is selinux.port
    )
    assert label_request.kwargs == {
        "protocol": "tcp",
        "port_num": 8085,
        "se_type": "http_port_t",
    }
    assert label_request.sudo.elevates() is True

    second, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert (
        log_entry(second, "Label the Caddy listen port for SELinux").changed is False
    )
    assert SELINUX_PORT_STATE_PATH in host.existing_files
    assert host.remote_files[SELINUX_PORT_STATE_PATH] == b"8085\n"


async def test_redhat_selinux_preexisting_label_is_not_marked_or_removed():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="10")
    host.selinux_ports = {"tcp": {8085: "http_port_t"}}

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert SELINUX_PORT_STATE_PATH not in host.existing_files

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.selinux_ports == {"tcp": {8085: "http_port_t"}}


async def test_redhat_selinux_disabled_skips_port_labeling():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="10")
    host.selinux_mode = {"mode": "disabled", "config_mode": "", "policy": ""}

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )

    assert host.selinux_ports == {}
    assert SELINUX_PORT_STATE_PATH not in host.existing_files


async def test_redhat_returning_to_default_port_removes_wave_port_label():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="10")
    host.selinux_ports = {"tcp": {80: "http_port_t"}}

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, listen_port=8085)),
        host_factory=lambda entry: host,
    )
    assert host.selinux_ports == {"tcp": {80: "http_port_t", 8085: "http_port_t"}}

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.selinux_ports == {"tcp": {80: "http_port_t"}}
    assert SELINUX_PORT_STATE_PATH not in host.existing_files


def test_family_guard_returns_before_first_yield():
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
