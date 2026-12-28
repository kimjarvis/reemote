# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``snap.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import dnf, files, systemd
from reemote.provision.snap import SnapProvisionVars
from reemote.provision.snap import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.snap.provision")

PROVISION_ROLE = "snap.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
PROVISIONED_FAMILIES = provision_module.PROVISIONED_FAMILIES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
SNAPD_PACKAGES = provision_module.SNAPD_PACKAGES
SNAP_SETUP_COMMAND = provision_module.SNAP_SETUP_COMMAND
EPEL_STATE_PATH = provision_module.EPEL_STATE_PATH
EPEL_STATE_CONTENT = provision_module.EPEL_STATE_CONTENT
SNAPD_STATE_PATH = provision_module.SNAPD_STATE_PATH
SNAPD_STATE_CONTENT = provision_module.SNAPD_STATE_CONTENT
SNAP_LINK_CLEANUP_COMMAND = provision_module.SNAP_LINK_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def sudo(command: str) -> str:
    """The exact shell string an elevated RedHat action renders."""
    return f"sudo {command}"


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
        SnapProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    packages: dict | None = None,
    shell_results: dict | None = None,
    services: dict | None = None,
    enabled_services: set[str] | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable"}
    host.packages = packages or {}
    host.shell_results = shell_results or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    return host


def seed_marker(host: SimulatedHost, path: str, content: str) -> None:
    """Seed a provisioning marker file on the host."""
    host.remote_files[path] = content.encode()
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": 644,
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


def barrier_records(report, hostname: str = "host1") -> list:
    return [record for record in host_records(report, hostname) if record.barrier]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert PROVISIONED_FAMILIES == ("RedHat",)
    assert EPEL_PACKAGES == ("epel-release",)
    assert SNAPD_PACKAGES == ("snapd",)
    assert SNAP_SETUP_COMMAND == (
        "sh -c 'set -e; "
        "systemctl enable --now snapd snapd.socket; "
        "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap'"
    )
    assert EPEL_STATE_PATH == "/var/lib/reemote-snap-epel"
    assert EPEL_STATE_CONTENT == "epel-release is managed by provision_snap\n"
    assert SNAPD_STATE_PATH == "/var/lib/reemote-snap-snapd"
    assert SNAPD_STATE_CONTENT == "snapd is managed by provision_snap\n"
    assert SNAP_LINK_CLEANUP_COMMAND == (
        "sh -c 'if [ -L /snap ]; then rm /snap; fi'"
    )


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = SnapProvisionVars()
    assert model.present is True
    assert hash(model) == hash(SnapProvisionVars(present=True))
    with pytest.raises(ValidationError):
        SnapProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ([], False),
        (["snapd"], False),
        (["epel-release"], True),
        (["epel-release-almalinux-altarch"], True),
        (["snapd", "epel-release-almalinux-altarch"], True),
    ],
)
def test_epel_release_installed_matches_release_prefix(names, expected):
    assert provision_module.epel_release_installed(names) is expected


# --- install ------------------------------------------------------------------


async def test_install_missing_both_installs_epel_then_snapd_and_runs_setup():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={sudo(SNAP_SETUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "snapd"}
    assert host.remote_files[EPEL_STATE_PATH] == EPEL_STATE_CONTENT.encode()
    assert host.remote_files[SNAPD_STATE_PATH] == SNAPD_STATE_CONTENT.encode()
    assert EPEL_STATE_PATH in host.existing_files
    assert SNAPD_STATE_PATH in host.existing_files
    assert EPEL_STATE_PATH in host.file_stats
    assert SNAPD_STATE_PATH in host.file_stats
    assert host.ran_shells == [sudo(SNAP_SETUP_COMMAND)]
    assert request_names(report) == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
        "Record ownership of the snapd package",
        "Install snapd",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        files.install,
        dnf.packages,
        files.install,
        dnf.packages,
    ]
    epel_marker, epel_install, snapd_marker, snapd_install = requests
    assert epel_marker.kwargs["dest"] == EPEL_STATE_PATH
    assert epel_marker.kwargs["content"] == EPEL_STATE_CONTENT
    assert epel_marker.kwargs["mode"] == "0644"
    assert epel_install.kwargs["packages"] == EPEL_PACKAGES
    assert "present" not in epel_install.kwargs
    assert snapd_marker.kwargs["dest"] == SNAPD_STATE_PATH
    assert snapd_marker.kwargs["content"] == SNAPD_STATE_CONTENT
    assert snapd_marker.kwargs["mode"] == "0644"
    assert snapd_install.kwargs["packages"] == SNAPD_PACKAGES
    assert "present" not in snapd_install.kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")
    barriers = barrier_records(report)
    assert len(barriers) == 3
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages
    assert barriers[0].barrier.name == "Read installed DNF packages"
    assert isinstance(barriers[1].barrier, FactRequest)
    assert barriers[1].barrier.fact_cls is dnf.DnfRepositories
    assert barriers[1].barrier.name == "Read configured DNF repositories"
    assert isinstance(barriers[2].barrier, ActionRequest)
    assert barriers[2].barrier.action_cls is Shell
    assert barriers[2].barrier.name == "Enable and start snapd"
    assert barriers[2].barrier.kwargs["command"] == SNAP_SETUP_COMMAND
    assert barriers[2].barrier.kwargs["sudo"] is True


@pytest.mark.parametrize(
    "installed", ["epel-release", "epel-release-almalinux-altarch"]
)
async def test_install_with_epel_present_only_records_and_installs_snapd(installed):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={installed: ["10.0"]},
        shell_results={sudo(SNAP_SETUP_COMMAND): dict(OK)},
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

    assert set(host.packages) == {installed, "snapd"}
    assert EPEL_STATE_PATH not in host.remote_files
    assert EPEL_STATE_PATH not in host.existing_files
    assert EPEL_STATE_PATH not in host.file_stats
    assert host.remote_files[SNAPD_STATE_PATH] == SNAPD_STATE_CONTENT.encode()
    assert host.ran_shells == [sudo(SNAP_SETUP_COMMAND)]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [files.install, dnf.packages]
    assert [request.name for request in requests] == [
        "Record ownership of the snapd package",
        "Install snapd",
    ]


async def test_install_with_snapd_present_only_installs_epel():
    inventory = make_inventory()
    host = make_host(inventory[0], packages={"snapd": ["2.66"]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"snapd", "epel-release"}
    assert host.remote_files[EPEL_STATE_PATH] == EPEL_STATE_CONTENT.encode()
    assert SNAPD_STATE_PATH not in host.remote_files
    assert SNAPD_STATE_PATH not in host.existing_files
    assert SNAPD_STATE_PATH not in host.file_stats
    assert host.ran_shells == []
    requests = planned_requests(report)
    assert [request.func for request in requests] == [files.install, dnf.packages]
    assert [request.name for request in requests] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 2
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages
    assert barriers[1].barrier.fact_cls is dnf.DnfRepositories


async def test_install_with_both_packages_present_changes_nothing():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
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

    assert set(host.packages) == {"epel-release", "snapd"}
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert host.file_stats == {}
    assert host.ran_shells == []
    assert planned_requests(report) == []
    assert request_names(report) == []
    barriers = barrier_records(report)
    assert len(barriers) == 2
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages
    assert barriers[1].barrier.fact_cls is dnf.DnfRepositories


async def test_failed_setup_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): {
                "exit_status": 5,
                "stdout": "",
                "stderr": "snap setup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == SNAP_SETUP_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "snap setup failed"
    assert set(host.packages) == {"epel-release", "snapd"}
    assert host.remote_files[SNAPD_STATE_PATH] == SNAPD_STATE_CONTENT.encode()
    assert host.ran_shells == [sudo(SNAP_SETUP_COMMAND)]


# --- deprovision --------------------------------------------------------------


async def test_install_then_deprovision_removes_packages_markers_and_services():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(SNAP_SETUP_COMMAND): dict(OK),
            sudo(SNAP_LINK_CLEANUP_COMMAND): dict(OK),
        },
        services={"snapd.socket": "active", "snapd.service": "active"},
        enabled_services={"snapd.socket", "snapd.service"},
    )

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

    assert host.packages == {}
    assert EPEL_STATE_PATH not in host.remote_files
    assert EPEL_STATE_PATH not in host.existing_files
    assert EPEL_STATE_PATH not in host.file_stats
    assert SNAPD_STATE_PATH not in host.remote_files
    assert SNAPD_STATE_PATH not in host.existing_files
    assert SNAPD_STATE_PATH not in host.file_stats
    assert host.services["snapd.socket"] == "inactive"
    assert host.services["snapd.service"] == "inactive"
    assert host.enabled_services == set()
    assert host.ran_shells == [
        sudo(SNAP_SETUP_COMMAND),
        sudo(SNAP_LINK_CLEANUP_COMMAND),
    ]
    assert request_names(report) == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    barriers = barrier_records(report)
    assert [type(barrier.barrier) for barrier in barriers] == [
        FactRequest,
        FactRequest,
        ActionRequest,
    ]
    assert barriers[0].barrier.fact_cls is files.File
    assert barriers[0].barrier.args == (EPEL_STATE_PATH,)
    assert barriers[1].barrier.fact_cls is files.File
    assert barriers[1].barrier.args == (SNAPD_STATE_PATH,)
    assert barriers[2].barrier.action_cls is Shell
    assert barriers[2].barrier.kwargs["command"] == SNAP_LINK_CLEANUP_COMMAND
    assert barriers[2].barrier.kwargs["sudo"] is True
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        systemd.service,
        dnf.packages,
        files.file,
        dnf.packages,
        files.file,
    ]
    (
        socket_request,
        service_request,
        snapd_remove,
        snapd_marker_remove,
        epel_remove,
        epel_marker_remove,
    ) = requests
    assert socket_request.kwargs["service"] == "snapd.socket"
    assert socket_request.kwargs["running"] is False
    assert socket_request.kwargs["enabled"] is False
    assert service_request.kwargs["service"] == "snapd"
    assert service_request.kwargs["running"] is False
    assert service_request.kwargs["enabled"] is False
    assert snapd_remove.kwargs["packages"] == SNAPD_PACKAGES
    assert snapd_remove.kwargs["present"] is False
    assert snapd_marker_remove.kwargs["path"] == SNAPD_STATE_PATH
    assert snapd_marker_remove.kwargs["present"] is False
    assert epel_remove.kwargs["packages"] == EPEL_PACKAGES
    assert epel_remove.kwargs["present"] is False
    assert epel_marker_remove.kwargs["path"] == EPEL_STATE_PATH
    assert epel_marker_remove.kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_deprovision_without_markers_preserves_packages():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "snapd"}
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert request_names(report) == []
    assert planned_requests(report) == []
    barriers = barrier_records(report)
    assert [barrier.barrier.fact_cls for barrier in barriers] == [files.File, files.File]
    assert [barrier.barrier.args for barrier in barriers] == [
        (EPEL_STATE_PATH,),
        (SNAPD_STATE_PATH,),
    ]


async def test_deprovision_with_only_epel_marker_removes_epel_only():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
    )
    seed_marker(host, EPEL_STATE_PATH, EPEL_STATE_CONTENT)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"snapd"}
    assert EPEL_STATE_PATH not in host.remote_files
    assert EPEL_STATE_PATH not in host.existing_files
    assert EPEL_STATE_PATH not in host.file_stats
    assert host.ran_shells == []
    assert request_names(report) == [
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, files.file]
    barriers = barrier_records(report)
    assert [type(barrier.barrier) for barrier in barriers] == [
        FactRequest,
        FactRequest,
    ]


async def test_deprovision_with_only_snapd_marker_removes_snapd_only():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
        shell_results={sudo(SNAP_LINK_CLEANUP_COMMAND): dict(OK)},
        services={"snapd.socket": "active", "snapd.service": "active"},
        enabled_services={"snapd.socket", "snapd.service"},
    )
    seed_marker(host, SNAPD_STATE_PATH, SNAPD_STATE_CONTENT)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release"}
    assert SNAPD_STATE_PATH not in host.remote_files
    assert SNAPD_STATE_PATH not in host.existing_files
    assert SNAPD_STATE_PATH not in host.file_stats
    assert host.services["snapd.socket"] == "inactive"
    assert host.services["snapd.service"] == "inactive"
    assert host.enabled_services == set()
    assert host.ran_shells == [sudo(SNAP_LINK_CLEANUP_COMMAND)]
    assert request_names(report) == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
    ]
    barriers = barrier_records(report)
    assert [type(barrier.barrier) for barrier in barriers] == [
        FactRequest,
        FactRequest,
        ActionRequest,
    ]
    assert barriers[2].barrier.kwargs["command"] == SNAP_LINK_CLEANUP_COMMAND


async def test_failed_cleanup_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
        shell_results={
            sudo(SNAP_LINK_CLEANUP_COMMAND): {
                "exit_status": 4,
                "stdout": "",
                "stderr": "cleanup failed",
            },
        },
    )
    seed_marker(host, EPEL_STATE_PATH, EPEL_STATE_CONTENT)
    seed_marker(host, SNAPD_STATE_PATH, SNAPD_STATE_CONTENT)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == SNAP_LINK_CLEANUP_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "cleanup failed"
    assert host.packages == {}
    assert EPEL_STATE_PATH not in host.file_stats
    assert SNAPD_STATE_PATH not in host.file_stats
    assert host.ran_shells == [sudo(SNAP_LINK_CLEANUP_COMMAND)]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(SnapProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(SNAP_SETUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "snapd"}
    assert "Install snapd" in request_names(report)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(SnapProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
        shell_results={sudo(SNAP_LINK_CLEANUP_COMMAND): dict(OK)},
    )
    seed_marker(host, EPEL_STATE_PATH, EPEL_STATE_CONTENT)
    seed_marker(host, SNAPD_STATE_PATH, SNAPD_STATE_CONTENT)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert "Remove snapd" in request_names(report)
    assert "Remove the EPEL provisioning marker" in request_names(report)


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SnapProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(SNAP_SETUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", "snapd"}
    assert "Install snapd" in request_names(report)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(SnapProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_present_stops_at_dnf_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert report.records
    assert all(record.planned is None for record in report.records)
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is dnf.DnfPackages


async def test_dry_preview_present_resolves_fact_and_assumes_shell():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.packages == {}
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert report.merged().log == []
    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 2
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome == []
    assert fact_records[1].unknown is False
    assert fact_records[1].outcome == []
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
        "Record ownership of the snapd package",
        "Install snapd",
    ]
    assert [plan.request.func for plan in planned] == [
        files.install,
        dnf.packages,
        files.install,
        dnf.packages,
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is False
    assert action_records[0].assumed is True
    assert action_records[0].estimated is False
    assert action_records[0].outcome == {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    assert action_records[0].barrier.kwargs["command"] == SNAP_SETUP_COMMAND


async def test_dry_preview_deprovision_stops_at_first_marker_fact():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
    )
    seed_marker(host, EPEL_STATE_PATH, EPEL_STATE_CONTENT)
    seed_marker(host, SNAPD_STATE_PATH, SNAPD_STATE_CONTENT)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {"epel-release": ["10.0"], "snapd": ["2.66"]}
    assert EPEL_STATE_PATH in host.file_stats
    assert SNAPD_STATE_PATH in host.file_stats
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert records[0].barrier.fact_cls is files.File
    assert records[0].barrier.args == (EPEL_STATE_PATH,)
    assert planned_requests(report) == []


async def test_dry_preview_deprovision_resolves_markers_and_assumes_cleanup():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={"epel-release": ["10.0"], "snapd": ["2.66"]},
    )
    seed_marker(host, EPEL_STATE_PATH, EPEL_STATE_CONTENT)
    seed_marker(host, SNAPD_STATE_PATH, SNAPD_STATE_CONTENT)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.packages == {"epel-release": ["10.0"], "snapd": ["2.66"]}
    assert EPEL_STATE_PATH in host.file_stats
    assert SNAPD_STATE_PATH in host.file_stats
    assert host.ran_shells == []
    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 2
    assert all(record.unknown is False for record in fact_records)
    assert all(isinstance(record.outcome, dict) for record in fact_records)
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert len(action_records) == 1
    assert action_records[0].unknown is False
    assert action_records[0].assumed is True
    assert action_records[0].estimated is False
    assert action_records[0].outcome == {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    assert (
        action_records[0].barrier.kwargs["command"] == SNAP_LINK_CLEANUP_COMMAND
    )


@pytest.mark.parametrize("family", ["Ubuntu", "Alpine"])
@pytest.mark.parametrize("present", [True, False])
async def test_unprovisioned_families_are_never_contacted(family, present):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host_records(report) == []
    assert report.merged().log == []
    assert host.packages == {}
    assert host.remote_files == {}
    assert host.ran_shells == []


@pytest.mark.parametrize("family", ["Ubuntu", "Alpine", "Archlinux"])
@pytest.mark.parametrize("present", [True, False])
def test_guard_returns_before_first_yield(family, present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="host1", family=family)
    assert list(deploy(host)) == []
