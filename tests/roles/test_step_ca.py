# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``step_ca`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
step_ca``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, step_ca(v), host_factory=...)``. The factory is plain
(non-``async``): the three control-side fetches -- the GitHub releases lookup
behind ``version: "latest"`` and the two published ``checksums.txt`` files whose
rows ``install_binaries``' digests derive from (deviation D3) -- ride the same
``files._fetch_url_bytes`` seam the node_exporter tests stub, so the whole stream
answers offline. No ``act``/``fact`` barrier exists: the ``step_ca`` operations
self-probe their own state, so the load-bearing bridge is simply that the
simulated ``StepCaVersion``/``StepCliVersion`` facts start empty (the first pass
installs and the second self-silences) and that ``StepCaInitialized`` reads back
the ``ca.json`` ``initialize_ca`` writes.

The migration's idempotence claim is the load-bearing assertion: after a first
pass that installs the binaries, the account, the password file, the ``STEPPATH``
layout, the ``.step`` link, an initialized CA and a running/enabled unit, the
second pass reports no change anywhere -- ``install_binaries`` self-silences on
the matching version facts, ``initialize_ca`` sees an existing ``ca.json``, and
the checkpoint notifies nobody, so the handler wave simply does not exist. The
version is a plain input, so a converged ``latest`` host still re-asks the
releases API and re-fetches both checksum files (deviation D3).
"""

import hashlib
import json
from typing import Any

import pytest

from reemote import CheckpointRequest, ControlRequest, run_waves
from reemote.modules.files import files as files_module
from reemote.roles import StepCaVars, step_ca
from reemote.roles.step_ca import (
    CA_RELEASE_API_URL,
    DIRS_NAME,
    INIT_NAME,
    INSTALL_NAME,
    LINK_NAME,
    PASSWORD_NAME,
    PREREQ_NAME,
    SERVICE_NAME,
    TARGET_FAMILIES,
    UNIT_PATH,
    USER_NAME,
    ca_archive_name,
    ca_checksums_url,
    cli_archive_name,
    cli_checksums_url,
    parse_checksums,
    parse_release_tag,
)
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

VERSION = "0.28.2"
ARCH = "amd64"
CA_NAME = "Reemote Lab CA"
ROOT_PASSWORD = "s3cr3t-passphrase"

#: The handler's log entry name, as ``service_handler`` labels it (D11).
HANDLER_NAME = "Restart step-ca (handler)"


def checksum_body(filename: str) -> bytes:
    """A ``sha256sum``-style ``checksums.txt`` body for one archive ``filename``.

    The digest is arbitrary but well-formed (64 hex); the role only parses the
    row, and the simulation verifies no real archive bytes.
    """
    digest = hashlib.sha256(filename.encode()).hexdigest()
    return f"{digest}  {filename}\n".encode()


@pytest.fixture
def canned_fetch(monkeypatch):
    """Stub every control-side fetch the body performs, recording the order.

    The releases API answers the pinned tag; each ``checksums.txt`` URL returns a
    row for the archive of that repository, keyed off the ``cli``/``certificates``
    path segment. An unexpected URL is a hard test failure.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        if url == CA_RELEASE_API_URL:
            return json.dumps({"tag_name": f"v{VERSION}"}).encode()
        if "/cli/releases/" in url:
            return checksum_body(cli_archive_name(VERSION, ARCH))
        if "/certificates/releases/" in url:
            return checksum_body(ca_archive_name(VERSION, ARCH))
        raise AssertionError(f"unexpected control fetch: {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host the role skips.

    The role variables ride the entry's ``roles`` mapping under ``"step_ca"``,
    written with the model's bare field names; ``ca_name``/``root_password`` are
    required, and pinning ``version`` avoids a ``latest`` lookup in the default
    inventory. The Alpine entry sits outside ``TARGET_FAMILIES`` (OpenRC, no
    systemd for ``configure_service``).
    """
    entry: dict[str, Any] = {
        "host": "ca01",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ca_host", "apt_package_manager"],
        "roles": {
            "step_ca": {
                "ca_name": CA_NAME,
                "root_password": ROOT_PASSWORD,
                "version": VERSION,
                "arch": ARCH,
            },
        },
    }
    entry["roles"]["step_ca"].update(overrides)
    return [
        entry,
        {
            "host": "legacy-db",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            # resolve_vars validates every entry, and ca_name/root_password are
            # required (fail-fast), so the off-target host carries them too --
            # the family guard simply returns before its first yield at run time.
            "roles": {
                "step_ca": {
                    "ca_name": CA_NAME,
                    "root_password": ROOT_PASSWORD,
                    "version": VERSION,
                },
            },
        },
    ]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    A target-family machine needs no special seed: the ``step_ca`` operations
    self-probe, the empty ``step_versions`` projects the absent-binary reading the
    first pass installs against, and ``/usr/local/bin`` is a stock path on every
    Ubuntu and RedHat image.
    """
    return {entry["host"]: SimulatedHost.from_inventory(entry) for entry in inventory}


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    preview_barriers: bool = False,
) -> Any:
    """Resolve variables and run one wave pass against the persistent hosts."""
    v = resolve_vars(StepCaVars, "step_ca", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    deploy = step_ca(v)  # a plain factory: called, not awaited
    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=factory,
        dry=dry,
        preview_barriers=preview_barriers,
    )
    return report


def changed_names(report: Any, host: str = "ca01") -> list[str]:
    """Every changed log entry name for one host, in stream order."""
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == host and entry.changed
    ]


def entry_names(report: Any, host: str = "ca01") -> set[str]:
    """Every log entry name for one host."""
    return {entry.name for entry in report.merged().log if entry.host == host}


# --- the first pass really deploys the role -------------------------------------


async def test_first_pass_installs_and_runs(canned_fetch):
    """The full stream: prereqs, account, binaries, password, dirs, link, init, unit, handler."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ca01"]

    # A pinned version fetches only the two checksum files -- no releases API call.
    assert canned_fetch == [ca_checksums_url(VERSION), cli_checksums_url(VERSION)]

    # The binaries are recorded at the pinned version.
    assert host.step_versions["step"] == VERSION
    assert host.step_versions["step-ca"] == VERSION

    # The account exists, shell-locked.
    assert host.os_users["step"]["shell"] == "/usr/sbin/nologin"

    # The password file is written 0400 owned by the service account.
    password_file = "/etc/step-ca/secrets/password.txt"
    assert host.remote_files[password_file] == ROOT_PASSWORD.encode()
    assert host.file_stats[password_file]["mode"] in (400, "400", "0400")

    # The CA initialized: ca.json exists, and the service is up and enabled.
    assert "/etc/step-ca/config/ca.json" in host.remote_files
    unit = host.remote_files[UNIT_PATH].decode()
    assert "Smallstep Certificate Authority" in unit
    assert host.services["step-ca.service"] == "active"
    assert "step-ca.service" in host.enabled_services

    assert changed_names(report) == [
        PREREQ_NAME,
        USER_NAME,
        INSTALL_NAME,
        PASSWORD_NAME,
        DIRS_NAME,
        LINK_NAME,
        INIT_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]


async def test_off_family_host_is_never_touched(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert "Alpine" not in TARGET_FAMILIES
    skipped = hosts["legacy-db"]
    assert skipped.remote_files == {}
    assert skipped.os_users == {}
    assert skipped.step_versions == {}
    # The family guard returns before the first yield: no request, no barrier.
    assert not any(entry.host == "legacy-db" for entry in report.merged().log)
    # The Alpine host runs no generator, so it fetches no checksum files.
    assert canned_fetch == [ca_checksums_url(VERSION), cli_checksums_url(VERSION)]


# --- the RedHat family converges through the identical stream -------------------


async def test_redhat_host_deploys_the_same_stream(canned_fetch):
    """A one-host RedHat inventory deploys the same request shape as Ubuntu."""
    inventory = [
        {
            "host": "rhel1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.20",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["dnf_package_manager"],
            "roles": {
                "step_ca": {
                    "ca_name": CA_NAME,
                    "root_password": ROOT_PASSWORD,
                    "version": VERSION,
                    "arch": ARCH,
                },
            },
        },
    ]
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    host = hosts["rhel1"]

    assert host.step_versions["step-ca"] == VERSION
    assert host.services["step-ca.service"] == "active"
    assert "step-ca.service" in host.enabled_services
    assert changed_names(first, host="rhel1") == [
        PREREQ_NAME,
        USER_NAME,
        INSTALL_NAME,
        PASSWORD_NAME,
        DIRS_NAME,
        LINK_NAME,
        INIT_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]

    second = await run_role(inventory, hosts)
    assert changed_names(second, host="rhel1") == []


# --- the second pass is a no-op --------------------------------------------------


async def test_second_pass_changes_nothing(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_names(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_names(second) == []
    # The version is a plain input, so both checksum files are re-fetched.
    assert canned_fetch == [
        ca_checksums_url(VERSION),
        cli_checksums_url(VERSION),
        ca_checksums_url(VERSION),
        cli_checksums_url(VERSION),
    ]
    # install_binaries self-silenced, so nothing notified and no handler wave.
    assert HANDLER_NAME not in entry_names(second)


# --- ``latest`` and the control barrier (deviations D2, D3) -----------------------


async def test_latest_resolves_through_the_releases_api(canned_fetch):
    """The default version costs an extra control fetch and one wave position."""
    inventory = make_inventory(version="latest")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    # API first, then the two checksum files whose URLs the resolved tag built.
    assert canned_fetch == [
        CA_RELEASE_API_URL,
        ca_checksums_url(VERSION),
        cli_checksums_url(VERSION),
    ]
    assert hosts["ca01"].step_versions["step-ca"] == VERSION

    second = await run_role(inventory, hosts)
    # A converged pass still re-asks the API who is latest (a version is an
    # input, never remembered state -- D3), but install_binaries then self-
    # silences: no changes, no handler.
    assert canned_fetch == [
        CA_RELEASE_API_URL,
        ca_checksums_url(VERSION),
        cli_checksums_url(VERSION),
        CA_RELEASE_API_URL,
        ca_checksums_url(VERSION),
        cli_checksums_url(VERSION),
    ]
    assert changed_names(second) == []


# --- the dry preview ----------------------------------------------------------------


async def test_dry_preview_mutates_nothing(canned_fetch):
    """``dry=True`` parks at the first ``control`` barrier: no fetch, no write."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ca01"]

    await run_role(inventory, hosts, dry=True)
    assert canned_fetch == []
    assert host.remote_files == {}
    assert host.os_users == {}
    assert host.step_versions == {}
    assert host.services == {}


async def test_full_preview_uses_json_and_checksum_stand_ins(canned_fetch):
    """Audit group 2/3: the JSON tag and both derived checksum rows parse."""
    inventory = make_inventory(version="latest")
    hosts = make_hosts(inventory)
    host = hosts["ca01"]

    report = await run_role(inventory, hosts, dry=True, preview_barriers=True)

    assert canned_fetch == []
    assert not any(r.truncated for r in report.records)
    assert not any(r.unknown for r in report.records)
    assert report.merged().log == []
    assert host.remote_files == {}
    assert host.os_users == {}
    assert host.step_versions == {}
    assert host.services == {}
    assert host.ran_shells == []

    controls = [
        r for r in report.records if isinstance(r.barrier, ControlRequest)
    ]
    assert [(r.wave, r.assumed, r.estimated, r.outcome) for r in controls] == [
        (0, True, False, '{"tag_name": "v1.0.0"}'),
        (
            1,
            True,
            True,
            f"{'0' * 64}  {ca_archive_name('1.0.0', ARCH)}\n",
        ),
        (
            2,
            True,
            True,
            f"{'0' * 64}  {cli_archive_name('1.0.0', ARCH)}\n",
        ),
    ]
    planned = [
        (r.planned.request.name, r.estimated)
        for r in report.records
        if r.planned is not None
    ]
    assert planned == [
        (PREREQ_NAME, False),
        (USER_NAME, False),
        (INSTALL_NAME, True),
        (PASSWORD_NAME, True),
        (DIRS_NAME, True),
        (LINK_NAME, True),
        (INIT_NAME, True),
        (SERVICE_NAME, True),
        (HANDLER_NAME, True),
    ]
    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 1
    assert checkpoints[0].assumed is True
    assert checkpoints[0].estimated is True
    # The Alpine host never enters the stream.
    assert not any(r.host == "legacy-db" for r in report.records)


# --- the pure helpers, unit-tested directly ---------------------------------------


def test_parse_release_tag_strips_the_leading_v():
    assert parse_release_tag('{"tag_name": "v0.28.2"}') == "0.28.2"
    assert parse_release_tag('{"tag_name": "0.28.2"}') == "0.28.2"


def test_parse_release_tag_keeps_rc_tags_verbatim():
    assert parse_release_tag('{"tag_name": "2.0.0-rc.1"}') == "2.0.0-rc.1"


@pytest.mark.parametrize(
    "text",
    ["not json at all", "[]", '{"name": "x"}', '{"tag_name": ""}'],
)
def test_parse_release_tag_rejects_unusable_bodies(text):
    with pytest.raises(ValueError):
        parse_release_tag(text)


def test_parse_checksums_reads_a_sha256sum_row():
    digest = "a" * 64
    assert parse_checksums(f"{digest}  step_linux_0.28.2_amd64.tar.gz\n", "step_linux_0.28.2_amd64.tar.gz") == digest
    # A binary-mode leading ``*`` and a relative ``./`` name the same file.
    assert parse_checksums(f"{digest} *./step-ca_linux_0.28.2_amd64.tar.gz\n", "step-ca_linux_0.28.2_amd64.tar.gz") == digest


def test_parse_checksums_rejects_missing_or_malformed_rows():
    with pytest.raises(ValueError):
        parse_checksums("ffff  other_file.tar.gz\n", "step_linux_0.28.2_amd64.tar.gz")
    with pytest.raises(ValueError):
        parse_checksums("notahex  step_linux_0.28.2_amd64.tar.gz\n", "step_linux_0.28.2_amd64.tar.gz")


# --- variable validation ----------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"ca_name": ""}, "step_ca_name"),
        ({"root_password": ""}, "step_ca_root_password"),
        ({"version": ""}, "step_ca_version"),
        ({"version": "v1/../x"}, "plain release name"),
        ({"arch": ""}, "step_ca_arch"),
        ({"arch": "amd 64"}, "plain architecture name"),
        ({"path": "etc/step-ca"}, "absolute path"),
        ({"bin_dir": "usr/local/bin"}, "absolute path"),
        ({"dns_names": ("",)}, "at least one non-empty"),
        ({"address": ""}, "non-empty address"),
        ({"provisioner_name": ""}, "non-empty name"),
        ({"deployment_type": "hybrid"}, "deployment_type"),
        ({"unknown_knob": True}, "unknown_knob"),
    ],
)
def test_vars_reject_invalid_values(kwargs, match):
    base = {"ca_name": CA_NAME, "root_password": ROOT_PASSWORD}
    base.update(kwargs)
    with pytest.raises(ValueError, match=match):
        StepCaVars(**base)


def test_vars_accept_the_defaults_main_shape():
    hv = StepCaVars(ca_name=CA_NAME, root_password=ROOT_PASSWORD)
    assert hv.version == "latest"
    assert hv.arch == "amd64"
    assert hv.user == "step"
    assert hv.path == "/etc/step-ca"
    assert hv.bin_dir == "/usr/local/bin"
    assert hv.dns_names == ("localhost",)
    assert hv.address == ":443"
    assert hv.provisioner_name == "admin"
    assert hv.deployment_type == "standalone"
    assert hv.running is True
    assert hv.enabled is True
    assert hv.bind_capability is False
