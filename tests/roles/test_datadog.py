# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``datadog`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, await datadog(v), host_factory=...)``. The factory is
``async def`` -- it fetches the nine signing keys (five apt, four rpm)
control-side before returning the deploy -- so the test stubs
``files._fetch_url_bytes`` (autouse) and awaits the factory.

The role now serves two families: the inventory carries an Ubuntu host and a
RedHat co-target sharing one role mapping (so the apt and dnf install branches
both run and must converge to identical wave counts), plus an Alpine host that
the family guard skips whole.

The load-bearing assertion is unchanged: run the role, then run it *again*
against the same persistent hosts, and the second pass must report no change
anywhere and queue no restart handler. Under ``run_waves`` the rerun re-derives
every barrier outcome rather than reusing a frozen plan dict, so convergence
proves the barriers themselves are honest.

Three simulation limits are bridged explicitly between the passes:

* ``gpg_keyrings`` entries hold content-hash stub keys (the simulation parses no
  OpenPGP), so the real imported fingerprints are seeded by hand;
* ``rpm_gpg_keys`` entries likewise hold content-hash stub keyids, so the pinned
  ``RPM_KEY_IDS`` are bridged by hand -- the elasticsearch precedent -- which is
  what lets ``dnf.key``'s keyid gate short-circuit on the rerun;
* ``systemd_unit_files`` is a static table, so a unit whose file the deploy
  removed is forgotten by hand -- what ``daemon-reload`` does for real.

The ``find`` seam is recomputed from the simulated filesystem after every pass,
so the second pass really does observe the first pass's removals.
"""

from pathlib import Path
from typing import Any

import pytest

from reemote import run_waves
from reemote.modules.files import FindFiles
from reemote.modules.files import files as files_module
from reemote.roles import DatadogVars, datadog
from reemote.roles.datadog import (
    APT_KEY_FINGERPRINTS,
    APT_KEY_URLS,
    BOOTSTRAP_PACKAGES,
    CHECKS_D,
    CONF_D,
    CONFIG_DIR,
    LEGACY_INSTALLER_PATHS,
    LEGACY_INSTALLER_UNITS,
    MANAGED_HEADER,
    ROLE_VERSION,
    RPM_KEY_IDS,
    RPM_KEY_URLS,
    SOURCES_LIST_D,
    USR_SHARE_KEYRING,
    YUM_REPO_SECTION,
)
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

#: All nine armored key bodies the async factory fetches -- five apt, then four
#: rpm, one per URL in ``APT_KEY_URLS + RPM_KEY_URLS``.
ALL_KEY_URLS = APT_KEY_URLS + RPM_KEY_URLS
KEYS = tuple(
    (
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
        f"simulated key body {index}, not real key material\n"
        "-----END PGP PUBLIC KEY BLOCK-----\n"
    )
    for index in range(len(ALL_KEY_URLS))
)
#: The five apt bodies, which the Ubuntu deploy accumulates into the keyring.
APT_KEYS = KEYS[: len(APT_KEY_URLS)]

API_KEY = "0123456789abcdef0123456789abcdef"
LEGACY_LIST = "/etc/apt/sources.list.d/datadog.list"
LEGACY_LINE = "deb https://apt.datadoghq.com/ stable 7"
REDHAT_REPO = f"/etc/yum.repos.d/{YUM_REPO_SECTION}.repo"
INSTALLER_UNIT_FILE = "/etc/systemd/system/datadog-installer.service"
AGENT_YAML = "/etc/datadog-agent/datadog.yaml"
DISK_CONF = "/etc/datadog-agent/conf.d/disk.d/conf.yaml"
DEFAULT_CONF = "/etc/datadog-agent/conf.d/network.d/conf.yaml.default"
EXAMPLE_CONF = "/etc/datadog-agent/conf.d/ntp.d/conf.yaml.example"
CUSTOM_CHECK = "mycheck"


@pytest.fixture
def canned_fetch(monkeypatch):
    """Stub the control-side key fetches the async factory always performs.

    ``files.fetch_url`` looks ``_fetch_url_bytes`` up as a module global at call
    time, so patching it redirects the factory's nine awaits. Every test that
    drives ``run_role`` requests this fixture explicitly -- the factory fetches
    unconditionally, even under ``dry``.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        index = ALL_KEY_URLS.index(url)
        return KEYS[index].encode("utf-8")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def make_inventory(custom_check_source: Path) -> list[dict[str, Any]]:
    """Ubuntu + RedHat co-targets sharing one role mapping, plus a skipped Alpine host."""
    mapping = {
        "api_key": API_KEY,
        "site": "datadoghq.eu",
        "checks": {"disk": {"instances": [{"use_mount": True}]}},
        "custom_checks": {CUSTOM_CHECK: str(custom_check_source)},
        "disable_untracked_checks": True,
        "disable_default_checks": True,
        "disable_example_checks": True,
    }
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"datadog": mapping},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "tags": ["redhat_host", "dnf_package_manager"],
            "roles": {"datadog": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "admin"},
            "tags": ["alpine_host", "apk_package_manager"],
        },
    ]


def user_row(name: str, group: str, groups: list[str], uid: int) -> dict[str, Any]:
    """One ``Users`` entry, in the shape the fact's parser produces."""
    return {
        "home": f"/home/{name}",
        "comment": None,
        "shell": "/bin/bash",
        "group": group,
        "groups": groups,
        "uid": uid,
        "gid": uid,
        "lastlog": None,
        "login_time": None,
        "password": "",
    }


def refresh_search_seams(host: SimulatedHost) -> None:
    """Re-derive the ``find`` answer from the simulated filesystem."""
    conf_d = Path(CONF_D)
    host.find_results = {
        FindFiles.command(CONF_D, fname="conf.yaml*", maxdepth=2): sorted(
            path
            for path in host.remote_files
            if Path(path).parent.parent == conf_d
            and Path(path).name.startswith("conf.yaml")
        ),
    }


def _seed_common(
    host: SimulatedHost, extra_files: dict[str, bytes] | None = None
) -> None:
    """State both target families share: the config files, the legacy installer
    unit, the agent group/user, and the systemd/finder seams."""
    files = {
        INSTALLER_UNIT_FILE: b"[Unit]\nDescription=legacy installer\n",
        DISK_CONF: b"# a stale, hand-edited check config\n",
        DEFAULT_CONF: b"instances: []\n",
        EXAMPLE_CONF: b"instances: []\n",
    }
    if extra_files:
        files.update(extra_files)
    host.remote_files = files
    host.existing_files = set(files)
    host.file_stats = {
        path: {"user": "root", "group": "root", "mode": 644, "size": len(data)}
        for path, data in files.items()
    }
    host.os_groups = ["admin", "sudo", "dd-agent"]
    host.os_users = {
        "admin": user_row("admin", "admin", ["sudo"], 1000),
        "dd-agent": user_row("dd-agent", "dd-agent", [], 999),
    }
    host.systemd_unit_files = {
        "datadog-agent.service": {"state": "disabled", "preset": "enabled"},
        "datadog-agent-process.service": {"state": "disabled", "preset": "enabled"},
        "datadog-agent-trace.service": {"state": "disabled", "preset": "enabled"},
        "datadog-installer.service": {"state": "enabled", "preset": "enabled"},
    }
    host.services = {"datadog-installer.service": "active"}
    host.enabled_services = {"datadog-installer.service"}
    host.directory_stats = {
        CONFIG_DIR: {"mode": 755, "user": "root", "group": "root"}
    }
    refresh_search_seams(host)


def seed(host: SimulatedHost) -> None:
    """Ubuntu pre-state: an older apt agent, the legacy repo line, a stale installer."""
    _seed_common(host, extra_files={LEGACY_LIST: f"{LEGACY_LINE}\n".encode()})
    host.apt_packages = {
        "datadog-agent": ["1:7.50.0-1"],
        "datadog-signing-keys": ["1.0.0-1"],
        "datadog-installer": ["0.1.0-1"],
    }
    host.apt_upgradable = [
        {
            "name": "datadog-agent",
            "installed": "1:7.50.0-1",
            "candidate": "1:7.60.0-1",
        }
    ]
    host.apt_sources = [
        {
            "type": "deb",
            "url": "https://apt.datadoghq.com/",
            "distribution": "stable",
            "components": ["7"],
            "options": {},
            "filename": LEGACY_LIST,
        },
        {
            "type": "deb",
            "url": "http://archive.ubuntu.com/ubuntu",
            "distribution": "noble",
            "components": ["main", "restricted"],
            "options": {},
            "filename": "/etc/apt/sources.list",
        },
    ]


def seed_redhat(host: SimulatedHost) -> None:
    """RedHat pre-state: an older dnf agent, a stale installer, no rpm keys yet.

    The apt seams stay empty -- the RedHat branch reads ``DnfPackages`` and
    imports into the rpm keyring, never the apt stores. Versions are un-epoched
    (rpm's ``VERSION-RELEASE``, which ``DnfPackages`` reports).
    """
    _seed_common(host)
    host.packages = {
        "datadog-agent": ["7.50.0-1"],
        "datadog-installer": ["0.1.0-1"],
    }
    host.dnf_upgradable = [
        {
            "name": "datadog-agent",
            "installed": "7.50.0-1",
            "candidate": "7.60.0-1",
        }
    ]
    host.repositories = []
    host.rpm_gpg_keys = []


def settle(host: SimulatedHost) -> None:
    """Bridge the three subsystems the simulation does not model, between passes."""
    for keyring in host.gpg_keyrings:
        if keyring["path"] == USR_SHARE_KEYRING:
            keyring["keys"] = [
                {
                    "id": fingerprint[-16:],
                    "fingerprint": fingerprint,
                    "validity": "-",
                    "length": 4096,
                    "subkeys": [],
                    "uid": "Datadog Packages <package@datadoghq.com>",
                }
                for fingerprint in APT_KEY_FINGERPRINTS
            ]
    # The rpm keyring holds content-hash stub keyids after ``dnf.key`` imports;
    # rewrite them positionally (import order) to the pinned short ids so the
    # rerun's keyid gate short-circuits -- the elasticsearch settle pattern.
    for entry, keyid in zip(host.rpm_gpg_keys, RPM_KEY_IDS):
        entry["keyid"] = keyid
    for unit in LEGACY_INSTALLER_UNITS:
        paths = [
            path for path in LEGACY_INSTALLER_PATHS if path.endswith(f"/{unit}")
        ]
        if not any(path in host.existing_files for path in paths):
            host.systemd_unit_files.pop(unit, None)
            host.services.pop(unit, None)
            host.enabled_services.discard(unit)
    # Sync existing_files with directory_stats (files.directory writes the
    # stat row but not the existence seam).
    host.existing_files |= set(host.directory_stats)
    refresh_search_seams(host)


@pytest.fixture
def rig(tmp_path: Path) -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """An inventory plus the persistent simulated hosts it materializes into."""
    source = tmp_path / f"{CUSTOM_CHECK}.py"
    source.write_text("from datadog_checks.base import AgentCheck\n", encoding="utf-8")
    inventory = make_inventory(source)
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        family = entry.get("family")
        if family == "Ubuntu":
            seed(host)
        elif family == "RedHat":
            seed_redhat(host)
        hosts[host.name] = host
    return inventory, hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    overrides: dict[str, Any] | None = None,
) -> Any:
    """Resolve variables, await the async factory, and run one wave pass."""
    v = resolve_vars(DatadogVars, "datadog", inventory, overrides=overrides)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    deploy = await datadog(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


# --- the first pass really deploys the role ----------------------------------


async def test_first_pass_installs_and_configures_the_agent(rig, canned_fetch):
    inventory, hosts = rig
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The async factory fetched all nine keys control-side (five apt, four rpm).
    assert canned_fetch == list(ALL_KEY_URLS)

    # The legacy installer is gone: package, unit state and unit files.
    assert "datadog-installer" not in host.apt_packages
    assert "datadog-installer.service" not in host.enabled_services
    assert INSTALLER_UNIT_FILE not in host.existing_files

    # Bootstrap, agent and signing keys are installed.
    for package in (*BOOTSTRAP_PACKAGES, "datadog-agent", "datadog-signing-keys"):
        assert package in host.apt_packages

    # latest=True upgraded the agent to its candidate version.
    assert host.apt_packages["datadog-agent"] == ["1:7.60.0-1"]
    assert host.apt_upgradable == []

    # The five apt imports accumulated additively in the shared keyring.
    assert host.remote_files[USR_SHARE_KEYRING] == "".join(APT_KEYS).encode()
    assert host.file_stats[USR_SHARE_KEYRING]["mode"] == 644
    assert host.gpg_keys == []
    (keyring_entry,) = host.gpg_keyrings
    assert keyring_entry["path"] == USR_SHARE_KEYRING
    assert len(keyring_entry["keys"]) == len(APT_KEY_URLS)

    # The legacy line is removed -- and with it the file, which held nothing
    # else, so apt.repo unlinked the emptied .list (issue #120) rather than
    # leaving a 0-byte stub behind. The signed-by repo for major 7 is present.
    assert LEGACY_LIST not in host.remote_files
    assert LEGACY_LIST not in host.existing_files
    assert all(e.get("filename") != LEGACY_LIST for e in host.apt_sources)
    repo_file = f"{SOURCES_LIST_D}/ansible_datadog_7.list"
    assert repo_file in host.remote_files

    # The rendered configuration, with the role's ownership and mode.
    config = host.remote_files[AGENT_YAML].decode()
    assert f"api_key: {API_KEY}" in config
    assert "site: datadoghq.eu" in config
    assert "remote_updates: True" in config
    assert host.file_stats[AGENT_YAML] == {
        "user": "dd-agent",
        "group": "dd-agent",
        "mode": 640,
        "size": len(config.encode()),
    }
    assert host.remote_files[DISK_CONF].decode().startswith(MANAGED_HEADER)
    assert "use_mount: true" in host.remote_files[DISK_CONF].decode()
    assert host.remote_files[f"{CHECKS_D}/{CUSTOM_CHECK}.py"].startswith(
        b"from datadog_checks.base"
    )
    install_info = host.remote_files[f"{CONFIG_DIR}/install_info"].decode()
    assert "tool: reemote" in install_info
    assert f"installer_version: datadog_role-{ROLE_VERSION}" in install_info

    # The conf.d sweep removed the untracked default/example configs.
    assert DEFAULT_CONF not in host.existing_files
    assert EXAMPLE_CONF not in host.existing_files
    assert DISK_CONF in host.existing_files

    # The login user is never added to the agent group.
    assert "dd-agent" not in host.os_users["admin"]["groups"]
    assert host.os_users["admin"]["groups"] == ["sudo"]

    # The agent is running and enabled.
    assert host.services["datadog-agent.service"] == "active"
    assert "datadog-agent.service" in host.enabled_services

    # The restart handler fired for the agent, not sysprobe.
    log = report.merged().log
    agent_restarts = [
        e for e in log if "Restart datadog-agent" in e.name and e.changed
    ]
    assert agent_restarts
    sysprobe_restarts = [
        e for e in log if "sysprobe" in e.name and e.changed
    ]
    assert not sysprobe_restarts


async def test_install_only_without_key_leaves_agent_disabled(rig, canned_fetch):
    inventory, hosts = rig
    inventory[0]["roles"]["datadog"] = {}
    overrides = {"manage_config": False, "enabled": False}

    await run_role(inventory, hosts, overrides=overrides)
    host = hosts["ubuntu"]

    assert "datadog-agent" in host.apt_packages
    assert AGENT_YAML not in host.existing_files
    assert host.services.get("datadog-agent.service") != "active"
    assert "datadog-agent.service" not in host.enabled_services

    for h in hosts.values():
        settle(h)
    second = await run_role(inventory, hosts, overrides=overrides)
    assert changed_entries(second) == []


async def test_redhat_first_pass_installs_the_agent(rig, canned_fetch):
    inventory, hosts = rig
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    # The legacy installer is gone through dnf, never the apt store.
    assert "datadog-installer" not in host.packages
    assert "datadog-installer" not in host.apt_packages

    # latest=True upgraded the dnf agent to its candidate version, and the
    # apt-only signing-keys package is never installed on RedHat.
    assert host.packages["datadog-agent"] == ["7.60.0-1"]
    assert host.dnf_upgradable == []
    assert "datadog-signing-keys" not in host.packages

    # The four rpm keys imported into the rpm keyring (stub keyids, pre-bridge).
    assert len(host.rpm_gpg_keys) == len(RPM_KEY_URLS)

    # The single datadog yum repo file is written; the apt keyring is untouched.
    assert REDHAT_REPO in host.remote_files
    repo_body = host.remote_files[REDHAT_REPO].decode()
    assert "[datadog]" in repo_body
    assert "includepkgs=datadog-agent" in repo_body
    assert "repo_gpgcheck=1" in repo_body
    assert USR_SHARE_KEYRING not in host.remote_files
    assert all(kr["path"] != USR_SHARE_KEYRING for kr in host.gpg_keyrings)

    # The configure stage is family-neutral: the same rendered config as Ubuntu.
    config = host.remote_files[AGENT_YAML].decode()
    assert f"api_key: {API_KEY}" in config
    assert "site: datadoghq.eu" in config

    # RedHat is a real target now -- it emits changed requests, unlike Alpine.
    log = report.merged().log
    assert any(e.host == "web1" and e.changed for e in log)


async def test_redhat_converges_on_the_second_pass(rig, canned_fetch):
    inventory, hosts = rig
    await run_role(inventory, hosts)
    host = hosts["web1"]
    settle(host)

    second = await run_role(inventory, hosts)
    redhat = [e for e in second.merged().log if e.host == "web1"]
    assert [e for e in redhat if e.changed] == []
    assert not any("Restart" in e.name and e.changed for e in redhat)


async def test_alpine_host_is_never_touched(rig, canned_fetch):
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    skipped = hosts["db1"]
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.os_users == {}
    # The off-family Alpine host emits no log entries at all (the family guard
    # returns before the first yield), while the RedHat co-target now does emit.
    log = report.merged().log
    assert not any(entry.host == "db1" for entry in log)
    assert any(entry.host == "web1" for entry in log)


# --- the second pass is a no-op ----------------------------------------------


async def test_second_pass_changes_nothing_and_queues_no_handler(rig, canned_fetch):
    inventory, hosts = rig
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    for host in hosts.values():
        settle(host)
    second = await run_role(inventory, hosts)

    assert changed_entries(second) == []
    # No restart handler fires on a converged host.
    log = second.merged().log
    assert not any("Restart" in e.name and e.changed for e in log)


async def test_dry_preview_does_not_mutate(rig, canned_fetch):
    """``dry=True`` stops after prepare, so it must not mutate the target."""
    inventory, hosts = rig
    before = dict(hosts["ubuntu"].remote_files)
    await run_role(inventory, hosts, dry=True)
    assert hosts["ubuntu"].remote_files == before
