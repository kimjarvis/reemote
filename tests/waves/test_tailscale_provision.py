# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``tailscale.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.provision.tailscale import TailscaleProvisionVars
from reemote.provision.tailscale import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.tailscale.provision")

PROVISION_ROLE = "tailscale.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
SYSTEMD_FAMILIES = provision_module.SYSTEMD_FAMILIES
TAILSCALE_PACKAGES = provision_module.TAILSCALE_PACKAGES
APT_TAILSCALE_PACKAGES = provision_module.APT_TAILSCALE_PACKAGES
ALPINE_TAILSCALE_PACKAGES = provision_module.ALPINE_TAILSCALE_PACKAGES
TAILSCALE_INSTALL_URL = provision_module.TAILSCALE_INSTALL_URL
TAILSCALE_INSTALL_SCRIPT = provision_module.TAILSCALE_INSTALL_SCRIPT
APT_SOURCES_PATH = provision_module.APT_SOURCES_PATH
APT_KEYRING_PATH = provision_module.APT_KEYRING_PATH
DNF_REPO_PATH = provision_module.DNF_REPO_PATH
SYSTEMD_UNIT = provision_module.SYSTEMD_UNIT
OPENRC_UNIT = provision_module.OPENRC_UNIT
TAILSCALE_INSTALL_COMMAND = provision_module.TAILSCALE_INSTALL_COMMAND
STATE_CLEANUP_COMMAND = provision_module.STATE_CLEANUP_COMMAND

INSTALLER_BODY = b"#!/bin/sh\necho tailscale installer\n"
OK = {"exit_status": 0, "stdout": "", "stderr": ""}
ELEVATION_PREFIX = {"Ubuntu": "sudo ", "RedHat": "sudo ", "Alpine": "doas -n "}


def elevated_command(family: str, command: str) -> str:
    """The exact shell ``SimulatedHost`` records once elevation wraps *command*."""
    return f"{ELEVATION_PREFIX[family]}{command}"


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
        TailscaleProvisionVars,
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
    remote_files: dict | None = None,
    existing_files: set | None = None,
    file_stats: dict | None = None,
    shell_results: dict | None = None,
    url_bodies: dict | None = None,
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
    host.shell_results = shell_results or {}
    host.url_bodies = url_bodies or {}
    return host


def seed_file(host: SimulatedHost, path: str, content: bytes) -> None:
    """Seed an existing file on the simulated host."""
    host.remote_files[path] = content
    host.existing_files.add(path)
    host.file_stats[path] = {
        "mode": 644,
        "user": "root",
        "group": "root",
        "size": len(content),
    }


def request_names(report, hostname: str = "host1") -> list[str]:
    return [entry.name for entry in report.merged().log if entry.host == hostname]


def host_records(report, hostname: str = "host1") -> list:
    return [record for record in report.records if record.host == hostname]


def planned_requests(report, hostname: str = "host1") -> list:
    return [
        record.planned.request
        for record in host_records(report, hostname)
        if record.planned
    ]


def shell_barriers(report, hostname: str = "host1") -> list[ActionRequest]:
    return [
        record.barrier
        for record in host_records(report, hostname)
        if isinstance(record.barrier, ActionRequest)
    ]


def assert_elevated_by(request, tool: str | None) -> None:
    """Exactly the expected escalation tool (or none) is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def assert_shell_request(barrier: ActionRequest, command: str, tool: str) -> None:
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == command
    for name in ("sudo", "doas", "su"):
        assert barrier.kwargs.get(name, False) is (name == tool)


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert SYSTEMD_FAMILIES == ("Ubuntu", "RedHat")
    assert TAILSCALE_PACKAGES == ("tailscale",)
    assert APT_TAILSCALE_PACKAGES == ("tailscale", "tailscale-archive-keyring")
    assert ALPINE_TAILSCALE_PACKAGES == ("tailscale", "tailscale-openrc")
    assert TAILSCALE_INSTALL_URL == "https://tailscale.com/install.sh"
    assert TAILSCALE_INSTALL_SCRIPT == "/tmp/reemote-tailscale-install.sh"
    assert APT_SOURCES_PATH == "/etc/apt/sources.list.d/tailscale.list"
    assert APT_KEYRING_PATH == "/usr/share/keyrings/tailscale-archive-keyring.gpg"
    assert DNF_REPO_PATH == "/etc/yum.repos.d/tailscale.repo"
    assert SYSTEMD_UNIT == "tailscaled"
    assert OPENRC_UNIT == "tailscale"
    assert 'sh "/tmp/reemote-tailscale-install.sh"' in TAILSCALE_INSTALL_COMMAND
    assert "rm -rf /var/lib/tailscale" in STATE_CLEANUP_COMMAND
    assert "rm -rf /var/run/tailscale" in STATE_CLEANUP_COMMAND
    assert "rm -f /var/log/tailscaled.log" in STATE_CLEANUP_COMMAND
    assert "rm -f /tmp/reemote-tailscale-install.sh" in STATE_CLEANUP_COMMAND


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = TailscaleProvisionVars()
    assert model.present is True
    assert hash(model) == hash(TailscaleProvisionVars(present=True))
    with pytest.raises(ValidationError):
        TailscaleProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


# --- install ------------------------------------------------------------------


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat"])
async def test_systemd_family_install_stages_runs_and_starts(family):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results={elevated_command(family, TAILSCALE_INSTALL_COMMAND): dict(OK)},
        url_bodies={TAILSCALE_INSTALL_URL: INSTALLER_BODY},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.remote_files[TAILSCALE_INSTALL_SCRIPT] == INSTALLER_BODY
    assert TAILSCALE_INSTALL_SCRIPT in host.existing_files
    assert host.ran_shells == [elevated_command(family, TAILSCALE_INSTALL_COMMAND)]
    assert host.services[f"{SYSTEMD_UNIT}.service"] == "active"
    assert f"{SYSTEMD_UNIT}.service" in host.enabled_services
    assert host.apt_packages == {}
    assert host.packages == {}
    assert request_names(report, "host1") == [
        "Download Tailscale installer",
        "Start the Tailscale daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [files.download, systemd.service]
    download_request, service_request = requests
    assert download_request.kwargs["src"] == TAILSCALE_INSTALL_URL
    assert download_request.kwargs["dest"] == TAILSCALE_INSTALL_SCRIPT
    assert download_request.kwargs["mode"] == "0644"
    assert_elevated_by(download_request, None)
    assert service_request.kwargs["service"] == SYSTEMD_UNIT
    assert service_request.kwargs["running"] is True
    assert service_request.kwargs["enabled"] is True
    assert_elevated_by(service_request, "sudo")
    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Install Tailscale"
    assert_shell_request(barriers[0], TAILSCALE_INSTALL_COMMAND, "sudo")


async def test_alpine_install_installs_apk_packages_and_starts_openrc():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_TAILSCALE_PACKAGES)
    assert host.openrc_service_states["default"][OPENRC_UNIT] == "started"
    assert OPENRC_UNIT in host.openrc_runlevels["default"]
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert request_names(report, "host1") == [
        "Install tailscale",
        "Start the Tailscale daemon",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apk.packages, openrc.service]
    assert requests[0].kwargs["packages"] == ALPINE_TAILSCALE_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == OPENRC_UNIT
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")
    assert shell_barriers(report) == []


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_deprovision_stops_purges_removes_repo_and_cleans_state():
    inventory = make_inventory("Ubuntu")
    seeded_apt = {name: ["1.0"] for name in APT_TAILSCALE_PACKAGES}
    sources_body = b"deb https://pkgs.tailscale.com/stable/ubuntu noble main\n"
    keyring_body = b"tailscale-archive-keyring"
    host = make_host(
        inventory[0],
        apt_packages=dict(seeded_apt),
        services={f"{SYSTEMD_UNIT}.service": "active"},
        enabled_services={f"{SYSTEMD_UNIT}.service"},
        shell_results={
            elevated_command("Ubuntu", STATE_CLEANUP_COMMAND): dict(OK),
        },
    )
    seed_file(host, APT_SOURCES_PATH, sources_body)
    seed_file(host, APT_KEYRING_PATH, keyring_body)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services[f"{SYSTEMD_UNIT}.service"] == "inactive"
    assert f"{SYSTEMD_UNIT}.service" not in host.enabled_services
    for path in (APT_SOURCES_PATH, APT_KEYRING_PATH):
        assert path not in host.remote_files
        assert path not in host.existing_files
        assert path not in host.file_stats
    assert host.ran_shells == [
        elevated_command("Ubuntu", STATE_CLEANUP_COMMAND)
    ]
    assert request_names(report, "host1") == [
        "Stop the Tailscale daemon",
        "Remove tailscale",
        "Remove the Tailscale apt source list",
        "Remove the Tailscale apt keyring",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        apt.packages,
        files.file,
        files.file,
    ]
    stop_request, remove_request, sources_request, keyring_request = requests
    assert stop_request.kwargs["service"] == SYSTEMD_UNIT
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert remove_request.kwargs["packages"] == APT_TAILSCALE_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert remove_request.kwargs["purge"] is True
    assert sources_request.kwargs["path"] == APT_SOURCES_PATH
    assert sources_request.kwargs["present"] is False
    assert keyring_request.kwargs["path"] == APT_KEYRING_PATH
    assert keyring_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")
    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Tailscale state and staged installer"
    assert_shell_request(barriers[0], STATE_CLEANUP_COMMAND, "sudo")


async def test_redhat_deprovision_stops_removes_repo_and_cleans_state():
    inventory = make_inventory("RedHat")
    seeded_packages = {name: ["1.0"] for name in TAILSCALE_PACKAGES}
    repo_body = b"[tailscale-stable]\nbaseurl=https://pkgs.tailscale.com/stable/rhel/9\n"
    host = make_host(
        inventory[0],
        packages=dict(seeded_packages),
        services={f"{SYSTEMD_UNIT}.service": "active"},
        enabled_services={f"{SYSTEMD_UNIT}.service"},
        shell_results={
            elevated_command("RedHat", STATE_CLEANUP_COMMAND): dict(OK),
        },
    )
    seed_file(host, DNF_REPO_PATH, repo_body)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services[f"{SYSTEMD_UNIT}.service"] == "inactive"
    assert f"{SYSTEMD_UNIT}.service" not in host.enabled_services
    assert DNF_REPO_PATH not in host.remote_files
    assert DNF_REPO_PATH not in host.existing_files
    assert DNF_REPO_PATH not in host.file_stats
    assert host.ran_shells == [
        elevated_command("RedHat", STATE_CLEANUP_COMMAND)
    ]
    assert request_names(report, "host1") == [
        "Stop the Tailscale daemon",
        "Remove tailscale",
        "Remove the Tailscale dnf repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
        files.file,
    ]
    stop_request, remove_request, repo_request = requests
    assert stop_request.kwargs["service"] == SYSTEMD_UNIT
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert remove_request.kwargs["packages"] == TAILSCALE_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert repo_request.kwargs["path"] == DNF_REPO_PATH
    assert repo_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")
    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Tailscale state and staged installer"
    assert_shell_request(barriers[0], STATE_CLEANUP_COMMAND, "sudo")


async def test_alpine_deprovision_stops_removes_apk_and_cleans_state():
    inventory = make_inventory("Alpine")
    seeded_apk = {name: ["1.0"] for name in ALPINE_TAILSCALE_PACKAGES}
    host = make_host(
        inventory[0],
        apk_packages=dict(seeded_apk),
        openrc_service_states={"default": {OPENRC_UNIT: "started"}},
        openrc_runlevels={"default": [OPENRC_UNIT]},
        shell_results={
            elevated_command("Alpine", STATE_CLEANUP_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert OPENRC_UNIT not in host.openrc_service_states.get("default", {})
    assert OPENRC_UNIT not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [
        elevated_command("Alpine", STATE_CLEANUP_COMMAND)
    ]
    assert request_names(report, "host1") == [
        "Stop the Tailscale daemon",
        "Remove tailscale",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    stop_request, remove_request = requests
    assert stop_request.kwargs["service"] == OPENRC_UNIT
    assert stop_request.kwargs["running"] is False
    assert stop_request.kwargs["enabled"] is False
    assert remove_request.kwargs["packages"] == ALPINE_TAILSCALE_PACKAGES
    assert remove_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Tailscale state and staged installer"
    assert_shell_request(barriers[0], STATE_CLEANUP_COMMAND, "doas")


# --- shell failures -----------------------------------------------------------


@pytest.mark.parametrize("family", ["Ubuntu", "RedHat"])
async def test_installer_failure_raises_command_error_and_skips_service(family):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results={
            elevated_command(family, TAILSCALE_INSTALL_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "installer failed",
            },
        },
        url_bodies={TAILSCALE_INSTALL_URL: INSTALLER_BODY},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == TAILSCALE_INSTALL_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "installer failed"
    assert host.remote_files[TAILSCALE_INSTALL_SCRIPT] == INSTALLER_BODY
    assert host.ran_shells == [elevated_command(family, TAILSCALE_INSTALL_COMMAND)]
    assert f"{SYSTEMD_UNIT}.service" not in host.services
    assert f"{SYSTEMD_UNIT}.service" not in host.enabled_services


@pytest.mark.parametrize(
    ("family", "tool"),
    [("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas")],
)
async def test_cleanup_failure_raises_command_error(family, tool):
    inventory = make_inventory(family)
    seeded_apt = {name: ["1.0"] for name in APT_TAILSCALE_PACKAGES}
    seeded_dnf = {name: ["1.0"] for name in TAILSCALE_PACKAGES}
    seeded_apk = {name: ["1.0"] for name in ALPINE_TAILSCALE_PACKAGES}
    host = make_host(
        inventory[0],
        apt_packages=dict(seeded_apt) if family == "Ubuntu" else {},
        packages=dict(seeded_dnf) if family == "RedHat" else {},
        apk_packages=dict(seeded_apk) if family == "Alpine" else {},
        services=(
            {f"{SYSTEMD_UNIT}.service": "active"}
            if family == "RedHat"
            else {}
        ),
        enabled_services=(
            {f"{SYSTEMD_UNIT}.service"} if family == "RedHat" else set()
        ),
        openrc_service_states=(
            {"default": {OPENRC_UNIT: "started"}}
            if family == "Alpine"
            else {}
        ),
        openrc_runlevels=(
            {"default": [OPENRC_UNIT]} if family == "Alpine" else {}
        ),
        shell_results={
            elevated_command(family, STATE_CLEANUP_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "cleanup failed",
            },
        },
    )
    if family == "Ubuntu":
        seed_file(host, APT_SOURCES_PATH, b"deb line\n")
        seed_file(host, APT_KEYRING_PATH, b"keyring")
    elif family == "RedHat":
        seed_file(host, DNF_REPO_PATH, b"[tailscale-stable]\n")

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == STATE_CLEANUP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "cleanup failed"
    assert host.ran_shells == [
        elevated_command(family, STATE_CLEANUP_COMMAND)
    ]
    if family == "Ubuntu":
        assert host.apt_packages == {}
        assert APT_SOURCES_PATH not in host.remote_files
        assert APT_KEYRING_PATH not in host.remote_files
    elif family == "RedHat":
        assert host.packages == {}
        assert DNF_REPO_PATH not in host.remote_files
        assert host.services[f"{SYSTEMD_UNIT}.service"] == "inactive"
    else:
        assert host.apk_packages == {}
        assert OPENRC_UNIT not in host.openrc_service_states.get("default", {})
    assert elevated_command(family, STATE_CLEANUP_COMMAND).startswith(
        f"{tool} "
    )


# --- variables ----------------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("Alpine")
    vars_set = resolve_vars(TailscaleProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_TAILSCALE_PACKAGES)
    assert request_names(report, "host1") == [
        "Install tailscale",
        "Start the Tailscale daemon",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(TailscaleProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apk_packages={name: ["1.0"] for name in ALPINE_TAILSCALE_PACKAGES},
        openrc_service_states={"default": {OPENRC_UNIT: "started"}},
        openrc_runlevels={"default": [OPENRC_UNIT]},
        shell_results={
            elevated_command("Alpine", STATE_CLEANUP_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert request_names(report, "host1") == [
        "Stop the Tailscale daemon",
        "Remove tailscale",
    ]
    assert len(shell_barriers(report)) == 1


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        TailscaleProvisionVars,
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

    assert set(host.apk_packages) == set(ALPINE_TAILSCALE_PACKAGES)
    assert request_names(report, "host1") == [
        "Install tailscale",
        "Start the Tailscale daemon",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(TailscaleProvisionVars, PROVISION_ROLE, inventory)


# --- dry preview and family guard --------------------------------------------


async def test_dry_preview_systemd_install_plans_download_and_stops_at_shell():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.remote_files == {}
    assert host.ran_shells == []
    assert host.services == {}
    assert [request.name for request in planned_requests(report)] == [
        "Download Tailscale installer"
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is True
    assert_shell_request(
        action_records[0].barrier, TAILSCALE_INSTALL_COMMAND, "sudo"
    )


async def test_dry_preview_alpine_install_plans_both_operations():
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
    assert [request.name for request in planned_requests(report)] == [
        "Install tailscale",
        "Start the Tailscale daemon",
    ]
    assert [request.func for request in planned_requests(report)] == [
        apk.packages,
        openrc.service,
    ]


async def test_dry_preview_deprovision_plans_without_mutating():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={name: ["1.0"] for name in APT_TAILSCALE_PACKAGES},
        services={f"{SYSTEMD_UNIT}.service": "active"},
        enabled_services={f"{SYSTEMD_UNIT}.service"},
    )
    seed_file(host, APT_SOURCES_PATH, b"deb line\n")
    seed_file(host, APT_KEYRING_PATH, b"keyring")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.apt_packages) == set(APT_TAILSCALE_PACKAGES)
    assert host.services[f"{SYSTEMD_UNIT}.service"] == "active"
    assert APT_SOURCES_PATH in host.remote_files
    assert APT_KEYRING_PATH in host.remote_files
    assert host.ran_shells == []
    assert [request.name for request in planned_requests(report)] == [
        "Stop the Tailscale daemon",
        "Remove tailscale",
        "Remove the Tailscale apt source list",
        "Remove the Tailscale apt keyring",
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is True
    assert_shell_request(
        action_records[0].barrier, STATE_CLEANUP_COMMAND, "sudo"
    )


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
