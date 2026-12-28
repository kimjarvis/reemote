# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``pam_u2f.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apt, dnf, files
from reemote.provision.pam_u2f import PamU2fProvisionVars
from reemote.provision.pam_u2f import provision as provision_wave
from reemote.stages import FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.pam_u2f.provision")

PROVISION_ROLE = "pam_u2f.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
UBUNTU_PACKAGES = provision_module.UBUNTU_PACKAGES
REDHAT_PACKAGES = provision_module.REDHAT_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
EPEL_STATE_PATH = provision_module.EPEL_STATE_PATH
EPEL_STATE_CONTENT = provision_module.EPEL_STATE_CONTENT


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
        PamU2fProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    return host


def seed_marker(host: SimulatedHost) -> None:
    """Seed the EPEL provisioning marker as a regular file on the host."""
    host.remote_files[EPEL_STATE_PATH] = EPEL_STATE_CONTENT.encode()
    host.existing_files.add(EPEL_STATE_PATH)
    host.file_stats[EPEL_STATE_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(EPEL_STATE_CONTENT),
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
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert UBUNTU_PACKAGES == ("libpam-u2f", "pamu2fcfg")
    assert REDHAT_PACKAGES == ("pam-u2f", "pamu2fcfg")
    assert EPEL_PACKAGES == ("epel-release",)
    assert EPEL_STATE_PATH == "/var/lib/reemote-pam-u2f-epel"
    assert EPEL_STATE_CONTENT == (
        "epel-release was installed by provision_pam_u2f\n"
    )


def test_model_defaults_to_present_and_is_frozen_with_no_extra_keys():
    model = PamU2fProvisionVars()
    assert model.present is True
    assert hash(model) == hash(PamU2fProvisionVars(present=True))
    with pytest.raises(ValidationError):
        PamU2fProvisionVars(unknown=True)
    with pytest.raises(ValidationError):
        model.present = False


def test_epel_release_detection_recognizes_almalinux_altarch():
    assert provision_module._epel_release_installed({"epel-release"})
    assert provision_module._epel_release_installed(
        {"epel-release-almalinux-altarch"}
    )
    assert not provision_module._epel_release_installed(
        {"pam-u2f", "pamu2fcfg"}
    )


async def test_ubuntu_install_missing_packages_refreshes_index():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert request_names(report, "host1") == ["Install pam-u2f packages"]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is apt.AptPackages
    assert barriers[0].barrier.name == "Read installed APT packages"
    requests = planned_requests(report)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_PACKAGES
    assert request.kwargs["update"] is True
    assert "present" not in request.kwargs
    assert_elevated_by_sudo(request)


async def test_ubuntu_install_converged_skips_index_refresh():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: ["1.3.0"] for name in UBUNTU_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    request = planned_requests(report)[0]
    assert request.func is apt.packages
    assert request.kwargs["update"] is False
    assert host.apt_packages == {name: ["1.3.0"] for name in UBUNTU_PACKAGES}


async def test_ubuntu_partial_install_refreshes_index():
    inventory = make_inventory()
    host = make_host(inventory[0], apt_packages={"libpam-u2f": ["1.3.0"]})

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert request_names(report, "host1") == ["Install pam-u2f packages"]
    assert planned_requests(report)[0].kwargs["update"] is True
    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)


async def test_ubuntu_removal_purges_packages_without_a_fact_barrier():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove pam-u2f packages"]
    assert barrier_records(report) == []
    record = next(record for record in host_records(report) if record.planned)
    request = record.planned.request
    assert request.func is apt.packages
    assert request.kwargs["packages"] == UBUNTU_PACKAGES
    assert request.kwargs["present"] is False
    assert request.kwargs["purge"] is True
    assert_elevated_by_sudo(request)


async def test_redhat_install_adds_epel_and_records_marker():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", *REDHAT_PACKAGES}
    assert host.remote_files[EPEL_STATE_PATH] == EPEL_STATE_CONTENT.encode()
    assert EPEL_STATE_PATH in host.existing_files
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Record the provisioning-installed EPEL repository",
        "Install pam-u2f packages",
    ]
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is dnf.DnfRepositories
    assert barriers[0].barrier.name == "Read configured DNF repositories"
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        files.install,
        dnf.packages,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["dest"] == EPEL_STATE_PATH
    assert requests[1].kwargs["content"] == EPEL_STATE_CONTENT
    assert requests[1].kwargs["mode"] == "0644"
    assert requests[2].kwargs["packages"] == REDHAT_PACKAGES
    for request in requests:
        assert "present" not in request.kwargs
        assert_elevated_by_sudo(request)


async def test_redhat_install_preserves_preexisting_epel():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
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

    assert set(host.packages) == {"epel-release", *REDHAT_PACKAGES}
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Install pam-u2f packages",
    ]


async def test_redhat_install_recognizes_distro_shipped_epel_repo():
    # AlmaLinux 10 configures [epel] in /etc/yum.repos.d/epel.repo without the
    # bare epel-release RPM (it carries epel-release-almalinux-altarch instead).
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release-almalinux-altarch": ["10-9.el10"]},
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

    assert "epel-release" not in host.packages
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == [
        "Install pam-u2f packages",
    ]


async def test_redhat_install_then_deprovision_removes_added_epel_and_marker():
    install_inventory = make_inventory("RedHat")
    host = make_host(install_inventory[0])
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
    barriers = barrier_records(report)
    assert len(barriers) == 1
    assert isinstance(barriers[0].barrier, FactRequest)
    assert barriers[0].barrier.fact_cls is files.File
    assert barriers[0].barrier.args == (EPEL_STATE_PATH,)
    assert barriers[0].barrier.name == "Read the EPEL provisioning marker"
    assert request_names(report, "host1") == [
        "Remove pam-u2f packages",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.packages,
        files.file,
    ]
    assert requests[0].kwargs["packages"] == REDHAT_PACKAGES
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["path"] == EPEL_STATE_PATH
    assert requests[2].kwargs["present"] is False
    for request in requests:
        assert_elevated_by_sudo(request)


async def test_redhat_deprovision_preserves_preexisting_epel_when_no_marker():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={"epel-release": ["9.0"], **{name: [""] for name in REDHAT_PACKAGES}},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {"epel-release": ["9.0"]}
    assert EPEL_STATE_PATH not in host.existing_files
    assert request_names(report, "host1") == ["Remove pam-u2f packages"]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [dnf.packages]
    assert requests[0].kwargs["packages"] == REDHAT_PACKAGES
    assert requests[0].kwargs["present"] is False


@pytest.mark.parametrize("present", [True, False])
async def test_alpine_is_left_alone(present):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, present)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.packages == {}
    assert report.records == []
    assert request_names(report, "host1") == []


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(PamU2fProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"epel-release", *REDHAT_PACKAGES}
    assert "Install pam-u2f packages" in request_names(report, "host1")


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(PamU2fProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in UBUNTU_PACKAGES},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert request_names(report, "host1") == ["Remove pam-u2f packages"]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("Ubuntu")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        PamU2fProvisionVars,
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

    assert set(host.apt_packages) == set(UBUNTU_PACKAGES)
    assert request_names(report, "host1") == ["Install pam-u2f packages"]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(PamU2fProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize(
    ("family", "fact_cls"),
    [
        ("Ubuntu", apt.AptPackages),
        ("RedHat", dnf.DnfRepositories),
    ],
)
async def test_dry_preview_stops_at_install_fact_barrier(family, fact_cls):
    inventory = make_inventory(family)
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apt_packages == {}
    assert host.packages == {}
    assert report.records
    assert all(record.planned is None for record in report.records)
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is fact_cls


async def test_dry_preview_resolves_fact_and_plans_install_without_applying():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.apt_packages == {}
    assert report.merged().log == []
    fact_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, FactRequest)
    ]
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == ["Install pam-u2f packages"]
    assert planned[0].request.func is apt.packages
    assert planned[0].request.kwargs["update"] is True


async def test_dry_preview_deprovision_stops_at_marker_fact_barrier():
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        packages={name: [""] for name in REDHAT_PACKAGES},
    )
    seed_marker(host)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert set(host.packages) == set(REDHAT_PACKAGES)
    records = host_records(report)
    assert records
    assert all(record.planned is None for record in records)
    assert all(record.unknown for record in records)
    assert records[0].barrier.fact_cls is files.File
    assert records[0].barrier.args == (EPEL_STATE_PATH,)
    assert planned_requests(report) == []


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []
