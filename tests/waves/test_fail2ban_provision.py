# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``fail2ban.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, fail2ban, files, openrc, systemd
from reemote.provision.fail2ban import Fail2banProvisionVars
from reemote.provision.fail2ban import provision as provision_wave
from reemote.stages import CheckpointRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.fail2ban.provision")

PROVISION_ROLE = "fail2ban.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
FAIL2BAN_PACKAGES = provision_module.FAIL2BAN_PACKAGES
ALPINE_PACKAGES = provision_module.ALPINE_PACKAGES
EL_PACKAGES = provision_module.EL_PACKAGES
EL_REMOVE_PACKAGES = provision_module.EL_REMOVE_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
JAIL_PATH = provision_module.JAIL_PATH
JAIL_CONTENT = provision_module.JAIL_CONTENT
ALPINE_JAIL_CONTENT = provision_module.ALPINE_JAIL_CONTENT
CONFIG_NAMES = provision_module.CONFIG_NAMES
SERVICE_NAME = provision_module.SERVICE_NAME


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
        Fail2banProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def jail_stats(content: str) -> dict:
    return {
        "mode": 644,
        "user": "root",
        "group": "root",
        "size": len(content.encode()),
    }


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
    remote_files: dict | None = None,
    existing_files: set | None = None,
    file_stats: dict | None = None,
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
    host.remote_files = remote_files or {}
    host.existing_files = set(existing_files or ())
    host.file_stats = file_stats or {}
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


async def test_ubuntu_install_installs_jail_and_reloads():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(FAIL2BAN_PACKAGES)
    assert host.remote_files[JAIL_PATH] == JAIL_CONTENT.encode()
    assert JAIL_PATH in host.existing_files
    assert host.file_stats[JAIL_PATH] == jail_stats(JAIL_CONTENT)
    assert host.services[f"{SERVICE_NAME}.service"] == "active"
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.packages,
        files.install,
        systemd.service,
        fail2ban.reload_config,
    ]
    install_request, jail_request, service_request, reload_request = requests
    assert install_request.kwargs["packages"] == FAIL2BAN_PACKAGES
    assert "present" not in install_request.kwargs
    assert jail_request.kwargs["content"] == JAIL_CONTENT
    assert jail_request.kwargs["dest"] == JAIL_PATH
    assert jail_request.kwargs["user"] == "root"
    assert jail_request.kwargs["group"] == "root"
    assert jail_request.kwargs["mode"] == "0644"
    assert jail_request.name in CONFIG_NAMES
    assert service_request.kwargs["service"] == SERVICE_NAME
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    assert "present" not in reload_request.kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, CheckpointRequest)
    assert barriers[0].barrier.name == "fail2ban configured"
    assert barriers[0].unknown is False
    assert barriers[0].outcome is not None


async def test_ubuntu_install_is_idempotent_and_skips_reload():
    inventory = make_inventory()
    host = make_host(inventory[0])

    first_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert "Reload the jail policy" in request_names(first_report, "host1")

    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(FAIL2BAN_PACKAGES)
    assert host.remote_files[JAIL_PATH] == JAIL_CONTENT.encode()
    assert host.services[f"{SERVICE_NAME}.service"] == "active"
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert request_names(second_report, "host1") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
    ]
    assert "Reload the jail policy" not in request_names(second_report, "host1")
    assert all(
        record.log.changed is False
        for record in host_records(second_report)
        if record.log is not None
    )


async def test_ubuntu_deprovision_stops_file_and_purges_package():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"fail2ban": ["1.0.2-1"]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
        remote_files={JAIL_PATH: JAIL_CONTENT.encode()},
        existing_files={JAIL_PATH},
        file_stats={JAIL_PATH: jail_stats(JAIL_CONTENT)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    assert JAIL_PATH not in host.remote_files
    assert JAIL_PATH not in host.existing_files
    assert JAIL_PATH not in host.file_stats
    assert request_names(report, "host1") == [
        "Stop and disable fail2ban",
        "Remove the sshd jail fragment",
        "Remove fail2ban",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        files.file,
        apt.packages,
    ]
    stop_request, jail_request, remove_request = requests
    assert stop_request.kwargs["service"] == SERVICE_NAME
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert jail_request.kwargs["path"] == JAIL_PATH
    assert jail_request.kwargs["present"] is False
    assert remove_request.kwargs["packages"] == FAIL2BAN_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert remove_request.kwargs["purge"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_records(report) == []


async def test_redhat_install_adds_epel_installs_and_reloads():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(EPEL_PACKAGES) | set(EL_PACKAGES)
    assert host.remote_files[JAIL_PATH] == JAIL_CONTENT.encode()
    assert host.services[f"{SERVICE_NAME}.service"] == "active"
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        files.install,
        systemd.service,
        fail2ban.reload_config,
    ]
    epel_request, install_request, jail_request, service_request, _reload = requests
    assert epel_request.kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in epel_request.kwargs
    assert install_request.kwargs["packages"] == EL_PACKAGES
    assert "present" not in install_request.kwargs
    assert jail_request.kwargs["content"] == JAIL_CONTENT
    assert jail_request.kwargs["dest"] == JAIL_PATH
    assert service_request.kwargs["service"] == SERVICE_NAME
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_deprovision_keeps_epel_and_removes_fail2ban():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            "epel-release": ["9.0-1.el9"],
            "fail2ban": ["1.1.0-1.el9"],
            "fail2ban-firewalld": ["1.1.0-1.el9"],
            "fail2ban-server": ["1.1.0-1.el9"],
            "fail2ban-sendmail": ["1.1.0-1.el9"],
            "fail2ban-selinux": ["1.1.0-1.el9"],
        },
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
        remote_files={JAIL_PATH: JAIL_CONTENT.encode()},
        existing_files={JAIL_PATH},
        file_stats={JAIL_PATH: jail_stats(JAIL_CONTENT)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"epel-release": ["9.0-1.el9"]}
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    assert JAIL_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Stop and disable fail2ban",
        "Remove the sshd jail fragment",
        "Remove fail2ban packages",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        files.file,
        dnf.packages,
    ]
    stop_request, jail_request, remove_request = requests
    assert stop_request.kwargs["service"] == SERVICE_NAME
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert jail_request.kwargs["path"] == JAIL_PATH
    assert jail_request.kwargs["present"] is False
    assert remove_request.kwargs["packages"] == EL_REMOVE_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert remove_request.kwargs["extra_uninstall_args"] == (
        "--setopt=clean_requirements_on_remove=False"
    )
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_records(report) == []


async def test_alpine_install_writes_polling_jail_and_starts_service():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_PACKAGES)
    assert host.remote_files[JAIL_PATH] == ALPINE_JAIL_CONTENT.encode()
    assert host.file_stats[JAIL_PATH] == jail_stats(ALPINE_JAIL_CONTENT)
    assert host.openrc_service_states["default"][SERVICE_NAME] == "started"
    assert SERVICE_NAME in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        files.install,
        openrc.service,
        fail2ban.reload_config,
    ]
    install_request, jail_request, service_request, _reload = requests
    assert install_request.kwargs["packages"] == ALPINE_PACKAGES
    assert "present" not in install_request.kwargs
    assert jail_request.kwargs["content"] == ALPINE_JAIL_CONTENT
    assert jail_request.kwargs["dest"] == JAIL_PATH
    assert service_request.kwargs["service"] == SERVICE_NAME
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")


async def test_alpine_deprovision_stops_service_and_removes_package():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"fail2ban": ["1.1.0-r0"]},
        openrc_service_states={"default": {SERVICE_NAME: "started"}},
        openrc_runlevels={"default": [SERVICE_NAME]},
        remote_files={JAIL_PATH: ALPINE_JAIL_CONTENT.encode()},
        existing_files={JAIL_PATH},
        file_stats={JAIL_PATH: jail_stats(ALPINE_JAIL_CONTENT)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert SERVICE_NAME not in host.openrc_service_states.get("default", {})
    assert SERVICE_NAME not in host.openrc_runlevels.get("default", [])
    assert JAIL_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Stop and disable fail2ban",
        "Remove the sshd jail fragment",
        "Remove fail2ban",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        openrc.service,
        files.file,
        apk.packages,
    ]
    stop_request, jail_request, remove_request = requests
    assert stop_request.kwargs["service"] == SERVICE_NAME
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert jail_request.kwargs["path"] == JAIL_PATH
    assert jail_request.kwargs["present"] is False
    assert remove_request.kwargs["packages"] == ALPINE_PACKAGES
    assert remove_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_records(report) == []


async def test_only_changed_hosts_receive_the_reload():
    inventory = make_inventory("Ubuntu", "converged") + make_inventory(
        "Ubuntu", "fresh"
    )
    converged = make_host(
        inventory[0],
        apt_packages={"fail2ban": ["1.0.2-1"]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
        remote_files={JAIL_PATH: JAIL_CONTENT.encode()},
        existing_files={JAIL_PATH},
        file_stats={JAIL_PATH: jail_stats(JAIL_CONTENT)},
    )
    fresh = make_host(inventory[1])
    hosts = {"converged": converged, "fresh": fresh}

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: hosts[entry["host"]],
    )

    assert request_names(report, "converged") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
    ]
    assert request_names(report, "fresh") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]
    assert set(fresh.apt_packages) == set(FAIL2BAN_PACKAGES)


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(Fail2banProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(EPEL_PACKAGES) | set(EL_PACKAGES)
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(Fail2banProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={"fail2ban": ["1.0.2-1"]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
        remote_files={JAIL_PATH: JAIL_CONTENT.encode()},
        existing_files={JAIL_PATH},
        file_stats={JAIL_PATH: jail_stats(JAIL_CONTENT)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == [
        "Stop and disable fail2ban",
        "Remove the sshd jail fragment",
        "Remove fail2ban",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        Fail2banProvisionVars,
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

    assert set(host.apt_packages) == set(FAIL2BAN_PACKAGES)
    assert request_names(report, "host1") == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
        "Reload the jail policy",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(Fail2banProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = Fail2banProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Fail2banProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_stops_at_checkpoint_without_applying():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert host.remote_files == {}
    assert host.existing_files == set()
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install fail2ban",
        "Enable the sshd jail",
        "Start and enable fail2ban",
    ]
    assert [plan.request.func for plan in planned] == [
        apt.packages,
        files.install,
        systemd.service,
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, CheckpointRequest)
    assert barriers[0].barrier.name == "fail2ban configured"
    assert barriers[0].unknown is True


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("family", ["Archlinux", "Debian"])
def test_family_guard_returns_before_first_yield(family, present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []


def test_supported_families_and_helpers_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert provision_module.jail_content("Ubuntu") == JAIL_CONTENT
    assert provision_module.jail_content("RedHat") == JAIL_CONTENT
    assert provision_module.jail_content("Alpine") == ALPINE_JAIL_CONTENT
    assert provision_module.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert provision_module.privilege_kwargs("RedHat") == {"sudo": True}
    assert provision_module.privilege_kwargs("Alpine") == {"doas": True}
    assert provision_module.privilege_kwargs("Unknown") == {"sudo": True}
