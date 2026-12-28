# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``step_ca.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, step_ca
from reemote.provision.step_ca import StepCaProvisionVars
from reemote.provision.step_ca import provision as provision_wave
from reemote.stages import ActionRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.step_ca.provision")

PROVISION_ROLE = "step_ca.provision"
VERSION = provision_module.VERSION
CLI_URL = provision_module.CLI_URL
CA_URL = provision_module.CA_URL
CLI_SHA256 = provision_module.CLI_SHA256
CA_SHA256 = provision_module.CA_SHA256
BIN_DIR = provision_module.BIN_DIR
CURL_PACKAGES = provision_module.CURL_PACKAGES
BINARIES_CLEANUP_COMMAND = provision_module.BINARIES_CLEANUP_COMMAND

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
        StepCaProvisionVars,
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
    shell_results: dict | None = None,
    step_versions: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.apk_packages = apk_packages or {}
    host.shell_results = shell_results or {}
    host.step_versions = step_versions or {}
    return host


def request_names(report, hostname: str = "host1") -> list[str]:
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == hostname
    ]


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
    assert provision_module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert CURL_PACKAGES == ("curl",)
    assert BIN_DIR == "/usr/local/bin"
    assert "unlink /usr/local/bin/step " in BINARIES_CLEANUP_COMMAND
    assert "unlink /usr/local/bin/step-ca " in BINARIES_CLEANUP_COMMAND


# --- install ------------------------------------------------------------------


async def test_ubuntu_install_installs_curl_then_the_pinned_binaries():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"curl"}
    assert host.step_versions == {"step": VERSION, "step-ca": VERSION}
    assert host.ran_shells == []
    assert request_names(report) == ["Install curl", "Install Smallstep binaries"]
    assert shell_barriers(report) == []

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.packages,
        step_ca.install_binaries,
    ]
    for request in requests:
        assert "present" not in request.kwargs
        assert_elevated_by(request, "sudo")

    assert requests[0].kwargs["packages"] == CURL_PACKAGES
    assert requests[1].kwargs["version"] == VERSION
    assert requests[1].kwargs["cli_source_url"] == CLI_URL
    assert requests[1].kwargs["cli_sha256"] == CLI_SHA256
    assert requests[1].kwargs["ca_source_url"] == CA_URL
    assert requests[1].kwargs["ca_sha256"] == CA_SHA256
    assert requests[1].kwargs["bin_dir"] == BIN_DIR


async def test_alpine_install_installs_curl_with_doas_then_the_binaries():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == {"curl"}
    assert host.step_versions == {"step": VERSION, "step-ca": VERSION}
    assert host.ran_shells == []
    assert request_names(report) == ["Install curl", "Install Smallstep binaries"]

    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apk.packages,
        step_ca.install_binaries,
    ]
    assert requests[0].kwargs["packages"] == CURL_PACKAGES
    assert requests[1].kwargs["version"] == VERSION
    for request in requests:
        assert "present" not in request.kwargs
        assert_elevated_by(request, "doas")


async def test_redhat_install_skips_curl_and_installs_the_binaries():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert host.step_versions == {"step": VERSION, "step-ca": VERSION}
    assert host.ran_shells == []
    assert request_names(report) == ["Install Smallstep binaries"]

    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is step_ca.install_binaries
    assert request.kwargs["version"] == VERSION
    assert "present" not in request.kwargs
    assert_elevated_by(request, "sudo")


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_deprovision_unlinks_binaries_then_purges_curl():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"curl": [""]},
        step_versions={"step": VERSION, "step-ca": VERSION},
        shell_results={elevated_command("Ubuntu", BINARIES_CLEANUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.ran_shells == [
        elevated_command("Ubuntu", BINARIES_CLEANUP_COMMAND)
    ]
    assert request_names(report) == ["Remove curl"]

    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == CURL_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert_elevated_by(request, "sudo")

    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Smallstep binaries"
    assert_shell_request(barriers[0], BINARIES_CLEANUP_COMMAND, "sudo")


async def test_alpine_deprovision_unlinks_binaries_then_removes_curl():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        apk_packages={"curl": [""]},
        step_versions={"step": VERSION, "step-ca": VERSION},
        shell_results={elevated_command("Alpine", BINARIES_CLEANUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert host.ran_shells == [
        elevated_command("Alpine", BINARIES_CLEANUP_COMMAND)
    ]
    assert request_names(report) == ["Remove curl"]

    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apk.packages
    assert request.kwargs["packages"] == CURL_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs.get("purge", False) is False
    assert_elevated_by(request, "doas")

    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Smallstep binaries"
    assert_shell_request(barriers[0], BINARIES_CLEANUP_COMMAND, "doas")


async def test_redhat_deprovision_only_unlinks_binaries_and_keeps_curl():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"curl": ["8.0"]},
        step_versions={"step": VERSION, "step-ca": VERSION},
        shell_results={elevated_command("RedHat", BINARIES_CLEANUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"curl": ["8.0"]}
    assert host.ran_shells == [
        elevated_command("RedHat", BINARIES_CLEANUP_COMMAND)
    ]
    assert request_names(report) == []
    assert planned_requests(report) == []

    barriers = shell_barriers(report)
    assert len(barriers) == 1
    assert barriers[0].name == "Remove Smallstep binaries"
    assert_shell_request(barriers[0], BINARIES_CLEANUP_COMMAND, "sudo")


# --- shell failures -----------------------------------------------------------


@pytest.mark.parametrize(
    ("family", "tool", "package_state"),
    [
        ("Ubuntu", "sudo", "apt_packages"),
        ("RedHat", "sudo", "packages"),
        ("Alpine", "doas", "apk_packages"),
    ],
)
async def test_binaries_cleanup_failure_raises_command_error(
    family, tool, package_state
):
    inventory = make_inventory(family)
    seeded = {"curl": [""]} if family != "RedHat" else {"curl": ["8.0"]}
    host = make_host(
        inventory[0],
        step_versions={"step": VERSION, "step-ca": VERSION},
        shell_results={
            elevated_command(family, BINARIES_CLEANUP_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "unlink failed",
            },
        },
        **{package_state: seeded},
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == BINARIES_CLEANUP_COMMAND
    assert error.exit_status == 1
    assert error.stderr == "unlink failed"
    assert getattr(host, package_state) == seeded
    assert host.ran_shells == [
        elevated_command(family, BINARIES_CLEANUP_COMMAND)
    ]


# --- variables ----------------------------------------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(StepCaProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.step_versions == {"step": VERSION, "step-ca": VERSION}
    assert request_names(report) == ["Install Smallstep binaries"]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(StepCaProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apk_packages={"curl": [""]},
        shell_results={elevated_command("Alpine", BINARIES_CLEANUP_COMMAND): dict(OK)},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert request_names(report) == ["Remove curl"]
    assert len(shell_barriers(report)) == 1


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        StepCaProvisionVars,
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

    assert set(host.apk_packages) == {"curl"}
    assert request_names(report) == ["Install curl", "Install Smallstep binaries"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(StepCaProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = StepCaProvisionVars()
    assert variables.present is True
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        StepCaProvisionVars(extra_field=True)  # type: ignore[call-arg]


# --- dry preview and family guard --------------------------------------------


async def test_dry_preview_shows_install_plans_without_applying():
    inventory = make_inventory("Ubuntu")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.step_versions == {}
    assert host.ran_shells == []
    assert report.merged().log == []
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install curl",
        "Install Smallstep binaries",
    ]


async def test_dry_preview_stops_at_deprovision_action_barrier():
    inventory = make_inventory("Ubuntu")
    host = make_host(
        inventory[0],
        apt_packages={"curl": [""]},
        step_versions={"step": VERSION, "step-ca": VERSION},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {"curl": [""]}
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    barrier = report.records[0].barrier
    assert isinstance(barrier, ActionRequest)
    assert_shell_request(barrier, BINARIES_CLEANUP_COMMAND, "sudo")


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
