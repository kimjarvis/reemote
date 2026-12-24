# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``caddy`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
caddy``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, caddy(v), host_factory=...)``. Three control-side
fetches ride the ``_fetch_url_bytes`` seam -- the GitHub releases API
behind an empty ``caddy_version``, the ``caddy_<version>_checksums.txt`` the
sha512 pin is parsed from, and the tarball ``files.unarchive`` fetches -- so the
whole stream answers offline.

Three ``act(Shell)`` barriers and a ``fact(FileExists)`` are re-derived from the
simulated filesystem before every pass (the ``settle`` precedent):

* ``systemctl --version`` answers a fixed banner (it selects the unit-template
  branch);
* the ``caddy version`` probe (the role's update gate, deviation D3) answers the
  installed version once the binary exists and exit 127 while it is absent, so a
  *second* pass skips the download pair entirely;
* ``getcap`` answers empty the first time (so ``setcap`` runs) and reports the
  capability once a ``setcap`` has been recorded in ``ran_shells`` (so the
  second pass skips it, deviation D6).

The load-bearing claim is idempotence: after a first pass that installs the
binary, the account, the directories, the Caddyfile, the unit, grants the
capability and fires both handlers, a second pass reports no change anywhere and
the handler waves simply do not exist.
"""

import hashlib
import json
from typing import Any

import pytest

from reemote import run_waves
from reemote.modules.files import files as files_module
from reemote.roles import CaddyVars, caddy
from reemote.roles.caddy import (
    CAPABILITY_SPEC,
    CONFIG_NAME,
    COPY_NAME,
    LATEST_RELEASE_API_URL,
    RELOAD_HANDLER,
    RESTART_HANDLER,
    UNIT_NAME,
    EnvironmentVariable,
    bin_path,
    checksum_url,
    download_url,
    go_arch_for,
    parse_checksum,
    parse_release_tag,
    parse_systemd_version,
    render_unit,
    version_command,
)
from reemote.rolevars import resolve_vars
from reemote.stages import ActionRequest, ControlRequest, FactRequest
from tests.simulated_host import SimulatedHost

VERSION = "2.8.4"
ARCH = "amd64"
OS = "linux"
BIN = bin_path(CaddyVars())
TARBALL_URL = download_url(VERSION, OS, ARCH)
CHECKSUM_URL = checksum_url(VERSION, OS)
TARBALL = b"\x7fELF\x02\x01\x00 caddy-canned-tarball-bytes \x00"
TARBALL_SHA512 = hashlib.sha512(TARBALL).hexdigest()
CHECKSUMS = (
    f"{TARBALL_SHA512}  caddy_{VERSION}_{OS}_{ARCH}.tar.gz\n"
    "0" * 128 + "  LICENSE\n"
)
API_BODY = json.dumps({"tag_name": f"v{VERSION}"}).encode()
UNIT_PATH = "/etc/systemd/system/caddy.service"
CONFIG_PATH = "/etc/caddy/Caddyfile"
STAGED = "/home/caddy/caddy"

#: The exact ``act(Shell)`` keys (the non-``sudo`` render the raw command).
SYSCTL_SHELL = "systemctl --version"
VERSION_SHELL = version_command(CaddyVars())
GETCAP_SHELL = f"getcap {BIN}"
SETCAP_SHELL = f"sudo setcap {CAPABILITY_SPEC} {BIN}"


def spool_for(url: str) -> str:
    """The URL-derived ``/tmp`` spool ``files.unarchive`` stages the tarball to."""
    name = url.rsplit("/", 1)[-1]
    digest = hashlib.sha1(url.encode()).hexdigest()[:16]
    return f"/tmp/reemote-unarchive-{digest}-{name}"


@pytest.fixture
def canned_fetch(monkeypatch):
    """Stub every control-side fetch the body performs.

    ``files.fetch_url`` and the URL branch of ``files.unarchive`` both look
    ``_fetch_url_bytes`` up as a module global at call time. The releases API
    answers with the pinned tag, the checksums file with the sha512 line that
    verifies the canned tarball, and any other URL is the tarball bytes. The
    returned list records which URLs were fetched, in order.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        if url == LATEST_RELEASE_API_URL:
            return API_BODY
        if url == CHECKSUM_URL:
            return CHECKSUMS.encode()
        return TARBALL

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def refresh_seams(host: SimulatedHost) -> None:
    """Re-derive the ``act(Shell)`` probe answers from the simulated state.

    ``systemctl --version`` is fixed; the ``caddy version`` gate (D3) reports the
    installed version once the binary exists and a missing-command record while
    it does not; ``getcap`` reports nothing until a ``setcap`` has run, then the
    capability, so the second pass skips it (D6).
    """
    host.shell_results[SYSCTL_SHELL] = {
        "exit_status": 0,
        "stdout": "systemd 255 (255.4-1ubuntu8)\n+PAM +AUDIT\n",
        "stderr": "",
    }
    if BIN in host.existing_files:
        host.shell_results[VERSION_SHELL] = {
            "exit_status": 0,
            "stdout": f"v{VERSION} h1:abc (build)\n",
            "stderr": "",
        }
    else:
        host.shell_results[VERSION_SHELL] = {
            "exit_status": 127,
            "stdout": "",
            "stderr": "command not found",
        }
    if SETCAP_SHELL in host.ran_shells:
        host.shell_results[GETCAP_SHELL] = {
            "exit_status": 0,
            "stdout": f"{BIN} cap_net_bind_service=ep\n",
            "stderr": "",
        }
    else:
        host.shell_results[GETCAP_SHELL] = {"exit_status": 0, "stdout": "", "stderr": ""}
    host.shell_results[SETCAP_SHELL] = {"exit_status": 0, "stdout": "", "stderr": ""}


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock target-family machine with neither binary nor config.

    Family-agnostic: everything the role needs (``/usr/local/bin``, ``/tmp``,
    ``/etc/systemd/system``, ``/home/caddy``, systemd, ``useradd``) exists
    identically on Ubuntu and RedHat. The tarball member listing is keyed by the
    spool path the URL derives, and names the top-level ``caddy`` the extract
    materialises under ``caddy_home``.
    """
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        "/tmp": {"mode": 1777, "user": "root", "group": "root"},
        "/usr/local/bin": {"mode": 755, "user": "root", "group": "root"},
        "/etc": {"mode": 755, "user": "root", "group": "root"},
        "/etc/systemd": {"mode": 755, "user": "root", "group": "root"},
        "/etc/systemd/system": {"mode": 755, "user": "root", "group": "root"},
        "/etc/ssl": {"mode": 755, "user": "root", "group": "root"},
        "/var": {"mode": 755, "user": "root", "group": "root"},
        "/var/log": {"mode": 755, "user": "root", "group": "root"},
        "/home": {"mode": 755, "user": "root", "group": "root"},
        "/home/caddy": {"mode": 700, "user": "www-data", "group": "www-data"},
    }
    host.existing_files |= set(host.directory_stats)
    host.archive_members = {
        spool_for(TARBALL_URL): ("caddy", "LICENSE", "README.txt"),
    }
    refresh_seams(host)


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host that must be skipped.

    The default pins the version so a plain run resolves no ``latest``. The
    Alpine entry sits outside the role's ``TARGET_FAMILIES`` (OpenRC, not
    systemd).
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ubuntu_host", "apt_package_manager"],
        "roles": {"caddy": {"version": VERSION}},
    }
    entry["roles"]["caddy"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    preview_barriers: bool = False,
) -> Any:
    """Resolve variables, re-bridge the shell/probe seams, and run one wave pass."""
    v = resolve_vars(CaddyVars, "caddy", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]  # the same host object every pass

    for host in hosts.values():
        if host.family in ("Ubuntu", "RedHat"):
            refresh_seams(host)

    deploy = caddy(v)  # a plain factory: called, not awaited
    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=factory,
        dry=dry,
        preview_barriers=preview_barriers,
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> set[str]:
    """Every log entry name for one host."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def changed_names(report: Any, host: str = "ubuntu") -> set[str]:
    """Every *changed* log entry name for one host."""
    return {entry.name for entry in changed_entries(report) if entry.host == host}


# --- the first pass really deploys the role -------------------------------------


async def test_first_pass_installs_and_runs(canned_fetch):
    """The full stream: probes, download pair, account, dirs, config, unit, handlers."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # Pinned version: the checksums file then the tarball it verified -- no API.
    assert canned_fetch == [CHECKSUM_URL, TARBALL_URL]

    # The tarball was spooled, extracted under caddy_home and cleaned.
    assert spool_for(TARBALL_URL) not in host.remote_files
    assert STAGED in host.existing_files

    # The binary landed executable at the configured path (deviation D5).
    assert BIN in host.existing_files
    assert host.file_stats[BIN]["mode"] == 755

    # The service account exists with the configured home (deviation on group).
    assert host.os_users["www-data"]["home"] == "/home/caddy"

    # The three directories were created.
    assert host.directory_stats["/etc/caddy"]["mode"] == 770
    assert host.directory_stats["/etc/ssl/caddy"]["mode"] == 770
    assert host.directory_stats["/var/log/caddy"]["mode"] == 775

    # The default Caddyfile and the rendered unit landed.
    assert host.remote_files[CONFIG_PATH].decode() == CaddyVars().config
    unit = host.remote_files[UNIT_PATH].decode()
    assert "ExecStart=\"/usr/local/bin/caddy\" run --environ" in unit
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in unit
    # systemd 255 -> the >= 230 branch puts StartLimitIntervalSec in [Unit].
    assert "StartLimitIntervalSec=86400" in unit
    assert host.file_stats[UNIT_PATH]["mode"] == 644

    # The service runs and boots; the reload-after-restart left it active.
    assert host.services["caddy.service"] == "active"
    assert "caddy.service" in host.enabled_services

    # The setcap workaround ran (deviation D6).
    assert SETCAP_SHELL in host.ran_shells

    # Both notifying names and both handlers are in the changed set (D8).
    changed = changed_names(report)
    assert {COPY_NAME, CONFIG_NAME, UNIT_NAME} <= changed
    assert {RESTART_HANDLER, RELOAD_HANDLER} <= changed


async def test_off_family_host_is_never_touched(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["web1"]
    assert skipped.remote_files == {}
    assert skipped.existing_files == set()
    assert skipped.os_users == {}
    # The family guard returns before the first yield: not even the arch read.
    assert skipped.ran_shells == []
    assert not any(entry.host == "web1" for entry in report.merged().log)


# --- the RedHat family converges through the same stream --------------------------


async def test_redhat_host_installs_libcap_prerequisite(canned_fetch):
    """A RedHat target runs the same stream with the dnf libcap prerequisite (D7)."""
    inventory = [
        {
            "host": "rhel1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.20",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["dnf_package_manager"],
            "roles": {"caddy": {"version": VERSION}},
        },
    ]
    hosts = {"rhel1": SimulatedHost.from_inventory(inventory[0])}
    seed(hosts["rhel1"])

    first = await run_role(inventory, hosts)
    assert canned_fetch == [CHECKSUM_URL, TARBALL_URL]
    assert BIN in hosts["rhel1"].existing_files
    assert hosts["rhel1"].services["caddy.service"] == "active"
    assert {COPY_NAME, UNIT_NAME, RESTART_HANDLER} <= changed_names(first, "rhel1")

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the second pass is a no-op --------------------------------------------------


async def test_second_pass_changes_nothing(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The probe gate skips the download half entirely: no checksum, no tarball.
    assert canned_fetch == [CHECKSUM_URL, TARBALL_URL]
    # With nothing notified, neither handler exists on the second pass.
    assert RESTART_HANDLER not in entry_names(second)
    assert RELOAD_HANDLER not in entry_names(second)
    # setcap already applied -> the getcap answer now names the capability, so
    # the second pass grants nothing new: setcap ran exactly once across passes.
    assert hosts["ubuntu"].ran_shells.count(SETCAP_SHELL) == 1


# --- version resolution and the update probe (deviations D2..D4) ------------------


async def test_latest_resolves_through_the_releases_api(canned_fetch):
    """An empty version costs one control fetch and resolves the tag."""
    inventory = make_inventory(version="")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    # API first, then the checksums/tarball the resolved version named.
    assert canned_fetch == [LATEST_RELEASE_API_URL, CHECKSUM_URL, TARBALL_URL]
    assert BIN in hosts["ubuntu"].existing_files

    second = await run_role(inventory, hosts)
    # The converged pass re-asks who is latest but the probe skips the download.
    assert canned_fetch == [
        LATEST_RELEASE_API_URL,
        CHECKSUM_URL,
        TARBALL_URL,
        LATEST_RELEASE_API_URL,
    ]
    assert changed_entries(second) == []


async def test_preinstalled_version_skips_the_download_half(canned_fetch):
    """The probe's ``version in stdout`` reading: a current host downloads nothing."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.existing_files.add(BIN)
    host.file_stats[BIN] = {"mode": 755, "user": "root", "group": "root"}

    report = await run_role(inventory, hosts)
    # No checksum fetch, no tarball: the binary already reports the version.
    assert canned_fetch == []
    assert COPY_NAME not in entry_names(report)
    # The unit is new, so the restart handler still fired.
    assert UNIT_NAME in changed_names(report)


async def test_checksum_mismatch_fails_the_deploy(canned_fetch, monkeypatch):
    """The sha512 pin (deviation D4): a wrong digest aborts before staging."""
    fetched: list[str] = []

    def bad_fetch(url: str) -> bytes:
        fetched.append(url)
        if url == CHECKSUM_URL:
            return ("f" * 128 + f"  caddy_{VERSION}_{OS}_{ARCH}.tar.gz\n").encode()
        if url == LATEST_RELEASE_API_URL:
            return API_BODY
        return TARBALL

    monkeypatch.setattr(files_module, "_fetch_url_bytes", bad_fetch)
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    with pytest.raises(ValueError, match="checksum mismatch"):
        await run_role(inventory, hosts)


# --- the config-update gate and the two handlers (deviations D8) ------------------


async def test_config_update_false_preserves_an_existing_caddyfile(canned_fetch):
    """``caddy_config_update: false`` + an existing file -> no config write."""
    inventory = make_inventory(config_update=False)
    hosts = make_hosts(inventory)
    host = hosts['ubuntu']
    host.existing_files.add(CONFIG_PATH)
    host.remote_files[CONFIG_PATH] = b"# operator-managed\n"

    first = await run_role(inventory, hosts)
    # The untouched Caddyfile keeps the operator's content and no config request.
    assert host.remote_files[CONFIG_PATH] == b"# operator-managed\n"
    assert CONFIG_NAME not in entry_names(first)
    # The reload handler is only queued by the config write, so it is absent.
    assert RELOAD_HANDLER not in entry_names(first)
    # The unit is still new, so the restart handler fires regardless.
    assert RESTART_HANDLER in changed_names(first)


async def test_unit_change_notifies_only_the_restart_handler(canned_fetch):
    """A drifted Caddyfile (config changed, unit unchanged) queues reload, not restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)  # everything converged

    # Operator edits the Caddyfile on disk; config_update rewrites it -> reload.
    hosts["ubuntu"].remote_files[CONFIG_PATH] = b"drifted\n"
    second = await run_role(inventory, hosts)
    changed = changed_names(second)
    assert CONFIG_NAME in changed
    assert RELOAD_HANDLER in changed
    # The unit and the binary are unchanged, so no restart.
    assert UNIT_NAME not in changed
    assert COPY_NAME not in changed
    assert RESTART_HANDLER not in changed


async def test_setcap_false_grants_nothing(canned_fetch):
    """``caddy_setcap: false`` drops the prerequisite packages and the act pair (D7)."""
    inventory = make_inventory(setcap=False)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    assert SETCAP_SHELL not in host.ran_shells
    assert GETCAP_SHELL not in host.ran_shells


# --- the dry preview ----------------------------------------------------------------


async def test_dry_preview_mutates_nothing(canned_fetch):
    """``dry=True`` stops at the first barrier (the arch read): no fetch, no write."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    before_dirs = dict(host.directory_stats)

    await run_role(inventory, hosts, dry=True)
    assert canned_fetch == []
    assert host.remote_files == {}
    assert host.file_stats == {}
    assert host.directory_stats == before_dirs
    assert host.os_users == {}
    assert host.services == {}


async def test_full_preview_truncates_on_empty_systemd_version(canned_fetch):
    """Known per-host truncation: the assumed probe's empty stdout stops caddy.

    ``parse_systemd_version`` raises on the empty ``Shell`` stand-in before
    either ``preview=`` control is reached; containment records the truncation
    on this host only and the parser is not weakened.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    before_dirs = dict(host.directory_stats)

    report = await run_role(inventory, hosts, dry=True, preview_barriers=True)

    # No control fetch runs: the truncation happens before both control sites.
    assert canned_fetch == []
    truncated = [r for r in report.records if r.truncated]
    assert [(r.host, r.truncated) for r in truncated] == [
        ("ubuntu", "ValueError: could not parse a systemd version from ''")
    ]
    record = truncated[0]
    assert record.barrier is None and record.planned is None and record.log is None
    assert not any(r.unknown for r in report.records)
    assert not any(
        isinstance(r.barrier, ControlRequest) for r in report.records
    )

    facts = [r for r in report.records if isinstance(r.barrier, FactRequest)]
    assert [(r.outcome, r.assumed, r.estimated, r.unknown) for r in facts] == [
        ("x86_64", False, False, False)
    ]
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert [
        (r.barrier.name, r.assumed, r.estimated, r.outcome) for r in actions
    ] == [
        (
            "Get the systemd version.",
            True,
            False,
            {"exit_status": 0, "stdout": "", "stderr": ""},
        )
    ]
    assert report.merged().log == []
    assert host.remote_files == {}
    assert host.file_stats == {}
    assert host.directory_stats == before_dirs
    assert host.os_users == {}
    assert host.services == {}
    assert host.ran_shells == []
    assert not any(r.host == "web1" for r in report.records)


# --- the pure helpers, unit-tested directly -----------------------------------------


def test_parse_release_tag_strips_the_leading_v():
    assert parse_release_tag('{"tag_name": "v2.8.4"}') == "2.8.4"
    assert parse_release_tag('{"tag_name": "2.8.4"}') == "2.8.4"


@pytest.mark.parametrize("text", ["not json", "[]", '{"name": "x"}', '{"tag_name": ""}'])
def test_parse_release_tag_rejects_unusable_bodies(text):
    with pytest.raises(ValueError):
        parse_release_tag(text)


def test_parse_systemd_version_reads_the_banner():
    assert parse_systemd_version("systemd 255 (255-1)\n+PAM") == 255
    assert parse_systemd_version("systemd 219 (219-78)\n") == 219
    with pytest.raises(ValueError):
        parse_systemd_version("no version here")


def test_parse_checksum_prefixes_the_digest():
    text = "abcd  other.tar.gz\n" + "e" * 128 + f"  caddy_{VERSION}_{OS}_{ARCH}.tar.gz\n"
    assert parse_checksum(text, f"caddy_{VERSION}_{OS}_{ARCH}.tar.gz") == f"sha512:{'e' * 128}"
    with pytest.raises(ValueError):
        parse_checksum(text, "missing")


def test_go_arch_for_matches_vars_main():
    assert go_arch_for("x86_64") == "amd64"
    assert go_arch_for("aarch64") == "arm64"
    assert go_arch_for("armv7l") == "armv7"
    # An unmapped machine is used verbatim, as ``default(...)`` did.
    assert go_arch_for("riscv64") == "riscv64"


def test_render_unit_reproduces_the_template_branches():
    hv = CaddyVars()
    modern = render_unit(hv, 255)
    assert modern.splitlines()[0] == "; Ansible managed"
    assert "[Service]" in modern
    assert "StartLimitIntervalSec=86400" in modern
    assert "StartLimitInterval=" not in modern
    assert "User=www-data" in modern

    legacy = render_unit(hv, 229)
    assert "StartLimitInterval=86400" in legacy
    assert "StartLimitIntervalSec" not in legacy

    # The optional knobs render only when configured.
    assert "LimitNPROC" not in modern
    nproc = render_unit(CaddyVars(systemd_nproc_limit=65536), 255)
    assert "LimitNPROC=65536" in nproc

    env = render_unit(
        CaddyVars(
            environment_variables=(EnvironmentVariable(name="X", value="1"),),
            environment_files=("/etc/default/caddy",),
        ),
        255,
    )
    assert "Environment=X=1" in env
    assert "EnvironmentFile=/etc/default/caddy" in env


# --- variable validation ----------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"packages": ("http_response",)}, "out of scope"),
        ({"bin_dir": "bin"}, "absolute"),
        ({"conf_dir": "etc/caddy"}, "absolute"),
        ({"conf_filename": "a/b"}, "basename"),
        ({"service_name": "sub/caddy.service"}, "basename"),
        ({"os": ""}, "caddy_os"),
        ({"systemd_restart": "sometimes"}, "caddy_systemd_restart"),
        ({"systemd_nproc_limit": -1}, "non-negative"),
        ({"version": "2.0 /x"}, "plain release name"),
        ({"unknown_knob": True}, "unknown_knob"),
    ],
)
def test_vars_reject_invalid_values(kwargs, match):
    with pytest.raises(ValueError, match=match):
        CaddyVars(**kwargs)


def test_vars_accept_the_defaults_main_shape():
    hv = CaddyVars()
    assert hv.version == ""
    assert hv.user == "www-data"
    assert hv.home == "/home/caddy"
    assert hv.bin_dir == "/usr/local/bin"
    assert hv.conf_dir == "/etc/caddy"
    assert hv.setcap is True
    assert hv.config_update is True
    assert hv.systemd_restart == "on-failure"
    assert hv.packages == ()
    assert hv.environment_variables == ()
