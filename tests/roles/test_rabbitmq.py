# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``rabbitmq`` role (§17.5, §18.11).

The role is library code, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, rabbitmq(v), host_factory=...)`` with the *same* host
objects every pass, which is what makes the second pass a convergence test.

The stream shape is read straight out of ``report.records``: on Ubuntu the
only barrier is ``fact(LinuxDistribution)`` -- the role has no ``checkpoint``
because upstream's one handler is never notified (D8) -- and every setup and
service request shares the closing wave. On RedHat a second barrier, the
``control(files.fetch_url)`` key read, closes the ``erlang`` wave at the
``rpm_key`` task the fetch feeds, and the import, the staging download, the
``dnf.rpm`` and the service ride after it.

Four simulation bridges are needed, and all are simulation limits, not
library bugs. The two fetch seams are separate symbols (namespaces never
import each other's helpers): the ``apt_key_fetch`` fixture patches
``apt._fetch_url_bytes`` for the two ``signed_by`` keyring fetches, and
``files_fetch`` patches ``files._fetch_url_bytes`` for the RedHat key fetch
and the ``.rpm`` download, recording every URL. ``rpm_files`` seeds the
staged ``.rpm``'s name/version metadata -- the simulated ``files.download``
stores bytes, not rpm headers, so the seam stands in for ``rpm -qp`` reading
the downloaded file. And ``bridge_keyid`` rewrites the stub entry the
simulated ``rpm --import`` records (its keyid is content-hash-derived, no
OpenPGP parsing) to the role's pinned short id, which is exactly what the
real rpm keyring would hold -- so the second pass converges on the
``RpmGpgKeys`` gate the way a live host does.

The apt stores (``apt_packages``), the deb822 state (``apt_sources``,
``remote_files``) and the service runtime state are maintained by the
simulation's own mutators across passes -- no bridge for those; that is what
makes Ubuntu's second pass change nothing but the stateless ``apt.update``
(upstream's ``apt: update_cache=true`` without ``cache_valid_time`` reports
changed on every run too, faithfully).
"""

from typing import Any

import pytest

import reemote.modules.apt.apt as apt_module
import reemote.modules.files.files as files_module
from reemote import run_waves
from reemote.roles import RabbitmqVars, rabbitmq
from reemote.roles.rabbitmq import (
    DEFAULT_APT_GPG_URL,
    DEFAULT_RPM_GPG_URL,
    MAN_PATH,
    PIN_PATH,
    RABBITMQ_KEY_ID,
    RabbitmqPlan,
    apt_pin_content,
    distribution_release,
    man_directory_gate,
    parse_version,
    rabbitmq_plan,
    rpm_identity,
)
from reemote.rolevars import resolve_vars
from reemote.stages import CheckpointRequest, ControlRequest, FactRequest
from tests.simulated_host import SimulatedHost

RPM_URL = (
    "https://github.com/rabbitmq/rabbitmq-server/releases/download"
    "/v3.12.2/rabbitmq-server-3.12.2-1.el8.noarch.rpm"
)
RPM_SPOOL = "/tmp/rabbitmq-server-3.12.2-1.el8.noarch.rpm"
RPM_INFO = {"name": "rabbitmq-server", "version": "3.12.2-1.el8"}
ERLANG_SOURCES = "/etc/apt/sources.list.d/erlang.sources"
RABBITMQ_SOURCES = "/etc/apt/sources.list.d/rabbitmq.sources"
ERLANG_KEYRING = "/etc/apt/keyrings/erlang.asc"
RABBITMQ_KEYRING = "/etc/apt/keyrings/rabbitmq.asc"

ARMORED_KEY = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nfake vendor key\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)
# Non-UTF-8 body: ``files.download`` rides the binary (sha1) install path for
# it, as the real GitHub release .rpm does.
FAKE_RPM = b"\xed\xab\xee\xderabbitmq-server fake rpm bytes\x00\xff"

MAN = "Ensure 'man' directory exists."
ERLANG_REPO = "Add Erlang repository"
RABBITMQ_REPO = "Add RabbitMQ repository"
PIN = "Setup Erlang version pin"
UPDATE = "Update apt cache."
ERLANG = "Ensure erlang is installed."
RABBITMQ = "Ensure RabbitMQ is installed."
KEYS = "Add GPG keys."
DOWNLOAD = "Download RabbitMQ package."
SERVICE = "Ensure rabbitmq is started and enabled (if configured)."

UBUNTU_NAMES = (MAN, ERLANG_REPO, RABBITMQ_REPO, PIN, UPDATE, ERLANG, RABBITMQ, SERVICE)
REDHAT_NAMES = (ERLANG, KEYS, DOWNLOAD, RABBITMQ, SERVICE)

UBUNTU_2404 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": "24",
    "minor": "04",
    "release_meta": {
        "ID": "ubuntu",
        "VERSION_ID": "24.04",
        "VERSION_CODENAME": "noble",
    },
}

ROCKY_9 = {
    "name": "Rocky",
    "family": "RedHat",
    "major": 9,
    "minor": None,
    "release_meta": {},
}

EXPECTED_ERLANG_SOURCES = (
    "Types: deb\n"
    "URIs: https://deb1.rabbitmq.com/rabbitmq-erlang/ubuntu/noble\n"
    "Suites: noble\n"
    "Components: main\n"
    "Signed-By: /etc/apt/keyrings/erlang.asc\n"
)
EXPECTED_RABBITMQ_SOURCES = (
    "Types: deb\n"
    "URIs: https://deb1.rabbitmq.com/rabbitmq-server/ubuntu/noble\n"
    "Suites: noble\n"
    "Components: main\n"
    "Signed-By: /etc/apt/keyrings/rabbitmq.asc\n"
)
EXPECTED_PIN = (
    "# https://www.rabbitmq.com/docs/which-erlang\n"
    "Package: erlang*\n"
    "Pin: version 1:25.3.2.18-1\n"
    "Pin-Priority: 1001\n"
)


# --- fixtures: the fetch seams --------------------------------------------------


@pytest.fixture
def apt_key_fetch(monkeypatch) -> list[str]:
    """Make the two ``signed_by`` URL keyring fetches offline and observable.

    ``apt.sources_file`` fetches through the apt namespace's own
    ``_fetch_url_bytes`` seam (not ``files``'); records every URL asked for.
    """
    fetched: list[str] = []

    def fake(url: str) -> bytes:
        fetched.append(url)
        return ARMORED_KEY.encode("utf-8")

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake)
    return fetched


@pytest.fixture
def files_fetch(monkeypatch) -> list[str]:
    """Make the RedHat control-side pair offline and observable.

    Both the ``control(files.fetch_url)`` barrier and ``files.download`` look
    ``_fetch_url_bytes`` up on the files namespace at call time; the stub
    serves the armored vendor key and the binary ``.rpm`` body and records
    every URL, so fetch order (key before rpm) is asserted.
    """
    fetched: list[str] = []

    def fake(url: str) -> bytes:
        fetched.append(url)
        if url == DEFAULT_RPM_GPG_URL:
            return ARMORED_KEY.encode("utf-8")
        if url == RPM_URL:
            return FAKE_RPM
        raise AssertionError(f"unexpected fetch URL: {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake)
    return fetched


# --- inventory / seeding helpers -------------------------------------------------


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host the guard skips.

    The role variables ride the entry's ``roles`` mapping under ``"rabbitmq"``,
    written with the model's bare field names, which is what
    ``resolve_vars(RabbitmqVars, "rabbitmq", inventory)`` binds.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "group": "ubuntu",
        "tags": ["ubuntu_host", "apt_package_manager"],
        "roles": {"rabbitmq": {}},
    }
    entry["roles"]["rabbitmq"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "group": "alpine",
        },
    ]


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Rocky target, one Alpine host the guard skips."""
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "group": "redhat",
        "tags": ["redhat_host", "dnf_package_manager"],
        "roles": {"rabbitmq": {}},
    }
    entry["roles"]["rabbitmq"].update(overrides)
    return [entry, dict(make_inventory()[1])]


def seed_ubuntu(host: SimulatedHost, *, major: str = "24") -> None:
    """Pre-state: a stock Ubuntu machine with nothing RabbitMQ-related present."""
    host.linux_distribution = {**UBUNTU_2404, "major": major}
    host.apt_packages = {}
    host.apt_update_stamp = None
    host.services = {}
    host.enabled_services = set()
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}


def seed_redhat(
    host: SimulatedHost,
    *,
    installed: bool = False,
    key_imported: bool = False,
    staged: bool = True,
) -> None:
    """Pre-state: a stock Rocky machine, optionally already managed.

    ``installed`` marks erlang and the pinned rabbitmq-server as installed;
    ``key_imported`` seeds the *real* short keyid (the bridge a live rpm
    database would carry); ``staged`` seeds the ``rpm_files`` metadata for the
    download's target path (the simulated ``files.download`` stores bytes,
    never rpm headers, so the seam stands in for ``rpm -qp`` reading it).
    """
    host.linux_distribution = dict(ROCKY_9)
    host.packages = {"hostname": [""]}
    host.rpm_packages = {}
    host.rpm_gpg_keys = []
    host.rpm_files = {RPM_SPOOL: dict(RPM_INFO)} if staged else {}
    host.services = {}
    host.enabled_services = set()
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    if installed:
        host.packages["erlang"] = [""]
        host.rpm_packages["rabbitmq-server"] = RPM_INFO["version"]
        host.packages["rabbitmq-server"] = [RPM_INFO["version"]]
        host.services["rabbitmq-server.service"] = "active"
        host.enabled_services = {"rabbitmq-server.service"}
        if staged:
            host.remote_files[RPM_SPOOL] = FAKE_RPM
            host.existing_files.add(RPM_SPOOL)
            host.file_stats[RPM_SPOOL] = {"mode": 644, "size": len(FAKE_RPM)}
    if key_imported:
        host.rpm_gpg_keys.append(
            {
                "keyid": RABBITMQ_KEY_ID,
                "release": "6026dfca",
                "summary": "rabbitmq.com release signing key public key",
            }
        )


def make_hosts(inventory: list[dict[str, Any]], **seed_kwargs: Any) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed_ubuntu(host)
        elif entry.get("family") == "RedHat":
            seed_redhat(host, **seed_kwargs)
        hosts[host.name] = host
    return hosts


def bridge_keyid(host: SimulatedHost) -> None:
    """Rewrite the simulated import's hash-derived stub keyid to the pinned id.

    The simulation models no OpenPGP parsing; a real ``rpm --import`` of the
    vendor key records ``6026dfca``, and the next pass's ``RpmGpgKeys`` gate
    reads that. The bridge is what makes pass two converge like a live host.
    """
    host.rpm_gpg_keys[:] = [
        {**entry, "keyid": RABBITMQ_KEY_ID} for entry in host.rpm_gpg_keys
    ]


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(RabbitmqVars, "rabbitmq", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, rabbitmq(v), host_factory=factory, dry=dry
    )
    return report


def changed_names(report: Any, host: str) -> list[str]:
    """The changed entry names for one host, in log order."""
    return [
        entry.name
        for entry in report.merged().log
        if entry.host == host and entry.changed
    ]


def entry_named(report: Any, name: str, host: str) -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barrier_kinds(report: Any, host: str) -> list[tuple[int, str]]:
    """One host's ordered ``(wave, barrier type)`` list."""
    return [
        (record.wave, type(record.barrier).__name__)
        for record in host_records(report, host)
        if record.barrier is not None
    ]


# --- the Ubuntu arm --------------------------------------------------------------


async def test_first_pass_installs_rabbitmq(apt_key_fetch, files_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # Task order straight out of setup-Debian.yml + main.yml, all changed.
    assert changed_names(report, "ubuntu") == list(UBUNTU_NAMES)

    # The two deb822 sources files carry the derived URLs and the codename,
    # each Signed-By its own repo-named keyring (D4).
    assert host.remote_files[ERLANG_SOURCES].decode() == EXPECTED_ERLANG_SOURCES
    assert host.remote_files[RABBITMQ_SOURCES].decode() == EXPECTED_RABBITMQ_SOURCES
    assert host.remote_files[ERLANG_KEYRING].decode() == ARMORED_KEY
    assert host.remote_files[RABBITMQ_KEYRING].decode() == ARMORED_KEY
    assert apt_key_fetch == [DEFAULT_APT_GPG_URL, DEFAULT_APT_GPG_URL]

    # The pin file is the 3.12.2 branch of the template (legacy Erlang).
    assert host.remote_files[PIN_PATH].decode() == EXPECTED_PIN

    # Packages: the bare erlang name and the pinned rabbitmq revision.
    assert host.apt_packages["erlang"] == [""]
    assert host.apt_packages["rabbitmq-server"] == ["3.12.2-1"]

    # The service is up and enabled; the whole run used no files-side fetch.
    assert host.services["rabbitmq-server.service"] == "active"
    assert "rabbitmq-server.service" in host.enabled_services
    assert files_fetch == []


async def test_ubuntu_shape_is_one_fact_barrier_and_one_request_wave(apt_key_fetch, files_fetch):
    """The role has no checkpoint: upstream's handler is never notified (D8)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    records = host_records(report, "ubuntu")
    barriers = [r.barrier for r in records if r.barrier is not None]
    assert len(barriers) == 1
    assert isinstance(barriers[0], FactRequest)
    assert barriers[0].fact_cls.__name__ == "LinuxDistribution"
    assert not any(isinstance(b, (CheckpointRequest, ControlRequest)) for b in barriers)
    # Every request shares the single closing wave after the fact barrier.
    request_waves = {r.wave for r in records if r.barrier is None}
    assert request_waves == {1}


async def test_second_pass_only_refreshes_the_cache(apt_key_fetch, files_fetch):
    """Everything converges through the simulation's own stores except the
    stateless ``apt.update`` -- faithful to upstream's ``update_cache=true``
    task, which also reported changed on every run."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_names(first, "ubuntu") == list(UBUNTU_NAMES)

    second = await run_role(inventory, hosts)
    assert changed_names(second, "ubuntu") == [UPDATE]


async def test_ubuntu_1604_skips_the_man_directory(apt_key_fetch, files_fetch):
    """``when: distribution_major_version | int >= 18`` excludes Xenial."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].linux_distribution = {**UBUNTU_2404, "major": "16"}
    report = await run_role(inventory, hosts)

    assert MAN not in {e.name for e in report.merged().log if e.host == "ubuntu"}
    # The gate skips the /usr/share/man/man1 directory; the only directory the
    # run creates is the pin file's parent, via files.install itself.
    assert MAN_PATH not in hosts["ubuntu"].directory_stats


async def test_repo_url_override_wins(apt_key_fetch, files_fetch):
    """An explicit ``apt_repository``/``erlang_apt_repository`` replaces the
    fact-derived URL (D2), keyring and suites untouched."""
    inventory = make_inventory(
        apt_repository="https://mirror.example/rabbitmq-server/ubuntu/noble",
        erlang_apt_repository="https://mirror.example/rabbitmq-erlang/ubuntu/noble",
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert "mirror.example/rabbitmq-erlang" in host.remote_files[ERLANG_SOURCES].decode()
    assert "mirror.example/rabbitmq-server" in host.remote_files[RABBITMQ_SOURCES].decode()


async def test_version_override_moves_the_pin_boundary(apt_key_fetch, files_fetch):
    """A version at or past 3.12.10 pins the modern Erlang (D3) and re-derives
    the apt spec; 3.12.2 -> 3.13 is *not* lexicographic."""
    inventory = make_inventory(version="3.13.0")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert "Pin: version 1:26.2.5.9-1" in host.remote_files[PIN_PATH].decode()
    assert host.apt_packages["rabbitmq-server"] == ["3.13.0-1"]


async def test_stopped_state_and_disabled_service(apt_key_fetch, files_fetch):
    """``state: stopped``/``enabled: false`` ride the systemd axes (D7)."""
    inventory = make_inventory(state="stopped", enabled=False)
    hosts = make_hosts(inventory)
    hosts["ubuntu"].services = {"rabbitmq-server.service": "active"}
    hosts["ubuntu"].enabled_services = {"rabbitmq-server.service"}
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert entry_named(report, SERVICE, "ubuntu").changed
    assert host.services["rabbitmq-server.service"] == "inactive"
    assert "rabbitmq-server.service" not in host.enabled_services


# --- the RedHat arm ---------------------------------------------------------------


async def test_redhat_first_pass_installs_the_rpm(files_fetch, apt_key_fetch):
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert changed_names(report, "rocky") == list(REDHAT_NAMES)
    # Key fetched before the rpm, both through the files seam (D5/D6).
    assert files_fetch == [DEFAULT_RPM_GPG_URL, RPM_URL]
    assert apt_key_fetch == []
    # The import recorded a stub keyring entry; the install landed the pinned
    # VERSION-RELEASE in the rpm database, and the download staged the body.
    assert host.rpm_gpg_keys
    assert host.rpm_packages["rabbitmq-server"] == RPM_INFO["version"]
    assert host.remote_files[RPM_SPOOL] == FAKE_RPM
    # No Debian-arm artifacts leaked onto RedHat.
    assert PIN_PATH not in host.remote_files
    assert host.services["rabbitmq-server.service"] == "active"


async def test_redhat_shape_control_parks_after_erlang(files_fetch, apt_key_fetch):
    """The control barrier closes the erlang wave at the rpm_key task it feeds."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barrier_kinds(report, "rocky") == [
        (0, "FactRequest"),
        (1, "ControlRequest"),
    ]
    erlang_wave = next(
        r.wave for r in host_records(report, "rocky") if r.log is not None and r.log.name == ERLANG
    )
    key_wave = next(
        r.wave
        for r in host_records(report, "rocky")
        if r.log is not None and r.log.name == KEYS
    )
    assert erlang_wave == 1  # closed by the control barrier
    assert key_wave == 2  # import, download, rpm install and service follow


async def test_redhat_second_pass_is_quiet(files_fetch, apt_key_fetch):
    """With the keyid bridge in place, every step converges -- the import on
    RpmGpgKeys, the download on content, the install on the rpm database."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_names(first, "rocky") == list(REDHAT_NAMES)
    bridge_keyid(hosts["rocky"])

    second = await run_role(inventory, hosts)
    assert changed_names(second, "rocky") == []
    # The key fetch still ran -- rpm_key downloaded the key before consulting
    # the keyring too (D5); only the import is gated.
    assert files_fetch == [DEFAULT_RPM_GPG_URL, RPM_URL] * 2


async def test_redhat_converged_host_changes_nothing(files_fetch, apt_key_fetch):
    """A fully managed Rocky: no change on any request of either wave."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, installed=True, key_imported=True)
    report = await run_role(inventory, hosts)

    assert changed_names(report, "rocky") == []
    assert [e.name for e in report.merged().log if e.host == "rocky"] == list(REDHAT_NAMES)


async def test_redhat_hint_converges_without_the_staged_rpm(files_fetch, apt_key_fetch):
    """The staged file answers nothing (``/tmp`` cleaned), but the rpm
    database does: the ``package=``/``version=`` hint carries convergence
    (D6, issue #55)."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, installed=True, key_imported=True, staged=False)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    install_entry = entry_named(report, RABBITMQ, "rocky")
    assert not install_entry.changed
    assert install_entry.reason == (
        f"rpm rabbitmq-server is installed (staged file {RPM_SPOOL} absent)"
    )
    # The download re-stages the artifact (the file is gone), but the package
    # install is the no-op the hint guarantees.
    assert entry_named(report, DOWNLOAD, "rocky").changed
    assert host.remote_files[RPM_SPOOL] == FAKE_RPM


async def test_declared_family_mismatch_raises(files_fetch, apt_key_fetch):
    """A declared-RedHat host whose gathered distribution is Debian aborts
    before a single request (D1)."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    hosts["rocky"].linux_distribution = {
        "name": "Ubuntu",
        "family": "Debian",
        "major": 24,
        "minor": 4,
        "release_meta": {},
    }

    with pytest.raises(ValueError, match="declared RedHat family"):
        await run_role(inventory, hosts)

    assert files_fetch == []
    assert hosts["rocky"].remote_files == {}


# --- the guard and the preview -----------------------------------------------------


async def test_offtarget_host_emits_nothing(apt_key_fetch, files_fetch):
    """The Alpine host is outside the role's families: no requests, no
    barriers, no log lines -- and nothing fetched."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert hosts["web1"].remote_files == {}


async def test_dry_preview_parks_at_the_first_barrier(apt_key_fetch, files_fetch):
    """``dry`` stops at the role's first item, the ``LinuxDistribution`` fact:
    nothing is fetched and nothing is applied (§6.3)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert apt_key_fetch == []
    assert report.merged().log == []
    assert hosts["ubuntu"].remote_files == {}
    assert hosts["ubuntu"].apt_packages == {}


# --- the pure half, unit-tested directly ---------------------------------------------


def test_defaults_match_defaults_main_yml():
    hv = RabbitmqVars()
    assert hv.daemon == "rabbitmq-server"
    assert hv.state == "started"
    assert hv.enabled is True
    assert hv.version == "3.12.2"
    assert hv.rpm_gpg_url == DEFAULT_RPM_GPG_URL
    assert hv.apt_gpg_url == DEFAULT_APT_GPG_URL


def test_version_validator_rejects_non_numeric():
    with pytest.raises(ValueError, match="dotted digits"):
        RabbitmqVars(version="3.12.x")
    with pytest.raises(ValueError, match="dotted digits"):
        RabbitmqVars(version="3")


def test_parse_version_pads_like_ansible():
    assert parse_version("3.12") == (3, 12)
    assert parse_version("3.12.2") == (3, 12, 2)
    assert parse_version("3.12.2") < (3, 12, 10)  # the D5/D3 int compare
    assert "1:25.3.2.18-1" in apt_pin_content("3.12.2")
    assert "1:26.2.5.9-1" in apt_pin_content("3.12.10")
    assert "1:26.2.5.9-1" in apt_pin_content("3.13")


def test_rpm_identity_parses_name_version_release():
    assert rpm_identity("rabbitmq-server-3.12.2-1.el8.noarch.rpm") == (
        "rabbitmq-server",
        "3.12.2-1.el8",
    )
    with pytest.raises(ValueError, match="NAME-VERSION-RELEASE"):
        rpm_identity("weird.rpm")


def test_distribution_release_requires_codename():
    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        distribution_release({"name": "Ubuntu", "release_meta": {}})
    assert distribution_release(UBUNTU_2404) == "noble"


def test_man_gate():
    assert man_directory_gate(UBUNTU_2404) is True
    assert man_directory_gate({**UBUNTU_2404, "major": "16"}) is False
    assert man_directory_gate(ROCKY_9) is False
    assert man_directory_gate({**UBUNTU_2404, "major": None}) is False


def test_plan_derives_debian_urls_from_the_facts():
    plan = rabbitmq_plan(RabbitmqVars(), UBUNTU_2404, "Ubuntu")
    assert plan.erlang_uri == "https://deb1.rabbitmq.com/rabbitmq-erlang/ubuntu/noble"
    assert plan.rabbitmq_uri == "https://deb1.rabbitmq.com/rabbitmq-server/ubuntu/noble"
    assert plan.codename == "noble"
    assert plan.make_man_directory is True
    assert plan.apt_spec == "rabbitmq-server=3.12.2-1"
    assert plan.rpm_url == RPM_URL
    assert plan.rpm_path == RPM_SPOOL
    assert plan.rpm_package == "rabbitmq-server"
    assert plan.rpm_version == "3.12.2-1.el8"
    assert plan.pin_content == EXPECTED_PIN
    assert hash(plan)  # frozen and hashable, as a deploy body's local must be


def test_plan_redhat_skips_the_codename():
    """Rocky ships no VERSION_CODENAME; the RedHat arm never reads one."""
    plan = rabbitmq_plan(RabbitmqVars(), ROCKY_9, "RedHat")
    assert plan.codename == ""
    assert plan.erlang_uri == ""
    assert plan.make_man_directory is False
    assert plan.rpm_url == RPM_URL


def test_plan_override_wins_over_derivation():
    hv = RabbitmqVars(
        rpm="rabbitmq-server-3.12.2-1.el9.noarch.rpm",
        rpm_url="https://mirror.example/custom.rpm".replace("custom", "rabbitmq-server-3.12.2-1.el9"),
        apt_repository="https://mirror.example/rs/ubuntu/noble",
    )
    plan = rabbitmq_plan(hv, UBUNTU_2404, "Ubuntu")
    assert plan.rpm_path == "/tmp/rabbitmq-server-3.12.2-1.el9.noarch.rpm"
    assert plan.rpm_url == "https://mirror.example/rabbitmq-server-3.12.2-1.el9.rpm"
    assert plan.rpm_version == "3.12.2-1.el9"
    assert plan.rabbitmq_uri == "https://mirror.example/rs/ubuntu/noble"
    assert isinstance(plan, RabbitmqPlan)
