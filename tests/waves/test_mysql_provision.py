# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``mysql.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf, files, mysql, server, systemd
from reemote.provision.mysql import MysqlProvisionVars
from reemote.provision.mysql import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.mysql.provision")

PROVISION_ROLE = "mysql.provision"
UBUNTU_MYSQL_PACKAGES = provision_module.UBUNTU_MYSQL_PACKAGES
REDHAT_MYSQL_PACKAGES = provision_module.REDHAT_MYSQL_PACKAGES
REDHAT_MYSQL_PACKAGES_EL10 = provision_module.REDHAT_MYSQL_PACKAGES_EL10
REDHAT_REMOVED_PACKAGES = provision_module.REDHAT_REMOVED_PACKAGES
MYSQL_CLIENT_PATH = provision_module.MYSQL_CLIENT_PATH
SERVER_PROBE_COMMAND = provision_module.SERVER_PROBE_COMMAND
UBUNTU_MYSQL_SWEEP_COMMAND = provision_module.UBUNTU_MYSQL_SWEEP_COMMAND
MYSQLDATA_CLEANUP_COMMAND = provision_module.MYSQLDATA_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
PROBE_MISS = {"exit_status": 1, "stdout": "", "stderr": ""}
AUTH_SOCKET_ENTRY = {
    "name": "auth_socket",
    "status": "ACTIVE",
    "type": "AUTHENTICATION",
    "library": "auth_socket.so",
    "license": "GPL",
}


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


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
        MysqlProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    major: str | int | None = "9",
    apt_packages: dict | None = None,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
    shell_results: dict | None = None,
    mysql_plugins: list | None = None,
    client_bin: bool = True,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    if client_bin:
        host.existing_files.add(MYSQL_CLIENT_PATH)
    host.linux_distribution = {
        "name": "Ubuntu" if entry["family"] == "Ubuntu" else "AlmaLinux",
        "family": "Debian" if entry["family"] == "Ubuntu" else "RedHat",
        "major": major,
        "minor": "",
        "release_meta": {},
    }
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
    host.shell_results = shell_results or {}
    host.mysql_plugins = mysql_plugins or []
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


async def test_ubuntu_install_installs_packages_starts_unit_and_loads_plugin():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_MYSQL_PACKAGES)
    assert host.services["mysql.service"] == "active"
    assert "mysql.service" in host.enabled_services
    assert any(
        plugin["name"] == "auth_socket" and plugin["library"] == "auth_socket.so"
        for plugin in host.mysql_plugins
    )
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [files.FileExists]
    assert barriers[0].args == (MYSQL_CLIENT_PATH,)
    assert barriers[0].name == "Check whether the mysql client is installed"
    assert request_names(report, "host1") == [
        "Install mysql-server and mysql-client",
        "Ensure mysql running and enabled",
        "Load the auth_socket plugin",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.packages,
        systemd.service,
        mysql.plugin,
    ]
    assert requests[0].kwargs["packages"] == UBUNTU_MYSQL_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "mysql"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    assert requests[2].kwargs["plugin"] == "auth_socket"
    assert requests[2].kwargs["soname"] == "auth_socket.so"
    assert "present" not in requests[2].kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_el9_install_uses_mysql_server_and_loads_plugin():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major="9")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_MYSQL_PACKAGES)
    assert host.services["mysqld.service"] == "active"
    assert "mysqld.service" in host.enabled_services
    assert any(
        plugin["name"] == "auth_socket" and plugin["library"] == "auth_socket.so"
        for plugin in host.mysql_plugins
    )
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [
        server.LinuxDistribution,
        files.FileExists,
    ]
    assert request_names(report, "host1") == [
        "Install mysql-server",
        "Ensure mysqld running and enabled",
        "Load the auth_socket plugin",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        systemd.service,
        mysql.plugin,
    ]
    assert requests[0].kwargs["packages"] == REDHAT_MYSQL_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == "mysqld"
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_el10_install_uses_mysql84_server():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major=10)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_MYSQL_PACKAGES_EL10)
    assert host.services["mysqld.service"] == "active"
    assert request_names(report, "host1") == [
        "Install mysql8.4-server",
        "Ensure mysqld running and enabled",
        "Load the auth_socket plugin",
    ]
    requests = planned_requests(report)
    assert requests[0].kwargs["packages"] == REDHAT_MYSQL_PACKAGES_EL10


@pytest.mark.parametrize("major", ["9", None, "unreadable"])
async def test_redhat_unreadable_major_falls_back_to_mysql_server(major):
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major=major)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(REDHAT_MYSQL_PACKAGES)
    assert request_names(report, "host1")[0] == "Install mysql-server"


async def test_ubuntu_deprovision_probes_stops_purges_and_sweeps():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"mysql-server": [""], "mysql-client": [""]},
        services={"mysql.service": "active"},
        enabled_services={"mysql.service"},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(OK),
            sudo(UBUNTU_MYSQL_SWEEP_COMMAND): dict(OK),
        },
        mysql_plugins=[dict(AUTH_SOCKET_ENTRY)],
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.services["mysql.service"] == "inactive"
    assert "mysql.service" not in host.enabled_services
    # The Ubuntu deb loads auth_socket by default; deprovision leaves it alone.
    assert host.mysql_plugins == [AUTH_SOCKET_ENTRY]
    assert host.ran_shells == [
        sudo(SERVER_PROBE_COMMAND),
        sudo(UBUNTU_MYSQL_SWEEP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable mysql",
        "Remove mysql-server and mysql-client",
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [
        ActionRequest,
        ActionRequest,
    ]
    assert barriers[0].action_cls is Shell
    assert barriers[0].kwargs["command"] == SERVER_PROBE_COMMAND
    assert barriers[1].kwargs["command"] == UBUNTU_MYSQL_SWEEP_COMMAND
    for barrier in barriers:
        assert barrier.kwargs.get("sudo", False) is True
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, apt.packages]
    assert requests[0].kwargs["service"] == "mysql"
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == UBUNTU_MYSQL_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_deprovision_live_host_unloads_plugin_stops_removes_and_cleans_data():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={
            "mysql": [""],
            "mysql-server": [""],
            "mysql8.4-server": [""],
        },
        services={"mysqld.service": "active"},
        enabled_services={"mysqld.service"},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(OK),
            sudo(MYSQLDATA_CLEANUP_COMMAND): dict(OK),
        },
        mysql_plugins=[dict(AUTH_SOCKET_ENTRY)],
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.services["mysqld.service"] == "inactive"
    assert "mysqld.service" not in host.enabled_services
    assert host.mysql_plugins == []
    assert host.ran_shells == [
        sudo(SERVER_PROBE_COMMAND),
        sudo(MYSQLDATA_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Unload the auth_socket plugin",
        "Stop and disable mysqld",
        "Remove mysql, mysql-server and mysql8.4-server",
    ]
    barriers = barriers_of(report)
    assert [type(barrier) for barrier in barriers] == [
        ActionRequest,
        ActionRequest,
    ]
    assert barriers[0].kwargs["command"] == SERVER_PROBE_COMMAND
    assert barriers[1].kwargs["command"] == MYSQLDATA_CLEANUP_COMMAND
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        mysql.plugin,
        systemd.service,
        dnf.packages,
    ]
    assert requests[0].kwargs["plugin"] == "auth_socket"
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["service"] == "mysqld"
    assert requests[1].kwargs["running"] is False
    assert requests[1].kwargs["enabled"] is False
    assert requests[2].kwargs["packages"] == REDHAT_REMOVED_PACKAGES
    assert requests[2].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")


async def test_redhat_deprovision_unresponsive_server_skips_plugin_removal():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={"mysql": [""], "mysql-server": [""]},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(PROBE_MISS),
            sudo(MYSQLDATA_CLEANUP_COMMAND): dict(OK),
        },
        mysql_plugins=[dict(AUTH_SOCKET_ENTRY)],
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    # The probe's non-zero exit is data, not a failure: the unload is skipped
    # and the rest of the teardown still runs.
    assert host.mysql_plugins == [AUTH_SOCKET_ENTRY]
    assert host.packages == {}
    assert host.ran_shells == [
        sudo(SERVER_PROBE_COMMAND),
        sudo(MYSQLDATA_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable mysqld",
        "Remove mysql, mysql-server and mysql8.4-server",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [systemd.service, dnf.packages]


async def test_ubuntu_sweep_failure_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"mysql-server": [""], "mysql-client": [""]},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(OK),
            sudo(UBUNTU_MYSQL_SWEEP_COMMAND): {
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
    assert error.command == UBUNTU_MYSQL_SWEEP_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "purge failed"
    assert host.apt_packages == {}
    assert host.ran_shells == [
        sudo(SERVER_PROBE_COMMAND),
        sudo(UBUNTU_MYSQL_SWEEP_COMMAND),
    ]


async def test_redhat_cleanup_failure_raises_command_error():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major="9",
        packages={"mysql": [""], "mysql-server": [""]},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(PROBE_MISS),
            sudo(MYSQLDATA_CLEANUP_COMMAND): {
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
    assert error.command == MYSQLDATA_CLEANUP_COMMAND
    assert error.exit_status == 2
    assert error.stderr == "cleanup failed"
    assert host.packages == {}
    assert host.ran_shells == [
        sudo(SERVER_PROBE_COMMAND),
        sudo(MYSQLDATA_CLEANUP_COMMAND),
    ]


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(MysqlProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_MYSQL_PACKAGES)


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(MysqlProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={"mysql-server": [""], "mysql-client": [""]},
        shell_results={
            sudo(SERVER_PROBE_COMMAND): dict(PROBE_MISS),
            sudo(UBUNTU_MYSQL_SWEEP_COMMAND): dict(OK),
        },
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
        MysqlProvisionVars,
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

    assert set(host.apt_packages) == set(UBUNTU_MYSQL_PACKAGES)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(MysqlProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_ubuntu_shows_plan_without_applying():
    inventory = make_inventory()
    host = make_host(inventory[0], client_bin=False)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.services == {}
    assert host.mysql_plugins == []
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install mysql-server and mysql-client",
        "Ensure mysql running and enabled",
    ]
    barriers = barriers_of(report)
    assert [barrier.fact_cls for barrier in barriers] == [files.FileExists]
    assert barriers[0].args == (MYSQL_CLIENT_PATH,)
    assert all(record.unknown for record in report.records if record.barrier)


@pytest.mark.parametrize("client_bin", [True, False])
async def test_dry_preview_resolves_client_barrier_before_planning_plugin(client_bin):
    inventory = make_inventory()
    host = make_host(inventory[0], client_bin=client_bin)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert [record.barrier.fact_cls for record in fact_records] == [files.FileExists]
    assert all(record.unknown is False for record in fact_records)
    assert [record.outcome for record in fact_records] == [client_bin]
    planned = [
        record.planned.request.name
        for record in host_records(report)
        if record.planned
    ]
    expected = [
        "Install mysql-server and mysql-client",
        "Ensure mysql running and enabled",
    ]
    if client_bin:
        expected.append("Load the auth_socket plugin")
    assert planned == expected


async def test_dry_preview_stops_at_redhat_fact_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major=10)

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
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_resolves_redhat_fact_and_plans_el10():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0], major=10)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert [record.barrier.fact_cls for record in fact_records] == [
        server.LinuxDistribution,
        files.FileExists,
    ]
    assert all(record.unknown is False for record in fact_records)
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install mysql8.4-server",
        "Ensure mysqld running and enabled",
        "Load the auth_socket plugin",
    ]
    assert planned[0].request.func is dnf.packages
    assert host.packages == {}


@pytest.mark.parametrize("family", ["Alpine", "Archlinux"])
def test_family_guard_returns_before_first_yield(family):
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []
