# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``postgresql.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, openrc, systemd
from reemote.provision.postgresql import PostgresqlProvisionVars
from reemote.provision.postgresql import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.postgresql.provision")

PROVISION_ROLE = "postgresql.provision"
UBUNTU_PG_PACKAGES = provision_module.UBUNTU_PG_PACKAGES
REDHAT_PG_PACKAGES = provision_module.REDHAT_PG_PACKAGES
REDHAT_REMOVED_PACKAGES = provision_module.REDHAT_REMOVED_PACKAGES
ALPINE_PG_PACKAGES = provision_module.ALPINE_PG_PACKAGES
MODULE_LIST_COMMAND = provision_module.MODULE_LIST_COMMAND
INITDB_COMMAND = provision_module.INITDB_COMMAND
PGDATA_CLEANUP_COMMAND = provision_module.PGDATA_CLEANUP_COMMAND
UBUNTU_PG_SWEEP_COMMAND = provision_module.UBUNTU_PG_SWEEP_COMMAND
MODULE_RESET_COMMAND = provision_module.MODULE_RESET_COMMAND
ALPINE_PG_CLEANUP_COMMAND = provision_module.ALPINE_PG_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}

MODULE_TABLE = (
    "AlmaLinux 9 - AppStream\n"
    "Name        Stream      Profiles                  Summary\n"
    "postgresql  13 [d]      client, server [d]        PostgreSQL module\n"
    "postgresql  16 [e]      client, server [d]        PostgreSQL module\n"
)

# Streams whose string order would pick 9 over 13; the numeric sort must not.
MODULE_TABLE_OLD = (
    "Name        Stream      Profiles                  Summary\n"
    "postgresql  9 [d]       client, server [d]        PostgreSQL module\n"
    "postgresql  13 [d]      client, server [d]        PostgreSQL module\n"
)


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


def doas(command: str) -> str:
    """The exact shell string an elevated Alpine action renders."""
    return f"doas -n {command}"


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
        PostgresqlProvisionVars,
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
    shell_results: dict | None = None,
    enabled_modules: dict | None = None,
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
    host.shell_results = shell_results or {}
    host.enabled_modules = dict(enabled_modules or {})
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
    return [record.barrier for record in host_records(report, hostname) if record.barrier]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


def test_available_streams_parses_the_module_table():
    assert provision_module.available_streams(MODULE_TABLE) == ("13", "16")
    assert provision_module.available_streams("") == ()
    assert provision_module.available_streams(
        "postgresql\npostgresql 16\n"
    ) == ("16",)


@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        ((), None),
        (("13", "16"), "16"),
        (("13", "15"), "15"),
        (("9", "13"), "13"),
    ],
)
def test_pick_stream_prefers_16_then_newest(streams, expected):
    assert provision_module.pick_stream(streams) == expected


async def test_ubuntu_install_installs_packages_and_starts_unit():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PG_PACKAGES)
    assert host.services["postgresql.service"] == "active"
    assert "postgresql.service" in host.enabled_services
    assert host.ran_shells == []
    assert barriers_of(report) == []
    assert request_names(report, "host1") == [
        "Install postgresql and postgresql-contrib",
        "Start and enable postgresql",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["packages"] == UBUNTU_PG_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "postgresql"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_el9_install_enables_stream_installs_inits_and_starts():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODULE_LIST_COMMAND): {
                "exit_status": 0,
                "stdout": MODULE_TABLE,
                "stderr": "",
            },
            sudo(INITDB_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.enabled_modules == {"postgresql": "16"}
    assert set(host.packages) == set(REDHAT_PG_PACKAGES)
    assert host.services["postgresql.service"] == "active"
    assert "postgresql.service" in host.enabled_services
    assert host.ran_shells == [
        sudo(MODULE_LIST_COMMAND),
        sudo(INITDB_COMMAND),
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [
        ActionRequest,
        ActionRequest,
    ]
    assert [barrier.action_cls for barrier in barriers] == [Shell, Shell]
    assert [barrier.kwargs["command"] for barrier in barriers] == [
        MODULE_LIST_COMMAND,
        INITDB_COMMAND,
    ]
    for barrier in barriers:
        assert barrier.kwargs.get("sudo", False) is True
    assert request_names(report, "host1") == [
        "Enable the postgresql:16 module",
        "Install postgresql-server and postgresql-contrib",
        "Start and enable postgresql",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.module,
        dnf.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["module"] == "postgresql"
    assert requests[0].kwargs["stream"] == "16"
    assert requests[1].kwargs["packages"] == REDHAT_PG_PACKAGES
    assert "present" not in requests[1].kwargs
    assert requests[2].kwargs["service"] == "postgresql"
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_el10_install_without_module_skips_module_enable():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODULE_LIST_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "No matching modules",
            },
            sudo(INITDB_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.enabled_modules == {}
    assert set(host.packages) == set(REDHAT_PG_PACKAGES)
    assert request_names(report, "host1") == [
        "Install postgresql-server and postgresql-contrib",
        "Start and enable postgresql",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        systemd.service,
    ]


async def test_redhat_module_probe_falls_back_to_newest_stream():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODULE_LIST_COMMAND): {
                "exit_status": 0,
                "stdout": MODULE_TABLE_OLD,
                "stderr": "",
            },
            sudo(INITDB_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.enabled_modules == {"postgresql": "13"}
    assert request_names(report, "host1")[0] == "Enable the postgresql:13 module"


async def test_redhat_initdb_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        shell_results={
            sudo(MODULE_LIST_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "",
            },
            sudo(INITDB_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "initdb failed",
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
    assert error.command == INITDB_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "initdb failed"
    assert set(host.packages) == set(REDHAT_PG_PACKAGES)
    assert host.services == {}
    assert host.ran_shells == [
        sudo(MODULE_LIST_COMMAND),
        sudo(INITDB_COMMAND),
    ]


async def test_alpine_install_installs_packages_and_starts_openrc_service():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_PG_PACKAGES)
    assert host.openrc_service_states["default"]["postgresql"] == "started"
    assert "postgresql" in host.openrc_runlevels["default"]
    assert host.ran_shells == []
    assert barriers_of(report) == []
    assert request_names(report, "host1") == [
        "Install postgresql17 and postgresql17-contrib",
        "Start and enable postgresql",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        openrc.service,
    ]
    assert requests[0].kwargs["packages"] == ALPINE_PG_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "postgresql"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")


async def test_ubuntu_deprovision_stops_purges_and_sweeps():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"postgresql": [""], "postgresql-contrib": [""]},
        services={"postgresql.service": "active"},
        enabled_services={"postgresql.service"},
        shell_results={sudo(UBUNTU_PG_SWEEP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services["postgresql.service"] == "inactive"
    assert "postgresql.service" not in host.enabled_services
    assert host.ran_shells == [sudo(UBUNTU_PG_SWEEP_COMMAND)]
    assert request_names(report, "host1") == [
        "Stop and disable postgresql",
        "Remove postgresql and postgresql-contrib",
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [ActionRequest]
    assert barriers[0].action_cls is Shell
    assert barriers[0].kwargs["command"] == UBUNTU_PG_SWEEP_COMMAND
    assert barriers[0].kwargs.get("sudo", False) is True
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        apt.packages,
    ]
    assert requests[0].kwargs["service"] == "postgresql"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == UBUNTU_PG_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_deprovision_stops_cleans_data_removes_and_resets_module():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            "postgresql": [""],
            "postgresql-server": [""],
            "postgresql-contrib": [""],
        },
        services={"postgresql.service": "active"},
        enabled_services={"postgresql.service"},
        enabled_modules={"postgresql": "16"},
        shell_results={
            sudo(PGDATA_CLEANUP_COMMAND): dict(OK),
            sudo(MODULE_RESET_COMMAND): dict(OK),
        },
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services["postgresql.service"] == "inactive"
    assert "postgresql.service" not in host.enabled_services
    assert host.ran_shells == [
        sudo(PGDATA_CLEANUP_COMMAND),
        sudo(MODULE_RESET_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable postgresql",
        "Remove postgresql, postgresql-server and postgresql-contrib",
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [
        ActionRequest,
        ActionRequest,
    ]
    assert [barrier.kwargs["command"] for barrier in barriers] == [
        PGDATA_CLEANUP_COMMAND,
        MODULE_RESET_COMMAND,
    ]
    for barrier in barriers:
        assert barrier.kwargs.get("sudo", False) is True
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
    ]
    assert requests[0].kwargs["service"] == "postgresql"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == REDHAT_REMOVED_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_alpine_deprovision_stops_removes_and_cleans_up():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            "postgresql17": [""],
            "postgresql17-contrib": [""],
        },
        openrc_service_states={"default": {"postgresql": "started"}},
        openrc_runlevels={"default": ["postgresql"]},
        shell_results={doas(ALPINE_PG_CLEANUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert "postgresql" not in host.openrc_service_states.get("default", {})
    assert "postgresql" not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [doas(ALPINE_PG_CLEANUP_COMMAND)]
    assert request_names(report, "host1") == [
        "Stop and disable postgresql",
        "Remove postgresql17 and postgresql17-contrib",
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [ActionRequest]
    assert barriers[0].kwargs["command"] == ALPINE_PG_CLEANUP_COMMAND
    assert barriers[0].kwargs.get("doas", False) is True
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        openrc.service,
        apk.packages,
    ]
    assert requests[0].kwargs["service"] == "postgresql"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_PG_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")


async def test_ubuntu_sweep_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"postgresql": [""], "postgresql-contrib": [""]},
        services={"postgresql.service": "active"},
        enabled_services={"postgresql.service"},
        shell_results={
            sudo(UBUNTU_PG_SWEEP_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "purge failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == UBUNTU_PG_SWEEP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "purge failed"
    assert host.apt_packages == {}
    assert host.ran_shells == [sudo(UBUNTU_PG_SWEEP_COMMAND)]


async def test_redhat_cleanup_failure_raises_command_error_before_removal():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            "postgresql": [""],
            "postgresql-server": [""],
            "postgresql-contrib": [""],
        },
        services={"postgresql.service": "active"},
        enabled_services={"postgresql.service"},
        shell_results={
            sudo(PGDATA_CLEANUP_COMMAND): {
                "exit_status": 2,
                "stdout": "",
                "stderr": "cleanup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == PGDATA_CLEANUP_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "cleanup failed"
    assert host.services["postgresql.service"] == "inactive"
    assert set(host.packages) == set(REDHAT_REMOVED_PACKAGES)
    assert host.ran_shells == [sudo(PGDATA_CLEANUP_COMMAND)]


async def test_redhat_module_reset_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={
            "postgresql": [""],
            "postgresql-server": [""],
            "postgresql-contrib": [""],
        },
        services={"postgresql.service": "active"},
        enabled_services={"postgresql.service"},
        shell_results={
            sudo(PGDATA_CLEANUP_COMMAND): dict(OK),
            sudo(MODULE_RESET_COMMAND): {
                "exit_status": 4,
                "stdout": "",
                "stderr": "module reset failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == MODULE_RESET_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "module reset failed"
    assert host.packages == {}
    assert host.ran_shells == [
        sudo(PGDATA_CLEANUP_COMMAND),
        sudo(MODULE_RESET_COMMAND),
    ]


async def test_alpine_cleanup_failure_raises_command_error():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={
            "postgresql17": [""],
            "postgresql17-contrib": [""],
        },
        openrc_service_states={"default": {"postgresql": "started"}},
        openrc_runlevels={"default": ["postgresql"]},
        shell_results={
            doas(ALPINE_PG_CLEANUP_COMMAND): {
                "exit_status": 5,
                "stdout": "",
                "stderr": "cleanup failed",
            },
        },
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == ALPINE_PG_CLEANUP_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "cleanup failed"
    assert host.apk_packages == {}
    assert host.ran_shells == [doas(ALPINE_PG_CLEANUP_COMMAND)]


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(PostgresqlProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PG_PACKAGES)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(PostgresqlProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={"postgresql": [""], "postgresql-contrib": [""]},
        shell_results={sudo(UBUNTU_PG_SWEEP_COMMAND): dict(OK)},
    )

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        PostgresqlProvisionVars,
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

    assert set(host.apt_packages) == set(UBUNTU_PG_PACKAGES)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(PostgresqlProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_ubuntu_shows_plan_without_applying():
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
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install postgresql and postgresql-contrib",
        "Start and enable postgresql",
    ]


async def test_dry_preview_stops_at_redhat_probe_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert barrier.action_cls is Shell
    assert barrier.kwargs["command"] == MODULE_LIST_COMMAND
    assert barrier.kwargs.get("sudo", False) is True


async def test_full_preview_redhat_skips_dnf_module_without_truncating():
    """F7: the assumed empty module table plans packages + service, no module."""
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
    assert host.enabled_modules == {}
    assert host.ran_shells == []
    assert not any(record.truncated for record in report.records)
    assert not any(record.unknown for record in report.records)
    planned_records = [record for record in report.records if record.planned]
    assert [record.planned.request.name for record in planned_records] == [
        "Install postgresql-server and postgresql-contrib",
        "Start and enable postgresql",
    ]
    assert [record.planned.request.func for record in planned_records] == [
        dnf.packages,
        systemd.service,
    ]
    assert [record.estimated for record in planned_records] == [True, True]
    actions = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [
        (record.barrier.name, record.assumed, record.estimated, record.outcome)
        for record in actions
    ] == [
        (
            "List postgresql module streams",
            True,
            False,
            {"exit_status": 0, "stdout": "", "stderr": ""},
        ),
        (
            "Initialize the PostgreSQL cluster",
            True,
            True,
            {"exit_status": 0, "stdout": "", "stderr": ""},
        ),
    ]


@pytest.mark.parametrize("family", ["Archlinux", "Debian"])
def test_family_guard_returns_before_first_yield(family):
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []
