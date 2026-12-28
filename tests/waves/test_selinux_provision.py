# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``selinux.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import dnf, files
from reemote.provision.selinux import SelinuxProvisionVars
from reemote.provision.selinux import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.selinux.provision")

PROVISION_ROLE = "selinux.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
SELINUX_PACKAGES = provision_module.SELINUX_PACKAGES
MARKER_PATH = provision_module.MARKER_PATH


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
        SelinuxProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.packages = packages or {}
    return host


def seed_marker(host: SimulatedHost, packages: tuple[str, ...] | None = None) -> None:
    """Seed the provisioning marker file with a package list on the host."""
    recorded = SELINUX_PACKAGES if packages is None else packages
    seed_marker_text(host, provision_module._marker_content(recorded))


def seed_marker_text(host: SimulatedHost, content: str) -> None:
    """Seed the provisioning marker file with raw text on the host."""
    host.remote_files[MARKER_PATH] = content.encode()
    host.existing_files.add(MARKER_PATH)
    host.file_stats[MARKER_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(content),
    }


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


def assert_elevated_by_sudo(request) -> None:
    assert request.sudo.elevates() is True
    assert request.doas.elevates() is False
    assert request.su.elevates() is False


def test_constants_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("RedHat",)
    assert SELINUX_PACKAGES == (
        "checkpolicy",
        "grub2-tools",
        "libselinux-utils",
        "policycoreutils",
        "policycoreutils-devel",
        "policycoreutils-python-utils",
    )
    assert MARKER_PATH == "/var/lib/reemote-selinux-installed"


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = SelinuxProvisionVars()
    assert model.present is True
    assert hash(model) == hash(SelinuxProvisionVars(present=True))
    with pytest.raises(ValidationError):
        SelinuxProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


def test_marker_helpers_round_trip_and_ignore_blank_lines():
    content = provision_module._marker_content(("checkpolicy", "grub2-tools"))
    assert content == "checkpolicy\ngrub2-tools\n"
    assert provision_module._parse_marker(content) == ("checkpolicy", "grub2-tools")
    assert provision_module._parse_marker("checkpolicy\n\n grub2-tools \n") == (
        "checkpolicy",
        "grub2-tools",
    )
    assert provision_module._parse_marker(None) == ()
    assert provision_module._parse_marker("") == ()


async def test_install_missing_packages_installs_and_records_missing_delta():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    expected_marker = provision_module._marker_content(SELINUX_PACKAGES)
    assert host.remote_files[MARKER_PATH] == expected_marker.encode()
    assert MARKER_PATH in host.existing_files
    assert MARKER_PATH in host.file_stats
    assert request_names(report, "host1") == [
        "Install SELinux tooling",
        "Record provisioning-installed SELinux tooling",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages
    assert barriers[0].barrier.name == "Read installed DNF packages"
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, files.install]
    install_request, marker_request = requests
    assert install_request.kwargs["packages"] == SELINUX_PACKAGES
    assert "present" not in install_request.kwargs
    assert marker_request.kwargs["dest"] == MARKER_PATH
    assert marker_request.kwargs["content"] == expected_marker
    assert marker_request.kwargs["mode"] == "0644"
    for request in requests:
        assert_elevated_by_sudo(request)


async def test_install_preexisting_packages_does_not_write_marker():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert MARKER_PATH not in host.file_stats
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert [request.name for request in requests] == ["Install SELinux tooling"]
    assert_elevated_by_sudo(requests[0])
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert barriers[0].barrier.fact_cls is dnf.DnfPackages


async def test_install_partial_packages_records_only_missing_delta():
    inventory = make_inventory()
    host = make_host(inventory[0], packages={"policycoreutils": ["3.6"]})
    missing = tuple(name for name in SELINUX_PACKAGES if name != "policycoreutils")

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert host.remote_files[MARKER_PATH] == (
        provision_module._marker_content(missing).encode()
    )
    assert request_names(report, "host1") == [
        "Install SELinux tooling",
        "Record provisioning-installed SELinux tooling",
    ]


async def test_deprovision_removes_recorded_packages_and_marker():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert MARKER_PATH not in host.file_stats
    assert request_names(report, "host1") == [
        "Remove provisioning-installed SELinux tooling",
        "Remove the SELinux tooling provisioning marker",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.FileContents
    assert barriers[0].barrier.args == (MARKER_PATH,)
    assert barriers[0].barrier.name == (
        "Read the SELinux tooling provisioning marker"
    )
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages, files.file]
    remove_request, marker_request = requests
    assert remove_request.kwargs["packages"] == SELINUX_PACKAGES
    assert remove_request.kwargs["present"] is False
    assert marker_request.kwargs["path"] == MARKER_PATH
    assert marker_request.kwargs["present"] is False
    for request in requests:
        assert_elevated_by_sudo(request)


async def test_deprovision_only_removes_marker_recorded_delta():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )
    recorded = ("checkpolicy", "grub2-tools")
    seed_marker(host, recorded)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES) - set(recorded)
    assert MARKER_PATH not in host.remote_files
    remove_request = planned_requests(report)[0]
    assert remove_request.kwargs["packages"] == recorded
    assert remove_request.kwargs["present"] is False


async def test_deprovision_without_marker_preserves_packages():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.FileContents
    assert barriers[0].barrier.args == (MARKER_PATH,)


@pytest.mark.parametrize("content", ["", "\n  \n"])
async def test_deprovision_blank_marker_preserves_packages(content):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )
    seed_marker_text(host, content)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert request_names(report, "host1") == []
    assert planned_requests(report) == []


async def test_install_then_deprovision_round_trip():
    inventory = make_inventory()
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert MARKER_PATH in host.remote_files

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Remove provisioning-installed SELinux tooling",
        "Remove the SELinux tooling provisioning marker",
    ]


async def test_present_defaults_to_true():
    inventory = make_inventory()
    vars_set = resolve_vars(SelinuxProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert [request.name for request in planned_requests(report)] == [
        "Install SELinux tooling",
        "Record provisioning-installed SELinux tooling",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(SelinuxProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert MARKER_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Remove provisioning-installed SELinux tooling",
        "Remove the SELinux tooling provisioning marker",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        SelinuxProvisionVars,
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

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert [request.name for request in planned_requests(report)] == [
        "Install SELinux tooling",
        "Record provisioning-installed SELinux tooling",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(SelinuxProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_stops_at_install_fact_barrier():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert MARKER_PATH not in host.existing_files
    assert report.records
    assert all(record.planned is None for record in report.records)
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is dnf.DnfPackages


async def test_dry_preview_resolves_fact_and_plans_install_and_marker():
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
    assert MARKER_PATH not in host.remote_files
    assert MARKER_PATH not in host.existing_files
    assert report.merged().log == []
    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome == []
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install SELinux tooling",
        "Record provisioning-installed SELinux tooling",
    ]
    assert [plan.request.func for plan in planned] == [dnf.packages, files.install]


async def test_dry_preview_deprovision_stops_at_marker_fact_barrier():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        packages={name: ["1.0"] for name in SELINUX_PACKAGES},
    )
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.packages) == set(SELINUX_PACKAGES)
    assert MARKER_PATH in host.file_stats
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert records[0].barrier.fact_cls is files.FileContents
    assert records[0].barrier.args == (MARKER_PATH,)
    assert planned_requests(report) == []


@pytest.mark.parametrize("present", [True, False])
@pytest.mark.parametrize("family", ["Ubuntu", "Alpine", "Archlinux"])
def test_family_guard_returns_before_first_yield(present, family):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []
