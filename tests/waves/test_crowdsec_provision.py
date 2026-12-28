# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``crowdsec.provision`` wave."""

import importlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import apt, dnf, files, systemd
from reemote.provision.crowdsec import CrowdSecProvisionVars
from reemote.provision.crowdsec import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.crowdsec.provision")
apt_module = importlib.import_module("reemote.modules.apt.apt")

PROVISION_ROLE = "crowdsec.provision"
CROWDSEC_PACKAGES = provision_module.CROWDSEC_PACKAGES
REPO_KEY_URL = provision_module.REPO_KEY_URL
PACKAGE_KEY_URLS = provision_module.PACKAGE_KEY_URLS
APT_REPO_FILENAME = provision_module.APT_REPO_FILENAME
APT_REPO_URI = provision_module.APT_REPO_URI
APT_REPO_SUITE = provision_module.APT_REPO_SUITE
APT_REPO_COMPONENTS = provision_module.APT_REPO_COMPONENTS
APT_KEYRING_PATH = provision_module.APT_KEYRING_PATH
DNF_REPO_ID = provision_module.DNF_REPO_ID
DNF_REPO_BASEURL = provision_module.DNF_REPO_BASEURL
DNF_REPO_GPGKEY = provision_module.DNF_REPO_GPGKEY
DNF_REPO_PATH = f"/etc/yum.repos.d/{DNF_REPO_ID}.repo"
SERVICE_NAME = provision_module.SERVICE_NAME

KEY_TEXT = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    "\n"
    "mQINBFakeCannedArmoredKeyBodyForOfflineTests0000000000000000000\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)
KEY_BYTES = KEY_TEXT.encode()


@pytest.fixture
def canned_key_fetch(monkeypatch):
    """Replace apt's control-side key fetch with a canned armored-key stub."""
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return KEY_BYTES

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_fetch)
    return fetched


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
        CrowdSecProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present},
    )


def make_host(
    entry: dict,
    *,
    apt_packages: dict | None = None,
    packages: dict | None = None,
    services: dict | None = None,
    enabled_services: set | None = None,
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable"}
    host.apt_packages = apt_packages or {}
    host.packages = packages or {}
    host.services = services or {}
    host.enabled_services = set(enabled_services or ())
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


def assert_sudo_only(request) -> None:
    assert request.sudo.elevates() is True
    assert request.su.elevates() is False
    assert request.doas.elevates() is False


async def test_ubuntu_install_adds_repo_installs_and_starts(
    canned_key_fetch,
):
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"crowdsec"}
    assert APT_KEYRING_PATH in host.existing_files
    assert host.remote_files[APT_KEYRING_PATH] == KEY_BYTES
    assert any(source["url"] == APT_REPO_URI for source in host.apt_sources)
    assert host.services[f"{SERVICE_NAME}.service"] == "active"
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert canned_key_fetch == [REPO_KEY_URL]
    assert request_names(report, "host1") == [
        "Add the CrowdSec repository",
        "Install crowdsec",
        "Start the CrowdSec service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.sources_file,
        apt.packages,
        systemd.service,
    ]
    repo_request, install_request, start_request = requests
    assert repo_request.kwargs["filename"] == APT_REPO_FILENAME
    assert repo_request.kwargs["types"] == "deb"
    assert repo_request.kwargs["uris"] == APT_REPO_URI
    assert repo_request.kwargs["suites"] == APT_REPO_SUITE
    assert repo_request.kwargs["components"] == APT_REPO_COMPONENTS
    assert repo_request.kwargs["signed_by"] == REPO_KEY_URL
    assert repo_request.kwargs["update_cache"] is True
    assert install_request.kwargs["packages"] == CROWDSEC_PACKAGES
    assert "present" not in install_request.kwargs
    assert start_request.kwargs["service"] == SERVICE_NAME
    assert start_request.kwargs["running"] is True
    assert start_request.kwargs["enabled"] is True
    for request in requests:
        assert_sudo_only(request)


async def test_ubuntu_install_is_idempotent(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(inventory[0])

    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    second_report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == {"crowdsec"}
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert len(canned_key_fetch) == 2
    assert all(record.unknown is False for record in host_records(second_report))


async def test_ubuntu_provision_then_deprovision_reverses_state(canned_key_fetch):
    inventory = make_inventory()
    host = make_host(inventory[0])
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert f"{SERVICE_NAME}.service" in host.enabled_services

    remove_inventory = make_inventory()
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert host.apt_sources == []
    assert APT_KEYRING_PATH not in host.existing_files
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    names = request_names(report, "host1")
    assert names[:3] == [
        "Stop and disable CrowdSec",
        "Remove crowdsec",
        "Remove the CrowdSec repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests[:3]] == [
        systemd.service,
        apt.packages,
        apt.sources_file,
    ]
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    assert requests[2].kwargs["present"] is False
    assert requests[2].kwargs["filename"] == APT_REPO_FILENAME
    for request in requests:
        assert_sudo_only(request)


def test_ubuntu_deprovision_wave_mirrors_every_request():
    inventory = make_inventory()
    host = make_host(inventory[0])
    deploy = provision_wave(provision_vars(inventory, False))

    items = list(deploy(host))

    assert [item.func for item in items] == [
        systemd.service,
        apt.packages,
        apt.sources_file,
        files.file,
    ]
    assert [item.name for item in items] == [
        "Stop and disable CrowdSec",
        "Remove crowdsec",
        "Remove the CrowdSec repository",
        "Remove the CrowdSec keyring",
    ]
    stop, purge, sources, keyring = items
    assert stop.kwargs["service"] == SERVICE_NAME
    assert stop.kwargs["running"] is False
    assert stop.kwargs["enabled"] is False
    assert purge.kwargs["packages"] == CROWDSEC_PACKAGES
    assert purge.kwargs["present"] is False
    assert purge.kwargs["purge"] is True
    assert sources.kwargs["filename"] == APT_REPO_FILENAME
    assert sources.kwargs["present"] is False
    assert keyring.kwargs["path"] == APT_KEYRING_PATH
    assert keyring.kwargs["present"] is False
    for item in items:
        assert_sudo_only(item)


async def test_redhat_install_adds_repo_installs_and_starts():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"crowdsec"}
    assert DNF_REPO_PATH in host.existing_files
    repo_text = host.remote_files[DNF_REPO_PATH].decode()
    assert f"[{DNF_REPO_ID}]" in repo_text
    assert f"baseurl={DNF_REPO_BASEURL}" in repo_text
    assert f"gpgkey={DNF_REPO_GPGKEY}" in repo_text
    assert "repo_gpgcheck=1" in repo_text
    for key_url in (REPO_KEY_URL, *PACKAGE_KEY_URLS):
        assert key_url in repo_text
    assert host.services[f"{SERVICE_NAME}.service"] == "active"
    assert f"{SERVICE_NAME}.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Add the CrowdSec repository",
        "Install crowdsec",
        "Start the CrowdSec service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.repo,
        dnf.packages,
        systemd.service,
    ]
    repo_request, install_request, start_request = requests
    assert repo_request.kwargs["src"] == DNF_REPO_ID
    assert repo_request.kwargs["baseurl"] == DNF_REPO_BASEURL
    assert repo_request.kwargs["description"] == "CrowdSec repository"
    assert repo_request.kwargs["gpgkey"] == DNF_REPO_GPGKEY
    assert repo_request.kwargs["repo_gpgcheck"] is True
    assert install_request.kwargs["packages"] == CROWDSEC_PACKAGES
    assert "present" not in install_request.kwargs
    assert start_request.kwargs["service"] == SERVICE_NAME
    assert start_request.kwargs["running"] is True
    assert start_request.kwargs["enabled"] is True
    for request in requests:
        assert_sudo_only(request)


async def test_redhat_provision_then_deprovision_reverses_state():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])
    await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )
    assert f"{SERVICE_NAME}.service" in host.enabled_services

    remove_inventory = make_inventory("RedHat")
    report, _hosts = await run_waves(
        remove_inventory,
        provision_wave(provision_vars(remove_inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert DNF_REPO_PATH not in host.existing_files
    assert DNF_REPO_PATH not in host.remote_files
    assert host.services[f"{SERVICE_NAME}.service"] == "inactive"
    assert f"{SERVICE_NAME}.service" not in host.enabled_services
    assert request_names(report, "host1") == [
        "Stop and disable CrowdSec",
        "Remove crowdsec",
        "Remove the CrowdSec repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
        dnf.repo,
    ]
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["packages"] == CROWDSEC_PACKAGES
    assert requests[2].kwargs["present"] is False
    assert requests[2].kwargs["src"] == DNF_REPO_ID
    for request in requests:
        assert_sudo_only(request)


def test_redhat_deprovision_wave_mirrors_every_request():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])
    deploy = provision_wave(provision_vars(inventory, False))

    items = list(deploy(host))

    assert [item.func for item in items] == [
        systemd.service,
        dnf.packages,
        dnf.repo,
    ]
    assert [item.name for item in items] == [
        "Stop and disable CrowdSec",
        "Remove crowdsec",
        "Remove the CrowdSec repository",
    ]
    stop, remove, repo = items
    assert stop.kwargs["service"] == SERVICE_NAME
    assert stop.kwargs["running"] is False
    assert stop.kwargs["enabled"] is False
    assert remove.kwargs["packages"] == CROWDSEC_PACKAGES
    assert remove.kwargs["present"] is False
    assert repo.kwargs["src"] == DNF_REPO_ID
    assert repo.kwargs["present"] is False
    for item in items:
        assert_sudo_only(item)


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(CrowdSecProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True

    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {"crowdsec"}
    assert request_names(report, "host1") == [
        "Add the CrowdSec repository",
        "Install crowdsec",
        "Start the CrowdSec service",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(CrowdSecProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={"crowdsec": [""]},
        services={f"{SERVICE_NAME}.service": "active"},
        enabled_services={f"{SERVICE_NAME}.service"},
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == [
        "Stop and disable CrowdSec",
        "Remove crowdsec",
        "Remove the CrowdSec repository",
    ]


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        CrowdSecProvisionVars,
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

    assert set(host.packages) == {"crowdsec"}
    assert request_names(report, "host1") == [
        "Add the CrowdSec repository",
        "Install crowdsec",
        "Start the CrowdSec service",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(CrowdSecProvisionVars, PROVISION_ROLE, inventory)


async def test_dry_preview_shows_plan_without_applying():
    inventory = make_inventory("RedHat")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.packages == {}
    assert host.services == {}
    assert host.enabled_services == set()
    assert DNF_REPO_PATH not in host.existing_files
    planned = [record.planned for record in report.records if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Add the CrowdSec repository",
        "Install crowdsec",
        "Start the CrowdSec service",
    ]


@pytest.mark.parametrize("family", ["Alpine", "Archlinux"])
def test_unsupported_family_guard_returns_before_first_yield(family):
    deploy = provision_wave(provision_vars(make_inventory(), True))
    host = Host(name="other", family=family)
    assert list(deploy(host)) == []

