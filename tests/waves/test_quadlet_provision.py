# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``quadlet.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, dnf, server
from reemote.provision.quadlet import QuadletProvisionVars
from reemote.provision.quadlet import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.quadlet.provision")

PROVISION_ROLE = "quadlet.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
QUADLET_USER = provision_module.QUADLET_USER
QUADLET_SHELL = provision_module.QUADLET_SHELL
LINGER_COMMAND = provision_module.LINGER_COMMAND
LINGER_DISABLE_COMMAND = provision_module.LINGER_DISABLE_COMMAND
PODMAN_PACKAGES = provision_module.PODMAN_PACKAGES
STORAGE_CLEANUP_COMMAND = provision_module.STORAGE_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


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
        QuadletProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def seeded_admin_user() -> dict:
    """An ``os_users`` row simulating a previously provisioned ``admin``."""
    return {
        QUADLET_USER: {
            "home": f"/home/{QUADLET_USER}",
            "shell": QUADLET_SHELL,
            "group": QUADLET_USER,
            "groups": [],
        }
    }


def seeded_admin_home() -> dict:
    """A ``directory_stats`` row simulating the existing ``/home/admin``."""
    return {
        f"/home/{QUADLET_USER}": {
            "mode": 755,
            "user": QUADLET_USER,
            "group": QUADLET_USER,
        }
    }


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    shell_results: dict | None = None,
    os_users: dict | None = None,
    directory_stats: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.shell_results = shell_results or {}
    host.os_users = os_users or {}
    host.directory_stats = directory_stats or {}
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


def assert_shell_barriers(report, expected: list[tuple[str, str]]) -> None:
    """The host parked on exactly these elevated shell actions, in order."""
    records = barrier_records(report)
    assert len(records) == len(expected)
    for record, (name, command) in zip(records, expected):
        barrier = record.barrier
        assert isinstance(barrier, ActionRequest)
        assert barrier.action_cls is Shell
        assert barrier.name == name
        assert barrier.kwargs["command"] == command
        assert barrier.kwargs.get("sudo") is True
        assert barrier.kwargs.get("doas", False) is False
        assert barrier.kwargs.get("su", False) is False


# --- install ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("family", "package_func", "store"),
    [
        ("Ubuntu", apt.packages, "apt_packages"),
        ("RedHat", dnf.packages, "packages"),
    ],
)
async def test_install_packages_creates_admin_user_and_enables_linger(
    family, package_func, store
):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        shell_results={sudo(LINGER_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(getattr(host, store)) == set(PODMAN_PACKAGES)
    assert host.os_users[QUADLET_USER]["shell"] == QUADLET_SHELL
    assert host.os_users[QUADLET_USER]["home"] == f"/home/{QUADLET_USER}"
    assert host.directory_stats[f"/home/{QUADLET_USER}"]["user"] == QUADLET_USER
    assert host.ran_shells == [sudo(LINGER_COMMAND)]
    assert request_names(report, "host1") == [
        "Install podman",
        "Ensure the quadlet admin user",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [package_func, server.user]
    assert requests[0].kwargs["packages"] == PODMAN_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["user"] == QUADLET_USER
    assert requests[1].kwargs["shell"] == QUADLET_SHELL
    assert requests[1].kwargs["create_home"] is True
    assert requests[1].kwargs.get("present", True) is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert_shell_barriers(
        report,
        [("Enable lingering for the quadlet admin user", LINGER_COMMAND)],
    )


# --- deprovision --------------------------------------------------------------


@pytest.mark.parametrize(
    ("family", "package_func", "store", "installed"),
    [
        ("Ubuntu", apt.packages, "apt_packages", {"podman": ["4.9.3"]}),
        ("RedHat", dnf.packages, "packages", {"podman": ["5.0.0-1.el9"]}),
    ],
)
async def test_deprovision_disables_linger_removes_user_package_and_storage(
    family, package_func, store, installed
):
    inventory = make_inventory(family)
    host = make_host(
        inventory[0],
        **{store: dict(installed)},
        shell_results={
            sudo(LINGER_DISABLE_COMMAND): dict(OK),
            sudo(STORAGE_CLEANUP_COMMAND): dict(OK),
        },
        os_users=seeded_admin_user(),
        directory_stats=seeded_admin_home(),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert getattr(host, store) == {}
    assert host.os_users == {}
    assert f"/home/{QUADLET_USER}" not in host.directory_stats
    assert host.ran_shells == [
        sudo(LINGER_DISABLE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Remove the quadlet admin user",
        "Remove podman",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [server.user, package_func]
    assert requests[0].kwargs["user"] == QUADLET_USER
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["remove_home"] is True
    assert "shell" not in requests[0].kwargs
    assert requests[1].kwargs["packages"] == PODMAN_PACKAGES
    assert requests[1].kwargs["present"] is False
    if family == "Ubuntu":
        assert requests[1].kwargs["purge"] is True
    else:
        assert "purge" not in requests[1].kwargs
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert_shell_barriers(
        report,
        [
            ("Disable lingering for the quadlet admin user", LINGER_DISABLE_COMMAND),
            ("Clean up Podman runtime storage", STORAGE_CLEANUP_COMMAND),
        ],
    )


# --- shell failures -----------------------------------------------------------


async def test_failed_linger_enable_shell_raises_command_error():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results={
            sudo(LINGER_COMMAND): {
                "exit_status": 3,
                "stdout": "",
                "stderr": "linger enable failed",
            }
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
    assert error.command == LINGER_COMMAND
    assert error.exit_status == 3
    assert error.stderr == "linger enable failed"
    assert set(host.apt_packages) == set(PODMAN_PACKAGES)
    assert QUADLET_USER in host.os_users
    assert host.ran_shells == [sudo(LINGER_COMMAND)]


async def test_failed_linger_disable_shell_raises_before_user_and_package_removal():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={"podman": ["4.9.3"]},
        shell_results={
            sudo(LINGER_DISABLE_COMMAND): {
                "exit_status": 5,
                "stdout": "",
                "stderr": "linger disable failed",
            }
        },
        os_users=seeded_admin_user(),
        directory_stats=seeded_admin_home(),
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == LINGER_DISABLE_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "linger disable failed"
    assert QUADLET_USER in host.os_users
    assert "podman" in host.apt_packages
    assert host.ran_shells == [sudo(LINGER_DISABLE_COMMAND)]


async def test_failed_storage_cleanup_raises_after_user_and_package_removal():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"podman": ["5.0.0-1.el9"]},
        shell_results={
            sudo(LINGER_DISABLE_COMMAND): dict(OK),
            sudo(STORAGE_CLEANUP_COMMAND): {
                "exit_status": 7,
                "stdout": "",
                "stderr": "cleanup broke",
            },
        },
        os_users=seeded_admin_user(),
        directory_stats=seeded_admin_home(),
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == STORAGE_CLEANUP_COMMAND
    assert error.exit_status == 7
    assert error.stderr == "cleanup broke"
    assert host.packages == {}
    assert host.os_users == {}
    assert host.ran_shells == [
        sudo(LINGER_DISABLE_COMMAND),
        sudo(STORAGE_CLEANUP_COMMAND),
    ]


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(QuadletProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(LINGER_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(PODMAN_PACKAGES)
    assert request_names(report, "host1") == [
        "Install podman",
        "Ensure the quadlet admin user",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(QuadletProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"podman": ["5.0.0-1.el9"]},
        shell_results={
            sudo(LINGER_DISABLE_COMMAND): dict(OK),
            sudo(STORAGE_CLEANUP_COMMAND): dict(OK),
        },
        os_users=seeded_admin_user(),
        directory_stats=seeded_admin_home(),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.os_users == {}
    assert request_names(report, "host1") == [
        "Remove the quadlet admin user",
        "Remove podman",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        QuadletProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results={sudo(LINGER_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(PODMAN_PACKAGES)
    assert request_names(report, "host1") == [
        "Install podman",
        "Ensure the quadlet admin user",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(QuadletProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = QuadletProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        QuadletProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_plans_operations_and_stops_at_linger_barrier():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.os_users == {}
    assert host.ran_shells == []
    assert [request.name for request in planned_requests(report)] == [
        "Install podman",
        "Ensure the quadlet admin user",
    ]
    records = host_records(report)
    last = records[-1]
    assert last.unknown is True
    assert isinstance(last.barrier, ActionRequest)
    assert last.barrier.action_cls is Shell
    assert last.barrier.kwargs["command"] == LINGER_COMMAND
    assert last.barrier.kwargs.get("sudo") is True
    assert "doas" not in last.barrier.kwargs


async def test_dry_preview_deprovision_stops_at_linger_disable_barrier():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"podman": ["4.9.3"]},
        os_users=seeded_admin_user(),
        directory_stats=seeded_admin_home(),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert "podman" in host.apt_packages
    assert QUADLET_USER in host.os_users
    assert host.ran_shells == []
    assert planned_requests(report) == []
    records = host_records(report)
    last = records[-1]
    assert last.unknown is True
    assert isinstance(last.barrier, ActionRequest)
    assert last.barrier.action_cls is Shell
    assert last.barrier.kwargs["command"] == LINGER_DISABLE_COMMAND
    assert last.barrier.kwargs.get("sudo") is True


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("family", ["Alpine", "Archlinux", "Debian"])
def test_family_guard_returns_before_first_yield(family, present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []


async def test_alpine_inventory_entry_is_left_alone():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.os_users == {}
    assert host.ran_shells == []
    assert report.records == []


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert QUADLET_USER == "admin"
    assert QUADLET_SHELL == "/bin/bash"
    assert PODMAN_PACKAGES == ("podman",)
    assert LINGER_COMMAND == "sh -c 'loginctl enable-linger admin'"
    assert LINGER_DISABLE_COMMAND == (
        "sh -c 'if id admin >/dev/null 2>&1; then loginctl disable-linger admin; fi'"
    )
    assert STORAGE_CLEANUP_COMMAND == (
        "sh -c 'if [ -d /var/lib/containers ]; then"
        " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
        " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
        " rm -rf /var/lib/containers; fi'"
    )
