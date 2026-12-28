# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``incus.provision`` wave."""

import importlib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.actions import WaitForConnection
from reemote.hosts import Host, HostConnectionError
from reemote.modules import apk, apt, dnf, openrc, server, systemd
from reemote.provision.incus import IncusProvisionVars
from reemote.provision.incus import provision as provision_wave
from reemote.stages import ActionRequest, FactRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.incus.provision")

PROVISION_ROLE = "incus.provision"
SUPPORTED_FAMILIES = provision_module.SUPPORTED_FAMILIES
INCUS_PACKAGES = provision_module.INCUS_PACKAGES
ALPINE_PACKAGES = provision_module.ALPINE_PACKAGES
EPEL_PACKAGES = provision_module.EPEL_PACKAGES
ZABBLY_FILENAME = provision_module.ZABBLY_FILENAME
ZABBLY_URI = provision_module.ZABBLY_URI
ZABBLY_COMPONENTS = provision_module.ZABBLY_COMPONENTS
ZABBLY_KEY_URL = provision_module.ZABBLY_KEY_URL
ZABBLY_SOURCES_PATH = f"/etc/apt/sources.list.d/{ZABBLY_FILENAME}.sources"
ZABBLY_KEYRING_PATH = f"/etc/apt/keyrings/{ZABBLY_FILENAME}.asc"
COPR_REPO_ID = provision_module.COPR_REPO_ID
COPR_REPO_BASEURL_EL9 = provision_module.COPR_REPO_BASEURL_EL9
COPR_REPO_BASEURL_EL10 = provision_module.COPR_REPO_BASEURL_EL10
COPR_REPO_GPGKEY = provision_module.COPR_REPO_GPGKEY
COPR_REPO_PATH = f"/etc/yum.repos.d/{COPR_REPO_ID}.repo"
SERVICE_NAME = provision_module.SERVICE_NAME
OPENRC_SERVICE_NAME = provision_module.OPENRC_SERVICE_NAME
INIT_PROBE_COMMAND = provision_module.INIT_PROBE_COMMAND
INIT_COMMAND = provision_module.INIT_COMMAND
POOL_CREATE_COMMAND = provision_module.POOL_CREATE_COMMAND
BRIDGE_PROBE_COMMAND = provision_module.BRIDGE_PROBE_COMMAND
BRIDGE_REBOOT_KERNEL_COMMAND = provision_module.BRIDGE_REBOOT_KERNEL_COMMAND
BOOT_ID_COMMAND = provision_module.BOOT_ID_COMMAND
REBOOT_COMMAND = provision_module.REBOOT_COMMAND
REBOOT_TIMEOUT = provision_module.REBOOT_TIMEOUT
REBOOT_RETRY = provision_module.REBOOT_RETRY
DATA_CLEANUP_COMMAND = provision_module.DATA_CLEANUP_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
KERNEL_RELEASE = "6.12.121-r0"

KEY_TEXT = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    "\n"
    "mQINBFakeCannedArmoredKeyBodyForOfflineTests0000000000000000000\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)
KEY_BYTES = KEY_TEXT.encode()

_DEFAULT = object()


@pytest.fixture(autouse=True)
def _offline_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every connectivity wait succeed at once."""

    async def fake_connect(self: SimulatedHost) -> None:
        return None

    monkeypatch.setattr(SimulatedHost, "connect", fake_connect)


@pytest.fixture
def canned_key_fetch(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Capture ``apt.sources_file``'s control-side key fetch offline."""
    fetched: list[str] = []
    apt_module = importlib.import_module("reemote.modules.apt.apt")

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return KEY_BYTES

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def sudo(command: str) -> str:
    """The exact shell string an elevated Ubuntu/RedHat action renders."""
    return f"sudo {command}"


def doas(command: str) -> str:
    """The exact shell string an elevated Alpine action renders."""
    return f"doas -n {command}"


def elevated(family: str, command: str) -> str:
    return doas(command) if family == "Alpine" else sudo(command)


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


def provision_vars(
    inventory: list[dict], present: bool = True, reboot_if_needed: bool = False
):
    """Resolve the wave's role variables with optional call-site overrides."""
    return resolve_vars(
        IncusProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": present, "reboot_if_needed": reboot_if_needed},
    )


def make_host(
    entry: dict,
    *,
    major=_DEFAULT,
    codename: str | None = None,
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
) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    family = entry["family"]
    if major is _DEFAULT:
        major = {"Ubuntu": 24, "RedHat": 9, "Alpine": None}[family]
    host.linux_distribution = {
        "name": family,
        "family": family,
        "major": major,
        "minor": None,
        "release_meta": {"VERSION_CODENAME": codename} if codename else {},
    }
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
    return host


def initialized_shells(family: str) -> dict[str, dict]:
    """The elevated shell keys an already-initialized daemon's steps render."""
    return {
        elevated(family, INIT_PROBE_COMMAND): {
            "exit_status": 0,
            "stdout": '[{"name": "default"}]\n',
            "stderr": "",
        },
        elevated(family, provision_module._default_profile_command()): dict(OK),
        elevated(
            family, provision_module._grant_group_command("supervisor")
        ): dict(OK),
        elevated(family, provision_module._idmap_command(family)): dict(OK),
    }


def deprovision_shells(family: str) -> dict[str, dict]:
    return {
        elevated(
            family, provision_module._revoke_group_command("supervisor")
        ): dict(OK),
        elevated(family, provision_module._unmap_command()): dict(OK),
        elevated(family, DATA_CLEANUP_COMMAND): dict(OK),
    }


def reboot_shells() -> dict[str, dict]:
    shells = initialized_shells("Alpine")
    shells.update(
        {
            doas(BRIDGE_PROBE_COMMAND): {
                "exit_status": 1,
                "stdout": "",
                "stderr": "bridge unsupported",
            },
            doas(BRIDGE_REBOOT_KERNEL_COMMAND): {
                "exit_status": 0,
                "stdout": f"{KERNEL_RELEASE}\n",
                "stderr": "",
            },
            doas(f"mkinitfs {KERNEL_RELEASE}"): dict(OK),
            BOOT_ID_COMMAND: {
                "exit_status": 0,
                "stdout": "old-boot-id\n",
                "stderr": "",
            },
            doas(REBOOT_COMMAND): dict(OK),
            doas("modprobe bridge"): dict(OK),
        }
    )
    return shells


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


def barrier_names(report, hostname: str = "host1") -> list[str]:
    return [
        record.barrier.name
        for record in host_records(report, hostname)
        if record.barrier
    ]


def assert_elevated_by(request, tool: str) -> None:
    """Exactly one escalation tool is set on the request."""
    for name in ("sudo", "doas", "su"):
        elevation = getattr(request, name)
        assert elevation.elevates() is (name == tool)


# --- Ubuntu -------------------------------------------------------------------


async def test_ubuntu_24_install_installs_packages_starts_service_and_configures_daemon():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        shell_results=initialized_shells("Ubuntu"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apt_packages) == set(INCUS_PACKAGES)
    assert host.services["incus.service"] == "active"
    assert "incus.service" in host.enabled_services
    assert ZABBLY_SOURCES_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Install Incus",
        "Start the Incus service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apt.packages, systemd.service]
    assert requests[0].kwargs["packages"] == INCUS_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == SERVICE_NAME
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Read Linux distribution",
        "Probe the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert isinstance(barriers[0], FactRequest)
    assert barriers[0].fact_cls is server.LinuxDistribution
    for barrier in barriers[1:]:
        assert isinstance(barrier, ActionRequest)
        assert barrier.kwargs.get("sudo") is True
        assert barrier.kwargs.get("doas", False) is False
    assert host.ran_shells == [
        sudo(INIT_PROBE_COMMAND),
        sudo(provision_module._default_profile_command()),
        sudo(provision_module._grant_group_command("supervisor")),
        sudo(provision_module._idmap_command("Ubuntu")),
    ]


@pytest.mark.parametrize("major", [None, "unreadable"])
async def test_ubuntu_unreadable_major_uses_the_archive_lane(major):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major=major,
        shell_results=initialized_shells("Ubuntu"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert ZABBLY_SOURCES_PATH not in host.remote_files
    assert request_names(report, "host1") == [
        "Install Incus",
        "Start the Incus service",
    ]


async def test_ubuntu_uninitialized_daemon_inits_minimally_when_bridge_supported():
    inventory = make_inventory()
    shells = initialized_shells("Ubuntu")
    shells[sudo(INIT_PROBE_COMMAND)] = {
        "exit_status": 0,
        "stdout": "[]\n",
        "stderr": "",
    }
    shells[sudo(BRIDGE_PROBE_COMMAND)] = dict(OK)
    shells[sudo(INIT_COMMAND)] = dict(OK)
    host = make_host(inventory[0], shell_results=shells)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert host.ran_shells == [
        sudo(INIT_PROBE_COMMAND),
        sudo(BRIDGE_PROBE_COMMAND),
        sudo(INIT_COMMAND),
        sudo(provision_module._default_profile_command()),
        sudo(provision_module._grant_group_command("supervisor")),
        sudo(provision_module._idmap_command("Ubuntu")),
    ]
    assert "Initialize the Incus daemon" in barrier_names(report)


async def test_ubuntu_uninitialized_daemon_creates_pool_when_bridge_unsupported():
    inventory = make_inventory()
    shells = initialized_shells("Ubuntu")
    shells[sudo(INIT_PROBE_COMMAND)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "no daemon",
    }
    shells[sudo(BRIDGE_PROBE_COMMAND)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "bridge unsupported",
    }
    shells[sudo(POOL_CREATE_COMMAND)] = dict(OK)
    host = make_host(inventory[0], shell_results=shells)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert sudo(POOL_CREATE_COMMAND) in host.ran_shells
    assert sudo(INIT_COMMAND) not in host.ran_shells
    assert "Create the default storage pool" in barrier_names(report)


async def test_ubuntu_pre_noble_adds_zabbly_repository_before_installing(
    canned_key_fetch,
):
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major=22,
        codename="jammy",
        shell_results=initialized_shells("Ubuntu"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert canned_key_fetch == [ZABBLY_KEY_URL]
    assert request_names(report, "host1") == [
        "Add the Incus repository",
        "Install Incus",
        "Start the Incus service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        apt.sources_file,
        apt.packages,
        systemd.service,
    ]
    repo_request = requests[0]
    assert repo_request.kwargs["filename"] == ZABBLY_FILENAME
    assert repo_request.kwargs["types"] == ("deb",)
    assert repo_request.kwargs["uris"] == (ZABBLY_URI,)
    assert repo_request.kwargs["suites"] == ("jammy",)
    assert repo_request.kwargs["components"] == ZABBLY_COMPONENTS
    assert repo_request.kwargs["signed_by"] == ZABBLY_KEY_URL
    assert repo_request.kwargs["update_cache"] is True
    assert_elevated_by(repo_request, "sudo")
    assert host.remote_files[ZABBLY_KEYRING_PATH] == KEY_BYTES
    sources_text = host.remote_files[ZABBLY_SOURCES_PATH].decode("utf-8")
    assert "Types: deb" in sources_text
    assert f"URIs: {ZABBLY_URI}" in sources_text
    assert "Suites: jammy" in sources_text
    assert "Components: main" in sources_text
    assert f"Signed-By: {ZABBLY_KEYRING_PATH}" in sources_text
    assert set(host.apt_packages) == set(INCUS_PACKAGES)


async def test_ubuntu_pre_noble_requires_a_release_codename():
    inventory = make_inventory()
    host = make_host(
        inventory[0],
        major=22,
        codename=None,
        shell_results=initialized_shells("Ubuntu"),
    )

    with pytest.raises(ValueError, match="no VERSION_CODENAME"):
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )


# --- RedHat -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("major", "expected_baseurl", "expected_description"),
    [
        (9, COPR_REPO_BASEURL_EL9, "Incus for Enterprise Linux 9"),
        (10, COPR_REPO_BASEURL_EL10, "Incus for Enterprise Linux 10"),
        ("10", COPR_REPO_BASEURL_EL10, "Incus for Enterprise Linux 10"),
        (None, COPR_REPO_BASEURL_EL9, "Incus for Enterprise Linux 9"),
        ("unreadable", COPR_REPO_BASEURL_EL9, "Incus for Enterprise Linux 9"),
    ],
)
async def test_redhat_install_adds_epel_and_copr_then_installs(
    major, expected_baseurl, expected_description
):
    inventory = make_inventory("RedHat")
    host = make_host(
        inventory[0],
        major=major,
        shell_results=initialized_shells("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {*EPEL_PACKAGES, *INCUS_PACKAGES}
    assert host.apt_packages == {}
    assert host.services["incus.service"] == "active"
    assert "incus.service" in host.enabled_services
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Add the Incus Copr repository",
        "Install Incus",
        "Start the Incus service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        dnf.packages,
        dnf.repo,
        dnf.packages,
        systemd.service,
    ]
    assert requests[0].kwargs["packages"] == EPEL_PACKAGES
    assert requests[1].kwargs["src"] == COPR_REPO_ID
    assert requests[1].kwargs["baseurl"] == expected_baseurl
    assert requests[1].kwargs["description"] == expected_description
    assert requests[1].kwargs["gpgkey"] == COPR_REPO_GPGKEY
    assert requests[1].kwargs["gpgcheck"] is True
    assert requests[1].kwargs["repo_gpgcheck"] is False
    assert requests[1].kwargs["skip_if_unavailable"] is True
    assert requests[2].kwargs["packages"] == INCUS_PACKAGES
    assert "present" not in requests[2].kwargs
    assert requests[3].kwargs["service"] == SERVICE_NAME
    for request in requests:
        assert_elevated_by(request, "sudo")
    repo_text = host.remote_files[COPR_REPO_PATH].decode("utf-8")
    assert f"[{COPR_REPO_ID}]" in repo_text
    assert f"name={expected_description}" in repo_text
    assert f"baseurl={expected_baseurl}" in repo_text
    assert f"gpgkey={COPR_REPO_GPGKEY}" in repo_text
    assert "gpgcheck=1" in repo_text
    assert "repo_gpgcheck=0" in repo_text
    assert "skip_if_unavailable=1" in repo_text
    assert barrier_names(report)[0] == "Read Linux distribution"


# --- Alpine -------------------------------------------------------------------


async def test_alpine_install_installs_packages_and_starts_openrc_service():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results=initialized_shells("Alpine"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert set(host.apk_packages) == set(ALPINE_PACKAGES)
    assert host.services == {}
    assert host.openrc_service_states["default"][OPENRC_SERVICE_NAME] == "started"
    assert OPENRC_SERVICE_NAME in host.openrc_runlevels["default"]
    assert request_names(report, "host1") == [
        "Install Incus",
        "Start the Incus service",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [apk.packages, openrc.service]
    assert requests[0].kwargs["packages"] == ALPINE_PACKAGES
    assert "present" not in requests[0].kwargs
    assert requests[1].kwargs["service"] == OPENRC_SERVICE_NAME
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["enabled"] is True
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Probe the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert all(isinstance(barrier, ActionRequest) for barrier in barriers)
    for barrier in barriers:
        assert barrier.kwargs.get("doas") is True
        assert barrier.kwargs.get("sudo", False) is False
    assert host.ran_shells == [
        doas(INIT_PROBE_COMMAND),
        doas(provision_module._default_profile_command()),
        doas(provision_module._grant_group_command("supervisor")),
        doas(provision_module._idmap_command("Alpine")),
    ]


async def test_alpine_reboot_probe_only_runs_when_requested():
    inventory = make_inventory("Alpine")
    host = make_host(
        inventory[0],
        shell_results=initialized_shells("Alpine"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
    )

    assert doas(BRIDGE_PROBE_COMMAND) not in host.ran_shells
    assert "Probe bridge support before reboot" not in barrier_names(report)


async def test_alpine_reboot_if_needed_recovers_a_bridge_blocked_host(
    monkeypatch: pytest.MonkeyPatch,
):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], shell_results=reboot_shells())
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        host.shell_results[BOOT_ID_COMMAND] = {
            "exit_status": 0,
            "stdout": "new-boot-id\n",
            "stderr": "",
        }

    monkeypatch.setattr(provision_module, "_sleep", fake_sleep)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
        host_factory=lambda entry: host,
    )

    assert sleeps == [REBOOT_RETRY]
    assert host.ran_shells == [
        doas(BRIDGE_PROBE_COMMAND),
        doas(BRIDGE_REBOOT_KERNEL_COMMAND),
        doas(f"mkinitfs {KERNEL_RELEASE}"),
        BOOT_ID_COMMAND,
        doas(REBOOT_COMMAND),
        BOOT_ID_COMMAND,
        BOOT_ID_COMMAND,
        doas("modprobe bridge"),
        doas(INIT_PROBE_COMMAND),
        doas(provision_module._default_profile_command()),
        doas(provision_module._grant_group_command("supervisor")),
        doas(provision_module._idmap_command("Alpine")),
    ]
    assert barrier_names(report) == [
        "Probe bridge support before reboot",
        "Find an installed kernel with the bridge module",
        "Rebuild the installed kernel initramfs",
        "Read the current boot ID",
        "Reboot the host",
        "Wait for the host to reconnect",
        "Wait for a new boot ID",
        "Load the bridge module",
        "Probe the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]
    barriers = [record.barrier for record in host_records(report) if record.barrier]
    assert barriers[4].func is provision_module._reboot_host
    assert isinstance(barriers[5], ActionRequest)
    assert barriers[5].action_cls is WaitForConnection
    assert barriers[5].kwargs["timeout"] == REBOOT_TIMEOUT
    assert barriers[5].kwargs["retry"] == REBOOT_RETRY
    assert barriers[6].func is provision_module._wait_for_new_boot


async def test_alpine_reboot_if_needed_is_skipped_when_bridge_probe_succeeds():
    inventory = make_inventory("Alpine")
    shells = initialized_shells("Alpine")
    shells[doas(BRIDGE_PROBE_COMMAND)] = dict(OK)
    host = make_host(inventory[0], shell_results=shells)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
        host_factory=lambda entry: host,
    )

    assert doas(BRIDGE_REBOOT_KERNEL_COMMAND) not in host.ran_shells
    assert doas(REBOOT_COMMAND) not in host.ran_shells
    assert barrier_names(report) == [
        "Probe bridge support before reboot",
        "Probe the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]


@pytest.mark.parametrize(
    ("exit_status", "stdout"),
    [(0, "\n"), (1, f"{KERNEL_RELEASE}\n")],
)
async def test_alpine_reboot_if_needed_is_skipped_without_an_alternative_kernel(
    exit_status, stdout
):
    inventory = make_inventory("Alpine")
    shells = initialized_shells("Alpine")
    shells[doas(BRIDGE_PROBE_COMMAND)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "bridge unsupported",
    }
    shells[doas(BRIDGE_REBOOT_KERNEL_COMMAND)] = {
        "exit_status": exit_status,
        "stdout": stdout,
        "stderr": "",
    }
    host = make_host(inventory[0], shell_results=shells)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
        host_factory=lambda entry: host,
    )

    assert doas(REBOOT_COMMAND) not in host.ran_shells
    assert doas(f"mkinitfs {KERNEL_RELEASE}") not in host.ran_shells
    assert barrier_names(report) == [
        "Probe bridge support before reboot",
        "Find an installed kernel with the bridge module",
        "Probe the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]


async def test_alpine_reboot_failure_raises_command_error():
    inventory = make_inventory("Alpine")
    shells = reboot_shells()
    shells[doas(REBOOT_COMMAND)] = {
        "exit_status": 4,
        "stdout": "",
        "stderr": "reboot failed",
    }
    host = make_host(inventory[0], shell_results=shells)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == REBOOT_COMMAND
    assert error.exit_status == 4
    assert error.stderr == "reboot failed"
    assert host.ran_shells == [
        doas(BRIDGE_PROBE_COMMAND),
        doas(BRIDGE_REBOOT_KERNEL_COMMAND),
        doas(f"mkinitfs {KERNEL_RELEASE}"),
        BOOT_ID_COMMAND,
        doas(REBOOT_COMMAND),
    ]


async def test_alpine_reboot_connection_drop_is_expected(
    monkeypatch: pytest.MonkeyPatch,
):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], shell_results=reboot_shells())
    original_run_shell = host._run_shell

    async def drop_on_reboot(shell: str):
        if shell == doas(REBOOT_COMMAND):
            host.ran_shells.append(shell)
            raise HostConnectionError(
                [("host1", "192.0.2.10", OSError("connection reset"))]
            )
        return await original_run_shell(shell)

    host._run_shell = drop_on_reboot

    async def fake_sleep(seconds: float) -> None:
        host.shell_results[BOOT_ID_COMMAND] = {
            "exit_status": 0,
            "stdout": "new-boot-id\n",
            "stderr": "",
        }

    monkeypatch.setattr(provision_module, "_sleep", fake_sleep)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
        host_factory=lambda entry: host,
    )

    assert doas(REBOOT_COMMAND) in host.ran_shells
    assert doas("modprobe bridge") in host.ran_shells
    assert "Wait for a new boot ID" in barrier_names(report)


async def test_alpine_reboot_timeout_raises_timeout_error(
    monkeypatch: pytest.MonkeyPatch,
):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0], shell_results=reboot_shells())
    ticks = iter([0.0, REBOOT_TIMEOUT + 1.0])
    monkeypatch.setattr(provision_module, "_now", lambda: next(ticks))

    with pytest.raises(TimeoutError, match="boot ID did not change"):
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True, reboot_if_needed=True)),
            host_factory=lambda entry: host,
        )


async def test_wait_for_new_boot_retries_after_transient_failures(
    monkeypatch: pytest.MonkeyPatch,
):
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])
    outcomes = [
        HostConnectionError([("host1", "192.0.2.10", OSError("reset"))]),
        SimpleNamespace(exit_status=1, stdout="new-boot-id\n", stderr="error"),
        SimpleNamespace(exit_status=0, stdout="old-boot-id\n", stderr=""),
        SimpleNamespace(exit_status=0, stdout="new-boot-id\n", stderr=""),
    ]
    index = 0

    async def sequence(shell: str):
        nonlocal index
        outcome = outcomes[index]
        index += 1
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    host._run_shell = sequence
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(provision_module, "_sleep", fake_sleep)

    await provision_module._wait_for_new_boot(host, "old-boot-id")

    assert index == 4
    assert sleeps == [REBOOT_RETRY, REBOOT_RETRY, REBOOT_RETRY]


# --- shell failures -----------------------------------------------------------


async def test_pool_fallback_failure_raises_command_error():
    inventory = make_inventory()
    shells = initialized_shells("Ubuntu")
    shells[sudo(INIT_PROBE_COMMAND)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "no daemon",
    }
    shells[sudo(BRIDGE_PROBE_COMMAND)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "bridge unsupported",
    }
    shells[sudo(POOL_CREATE_COMMAND)] = {
        "exit_status": 5,
        "stdout": "",
        "stderr": "pool failed",
    }
    host = make_host(inventory[0], shell_results=shells)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == POOL_CREATE_COMMAND
    assert error.exit_status == 5
    assert error.stderr == "pool failed"


async def test_default_profile_failure_raises_command_error():
    inventory = make_inventory()
    profile_command = provision_module._default_profile_command()
    shells = initialized_shells("Ubuntu")
    shells[sudo(profile_command)] = {
        "exit_status": 2,
        "stdout": "",
        "stderr": "profile broke",
    }
    host = make_host(inventory[0], shell_results=shells)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == profile_command
    assert error.exit_status == 2
    assert error.stderr == "profile broke"


async def test_grant_failure_raises_command_error():
    inventory = make_inventory()
    grant_command = provision_module._grant_group_command("supervisor")
    shells = initialized_shells("Ubuntu")
    shells[sudo(grant_command)] = {
        "exit_status": 3,
        "stdout": "",
        "stderr": "no socket",
    }
    host = make_host(inventory[0], shell_results=shells)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == grant_command
    assert error.exit_status == 3
    assert error.stderr == "no socket"


async def test_idmap_failure_raises_command_error():
    inventory = make_inventory()
    idmap_command = provision_module._idmap_command("Ubuntu")
    shells = initialized_shells("Ubuntu")
    shells[sudo(idmap_command)] = {
        "exit_status": 4,
        "stdout": "",
        "stderr": "subuid broke",
    }
    host = make_host(inventory[0], shell_results=shells)

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, True)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == idmap_command
    assert error.exit_status == 4
    assert error.stderr == "subuid broke"


# --- deprovision --------------------------------------------------------------


async def test_ubuntu_deprovision_revokes_stops_purges_and_cleans_up():
    inventory = make_inventory()
    revoke_command = provision_module._revoke_group_command("supervisor")
    unmap_command = provision_module._unmap_command()
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in INCUS_PACKAGES},
        services={"incus.service": "active"},
        enabled_services={"incus.service"},
        remote_files={
            ZABBLY_SOURCES_PATH: b"Types: deb\n",
            ZABBLY_KEYRING_PATH: KEY_BYTES,
        },
        existing_files={ZABBLY_SOURCES_PATH, ZABBLY_KEYRING_PATH},
        file_stats={
            ZABBLY_SOURCES_PATH: {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": 11,
            },
            ZABBLY_KEYRING_PATH: {
                "user": "root",
                "group": "root",
                "mode": 644,
                "size": len(KEY_BYTES),
            },
        },
        shell_results=deprovision_shells("Ubuntu"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apt_packages == {}
    assert ZABBLY_SOURCES_PATH not in host.remote_files
    assert ZABBLY_KEYRING_PATH not in host.remote_files
    assert host.services["incus.service"] == "inactive"
    assert "incus.service" not in host.enabled_services
    assert host.ran_shells == [
        sudo(revoke_command),
        sudo(unmap_command),
        sudo(DATA_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable Incus",
        "Remove Incus",
        "Remove the Incus repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        apt.packages,
        apt.sources_file,
    ]
    assert requests[0].kwargs["service"] == SERVICE_NAME
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == INCUS_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[1].kwargs["purge"] is True
    assert requests[2].kwargs["filename"] == ZABBLY_FILENAME
    assert requests[2].kwargs["signed_by"] == ZABBLY_KEY_URL
    assert requests[2].kwargs["present"] is False
    assert requests[2].kwargs["update_cache"] is True
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Revoke the admin socket group from the login user",
        "Remove the root subordinate-ID range",
        "Remove the Incus state and bridge links",
    ]
    for record in host_records(report):
        if isinstance(record.barrier, ActionRequest):
            assert record.barrier.kwargs.get("sudo") is True
            assert record.barrier.kwargs.get("doas", False) is False


async def test_redhat_deprovision_revokes_stops_removes_packages_and_repo():
    inventory = make_inventory("RedHat")
    revoke_command = provision_module._revoke_group_command("supervisor")
    unmap_command = provision_module._unmap_command()
    host = make_host(
        inventory[0],
        packages={name: [""] for name in (*EPEL_PACKAGES, *INCUS_PACKAGES)},
        services={"incus.service": "active"},
        enabled_services={"incus.service"},
        remote_files={COPR_REPO_PATH: f"[{COPR_REPO_ID}]\nbaseurl=x\n".encode()},
        existing_files={COPR_REPO_PATH},
        shell_results=deprovision_shells("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == set(EPEL_PACKAGES)
    assert COPR_REPO_PATH not in host.remote_files
    assert COPR_REPO_PATH not in host.existing_files
    assert host.services["incus.service"] == "inactive"
    assert "incus.service" not in host.enabled_services
    assert host.ran_shells == [
        sudo(revoke_command),
        sudo(unmap_command),
        sudo(DATA_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable Incus",
        "Remove Incus",
        "Remove the Incus Copr repository",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [
        systemd.service,
        dnf.packages,
        dnf.repo,
    ]
    assert requests[0].kwargs["service"] == SERVICE_NAME
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == INCUS_PACKAGES
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["src"] == COPR_REPO_ID
    assert requests[2].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "sudo")
    assert barrier_names(report) == [
        "Revoke the admin socket group from the login user",
        "Remove the root subordinate-ID range",
        "Remove the Incus state and bridge links",
    ]


async def test_alpine_deprovision_stops_openrc_removes_apk_and_cleans_up():
    inventory = make_inventory("Alpine")
    revoke_command = provision_module._revoke_group_command("supervisor")
    unmap_command = provision_module._unmap_command()
    host = make_host(
        inventory[0],
        apk_packages={name: ["1.0-r0"] for name in ALPINE_PACKAGES},
        openrc_service_states={"default": {OPENRC_SERVICE_NAME: "started"}},
        openrc_runlevels={"default": [OPENRC_SERVICE_NAME]},
        shell_results=deprovision_shells("Alpine"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, False)),
        host_factory=lambda entry: host,
    )

    assert host.apk_packages == {}
    assert OPENRC_SERVICE_NAME not in host.openrc_service_states.get("default", {})
    assert OPENRC_SERVICE_NAME not in host.openrc_runlevels.get("default", [])
    assert host.ran_shells == [
        doas(revoke_command),
        doas(unmap_command),
        doas(DATA_CLEANUP_COMMAND),
    ]
    assert request_names(report, "host1") == [
        "Stop and disable Incus",
        "Remove Incus",
    ]
    requests = planned_requests(report)
    assert [request.func for request in requests] == [openrc.service, apk.packages]
    assert requests[0].kwargs["service"] == OPENRC_SERVICE_NAME
    assert requests[0].kwargs["running"] is False
    assert requests[0].kwargs["enabled"] is False
    assert requests[1].kwargs["packages"] == ALPINE_PACKAGES
    assert requests[1].kwargs["present"] is False
    for request in requests:
        assert_elevated_by(request, "doas")
    assert barrier_names(report) == [
        "Revoke the admin socket group from the login user",
        "Remove the root subordinate-ID range",
        "Remove the Incus state and bridge links",
    ]


@pytest.mark.parametrize("failing", ["revoke", "unmap", "cleanup"])
async def test_deprovision_shell_failure_raises_command_error(failing):
    inventory = make_inventory()
    revoke_command = provision_module._revoke_group_command("supervisor")
    unmap_command = provision_module._unmap_command()
    commands = {
        "revoke": revoke_command,
        "unmap": unmap_command,
        "cleanup": DATA_CLEANUP_COMMAND,
    }
    failing_command = commands[failing]
    shells = deprovision_shells("Ubuntu")
    shells[sudo(failing_command)] = {
        "exit_status": 7,
        "stdout": "",
        "stderr": "deprovision broke",
    }
    host = make_host(
        inventory[0],
        apt_packages={name: [""] for name in INCUS_PACKAGES},
        shell_results=shells,
    )

    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            inventory,
            provision_wave(provision_vars(inventory, False)),
            host_factory=lambda entry: host,
        )

    error = excinfo.value
    assert error.host == "host1"
    assert error.command == failing_command
    assert error.exit_status == 7
    assert error.stderr == "deprovision broke"


# --- variables, dry preview and the family guard ------------------------------


async def test_present_defaults_to_true():
    inventory = make_inventory("RedHat")
    vars_set = resolve_vars(IncusProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is True
    assert vars_set["host1"].reboot_if_needed is False

    host = make_host(
        inventory[0],
        shell_results=initialized_shells("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {*EPEL_PACKAGES, *INCUS_PACKAGES}
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Add the Incus Copr repository",
        "Install Incus",
        "Start the Incus service",
    ]


async def test_inventory_role_variable_selects_deprovision():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(IncusProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].present is False

    host = make_host(
        inventory[0],
        packages={name: [""] for name in INCUS_PACKAGES},
        shell_results=deprovision_shells("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert host.packages == {}
    assert request_names(report, "host1") == [
        "Stop and disable Incus",
        "Remove Incus",
        "Remove the Incus Copr repository",
    ]


async def test_reboot_if_needed_role_variable_arms_alpine_reboot(
    monkeypatch: pytest.MonkeyPatch,
):
    inventory = make_inventory("Alpine")
    inventory[0]["roles"] = {PROVISION_ROLE: {"reboot_if_needed": True}}
    vars_set = resolve_vars(IncusProvisionVars, PROVISION_ROLE, inventory)
    assert vars_set["host1"].reboot_if_needed is True

    host = make_host(inventory[0], shell_results=reboot_shells())

    async def fake_sleep(seconds: float) -> None:
        host.shell_results[BOOT_ID_COMMAND] = {
            "exit_status": 0,
            "stdout": "new-boot-id\n",
            "stderr": "",
        }

    monkeypatch.setattr(provision_module, "_sleep", fake_sleep)

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert doas(BRIDGE_PROBE_COMMAND) in host.ran_shells
    assert "Reboot the host" in barrier_names(report)


async def test_override_takes_precedence_over_inventory_role_variable():
    inventory = make_inventory("RedHat")
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": False}}
    vars_set = resolve_vars(
        IncusProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True},
    )
    assert vars_set["host1"].present is True

    host = make_host(
        inventory[0],
        shell_results=initialized_shells("RedHat"),
    )

    report, _hosts = await run_waves(
        inventory,
        provision_wave(vars_set),
        host_factory=lambda entry: host,
    )

    assert set(host.packages) == {*EPEL_PACKAGES, *INCUS_PACKAGES}
    assert request_names(report, "host1") == [
        "Install EPEL repository",
        "Add the Incus Copr repository",
        "Install Incus",
        "Start the Incus service",
    ]


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_present_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"present": value}}
    with pytest.raises(ValidationError):
        resolve_vars(IncusProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("value", ["maybe", None])
def test_invalid_reboot_if_needed_role_variable_is_rejected_at_resolve_time(value):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"reboot_if_needed": value}}
    with pytest.raises(ValidationError):
        resolve_vars(IncusProvisionVars, PROVISION_ROLE, inventory)


def test_model_is_frozen_and_rejects_unknown_fields():
    variables = IncusProvisionVars()
    assert variables.present is True
    assert variables.reboot_if_needed is False
    with pytest.raises(ValidationError):
        variables.present = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        IncusProvisionVars(extra_field=True)  # type: ignore[call-arg]


async def test_dry_preview_stops_at_ubuntu_fact_barrier():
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
    assert host.ran_shells == []
    assert all(record.planned is None for record in report.records)
    assert report.records
    assert all(record.unknown for record in report.records)
    assert report.records[0].barrier.fact_cls is server.LinuxDistribution


async def test_dry_preview_resolves_ubuntu_fact_and_assumes_action_barriers():
    inventory = make_inventory()
    host = make_host(inventory[0])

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
    assert len(fact_records) == 1
    assert fact_records[0].unknown is False
    assert fact_records[0].outcome["name"] == "Ubuntu"
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install Incus",
        "Start the Incus service",
    ]
    action_records = [
        record
        for record in host_records(report)
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [record.barrier.name for record in action_records] == [
        "Probe the Incus daemon",
        "Probe bridge support",
        "Initialize the Incus daemon",
        "Ensure the default profile root device",
        "Grant the admin socket group to the login user",
        "Give root a subordinate-ID range",
    ]
    assert all(
        record.assumed is True
        and record.unknown is False
        and record.outcome == {"exit_status": 0, "stdout": "", "stderr": ""}
        for record in action_records
    )
    assert [record.estimated for record in action_records] == [
        False,
        True,
        True,
        True,
        True,
        True,
    ]
    assert action_records[0].barrier.kwargs["command"] == INIT_PROBE_COMMAND
    assert action_records[1].barrier.kwargs["command"] == BRIDGE_PROBE_COMMAND
    assert [record.estimated for record in host_records(report) if record.planned] == [
        False,
        False,
    ]
    assert host.apt_packages == {}
    assert host.services == {}
    assert host.ran_shells == []
    assert report.merged().log == []


async def test_dry_preview_shows_alpine_plan_without_applying():
    inventory = make_inventory("Alpine")
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, True)),
        host_factory=lambda entry: host,
        dry=True,
    )

    assert host.apk_packages == {}
    planned = [record.planned for record in host_records(report) if record.planned]
    assert [plan.request.name for plan in planned] == [
        "Install Incus",
        "Start the Incus service",
    ]
    records = host_records(report)
    planned_records = [record for record in records if record.planned]
    assert all(record.unknown is False for record in planned_records)
    barrier_records = [record for record in records if record.barrier]
    assert len(barrier_records) == 1
    assert barrier_records[0].unknown is True
    assert isinstance(barrier_records[0].barrier, ActionRequest)
    assert barrier_records[0].barrier.kwargs["command"] == INIT_PROBE_COMMAND
    assert host.ran_shells == []


@pytest.mark.parametrize("present", [True, False])
def test_family_guard_returns_before_first_yield(present):
    deploy = provision_wave(provision_vars(make_inventory(), present))
    host = Host(name="other", family="Archlinux")
    assert list(deploy(host)) == []


def test_supported_families_match_the_module_example():
    assert SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
