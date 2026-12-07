# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``zabbix_agent`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
zabbix_agent``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, await zabbix_agent(v), host_factory=...)``. The
factory is ``async def`` -- it fetches the vendor signing key control-side
before returning the deploy -- so the test stubs ``files._fetch_url_bytes``
(the datadog precedent) and awaits the factory.

The load-bearing assertions are the migration's shape claims, per family: run the
role, then run it *again* against the same persistent hosts, and the second pass
reports no change anywhere and queues no restart handler -- the converged tree has
one wave fewer, the handler wave simply does not exist, which is the checkpoint's
notification read proving itself. And each family carries its own reads in the
same wave count: Ubuntu asks ``LsbRelease`` then ``FindFiles``, RedHat asks
``LinuxDistribution`` then closes its repository wave with the checkpoint that
authorizes the otherwise-stateless ``dnf.clean`` (D15), so a converged RedHat host
emits no clean at all.

Two simulation needs are worth naming. The vendor signing key is fetched
control-side by the async factory, so the ``canned_fetch`` fixture stubs
``files._fetch_url_bytes`` (the datadog precedent) and records the URLs, keeping
the suite offline; and the ``find`` answer is recomputed from the simulated
filesystem, so the second pass observes the first pass's purge and repository
write. The one seam ``install_apt_key`` leaves behind is bridged in ``settle``:
it records a stub ``AptKey`` whose fingerprint is derived from the content hash,
so the realistic ``...A14FE591`` fingerprint the real keyring would carry is
seeded by hand (issue #53's shape, the same bridge datadog documents).

Both targets are seeded from their own family's pre-state -- a stock Ubuntu 20.04
carrying a stale 4.2 source, and a Rocky 8 machine whose dnf and rpm stores are
empty -- and the getenforce probe answers differently on each, so the SELinux
gate is exercised from both sides. The tree snapshots are pinned from a real
simulated run, with the two targets interleaved request by request; the Alpine
host appears nowhere.
"""

import fnmatch
from typing import Any

import pytest

from reemote import run_waves
from reemote.modules.files import FindFiles
from reemote.modules.files import files as files_module
from reemote.roles import ZabbixAgentVars, zabbix_agent
from reemote.roles.zabbix_agent import (
    APT_PREFERENCES_DIR,
    CONF_PATH,
    GETENFORCE_PROBE,
    POLICYCOREUTILS_EL8,
    POLICYCOREUTILS_LEGACY,
    POLICYCOREUTILS_PACKAGE,
    REPO_KEYRING,
    RUN_SUDO_BOOLEAN,
    SELINUX_DOMAIN,
    SELINUX_POLICY_PACKAGE,
    SOURCES_DIR,
    SOURCES_PATTERN,
    YUM_CLEAN_TASK,
    distribution_keys,
    distribution_major,
    epel_packages,
    redhat_major,
    yum_repo_names,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

#: The armored key body the async factory fetches (no OpenPGP parsing in the
#: simulation, so the text only needs the armor marker ``apt.key`` sniffs).
KEY_TEXT = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
    "simulated zabbix key body, not real key material\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)

#: The pinned 8-hex short id the frozen ``sign_keys`` table gives focal.
SIGN_KEY_SHORT = "A14FE591"

#: The stale 4.2 source the seeded ``find`` returns, and the managed 4.4 file.
STALE_LIST = f"{SOURCES_DIR}/repo_zabbix_com_zabbix_4_2_ubuntu.list"
MANAGED_LIST = f"{SOURCES_DIR}/repo_zabbix_com_zabbix_4_4_ubuntu.list"
DEB_LINE = "deb http://repo.zabbix.com/zabbix/4.4/ubuntu focal main"
DEB_SRC_LINE = "deb-src http://repo.zabbix.com/zabbix/4.4/ubuntu focal main"

#: The action-shell key ``SimulatedHost.shell_results`` wants (issue #16):
#: the ``sudo``-rendered probe, verbatim.
GETENFORCE_SHELL = f"sudo {GETENFORCE_PROBE}"

#: The request names of the install wave, in body order.
INSTALL_NAMES = (
    "Debian | Install gpg key",
    "Debian | Installing deb repository Ubuntu",
    "Debian | Installing deb-src repository Ubuntu",
    "Debian | Installing zabbix-agent",
    "Debian | Enable the service",
)
#: The request names of the configure wave (default inventory: no PSK, no
#: SELinux), plus the checkpoint-selected handler.
CONFIGURE_NAMES = (
    "Configure zabbix-agent",
    "Create include dir zabbix-agent",
    "Make sure the zabbix-agent service is running",
)
HANDLER_NAME = "Restart zabbix-agent (handler)"

REMOVE_NAME = f"Debian | Remove unecessary zabbix repository {STALE_LIST}"

#: A current EL release, as ``LinuxDistribution`` answers it: Rocky's ``os-release``
#: carries no ``VERSION_CODENAME``, which is why the RedHat path builds its base URL
#: from ``major`` instead. ``ID`` and ``NAME`` are both spelled, because the role's
#: ``set_fact`` overrides key off the distribution name.
ROCKY_8: dict[str, Any] = {
    "name": "Rocky",
    "family": "RedHat",
    "major": "8",
    "minor": "10",
    "release_meta": {
        "ID": "rocky",
        "NAME": "Rocky Linux",
        "VERSION_ID": "8.10",
    },
}

#: The two vendor files ``dnf.repo`` constructs, with the six keys the operation
#: writes -- the ``priority: 1`` both upstream entries carry is issue #84's gap
#: (D14), and ``repo_gpgcheck``/``includepkgs``/``proxy`` stay omitted because the
#: role never sets them here.
REPO_DIR = "/etc/yum.repos.d"
ZABBIX_REPO_PATH = f"{REPO_DIR}/zabbix.repo"
UNSUPPORTED_REPO_PATH = f"{REPO_DIR}/zabbix-non-supported.repo"
EXPECTED_ZABBIX_REPO = (
    "[zabbix]\n"
    "name=Zabbix Official Repository - $basearch\n"
    "baseurl=http://repo.zabbix.com/zabbix/4.4/rhel/8/$basearch/\n"
    "enabled=1\n"
    "gpgcheck=0\n"
    "gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-ZABBIX\n"
)
EXPECTED_UNSUPPORTED_REPO = (
    "[zabbix-non-supported]\n"
    "name=Zabbix Official Repository non-supported - $basearch\n"
    "baseurl=http://repo.zabbix.com/non-supported/rhel/8/$basearch/\n"
    "enabled=1\n"
    "gpgcheck=0\n"
    "gpgkey=file:///etc/pki/rpm-gpg/RPM-GPG-KEY-ZABBIX\n"
)

#: The RedHat request names, taken from the module so a rename cannot drift here.
REPO_NAMES = yum_repo_names()
YUM_CLEAN_NAME = YUM_CLEAN_TASK

#: The ``seboolean`` task, whose name the module does not export (D16).
RUN_SUDO_TASK = "Allow zabbix to run sudo commands (SELinux)"
RUN_SUDO_NAME = RUN_SUDO_BOOLEAN


@pytest.fixture
def canned_fetch(monkeypatch):
    """Stub the control-side key fetch the async factory performs.

    ``files.fetch_url`` looks ``_fetch_url_bytes`` up as a module global at
    call time, so patching it redirects the factory's await. The returned list
    records which URLs were fetched -- the ``repo != "zabbix"`` gate reads it.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return KEY_TEXT.encode("utf-8")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine host to skip.

    The role variables ride the entries' ``roles`` mapping under
    ``"zabbix_agent"``, written with the model's bare field names, and all three
    entries share *one* mapping object: a test changes a variable the way an
    operator editing a group-wide block would, the two target streams differ only
    by family, and the silent Alpine host proves the guard rather than an absent
    configuration.
    """
    mapping: dict[str, Any] = {
        "server": "10.0.0.1",
        "serveractive": "10.0.0.1",
    }
    mapping.update(overrides)
    roles = {"zabbix_agent": mapping}
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": dict(roles),
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "roles": dict(roles),
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
            "roles": dict(roles),
        },
    ]


def refresh_search_seams(host: SimulatedHost) -> None:
    """Re-derive the ``find`` answer from the simulated filesystem."""
    host.find_results = {
        FindFiles.command(SOURCES_DIR, fname=SOURCES_PATTERN): sorted(
            path
            for path in host.remote_files
            if path.startswith(f"{SOURCES_DIR}/")
            and fnmatch.fnmatch(path, f"{SOURCES_DIR}/{SOURCES_PATTERN}")
        ),
    }


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock machine of the host's own family, with no agent yet.

    The two target families have nothing in common here -- apt stores against
    dnf/rpm ones, ``LsbRelease`` against ``LinuxDistribution`` -- so neither
    manager's store can settle the other family's request by accident.
    """
    if host.family == "RedHat":
        seed_redhat(host)
    else:
        seed_ubuntu(host)


def seed_ubuntu(host: SimulatedHost) -> None:
    """A stock Ubuntu 20.04 with a stale 4.2 source and no agent.

    The getenforce probe is seeded as the *absent-binary* answer (exit 1): on
    Ubuntu SELinux is not enforcing, and a non-zero exit is data -- exactly the
    D6 reading.
    """
    host.lsb_release = {
        "id": "Ubuntu",
        "description": "Ubuntu 20.04.6 LTS",
        "release": "20.04",
        "codename": "focal",
    }
    host.apt_packages = {}
    host.rpm_packages = {}
    host.packages = {}
    host.repositories = []
    host.remote_files = {STALE_LIST: b"deb http://repo.zabbix.com/zabbix/4.2/ubuntu focal main\n"}
    host.existing_files = set(host.remote_files)
    host.file_stats = {
        path: {"user": "root", "group": "root", "mode": 644, "size": len(data)}
        for path, data in host.remote_files.items()
    }
    host.shell_results = {
        GETENFORCE_SHELL: {"exit_status": 1, "stdout": "", "stderr": ""},
    }
    refresh_search_seams(host)


def seed_redhat(host: SimulatedHost) -> None:
    """A stock Rocky 8 with no vendor repository and no agent installed.

    Both package stores start empty so the ``dnf.packages`` request is a genuine
    install, and the ``.repo`` files are absent so both writes change on the first
    pass -- which is what authorizes the metadata clean (D15). The probe answers
    ``Enforcing``, the state a current EL host is in, so the permissive-domain
    gate opens on the probe half alone (D9) and the sudo boolean's gate has its
    input (D16).
    """
    host.linux_distribution = dict(ROCKY_8)
    host.apt_packages = {}
    host.rpm_packages = {}
    host.packages = {}
    host.repositories = []
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.shell_results = {
        GETENFORCE_SHELL: {"exit_status": 0, "stdout": "Enforcing\n", "stderr": ""},
    }


def settle(host: SimulatedHost) -> None:
    """Bridge the subsystems the simulation does not model, between passes."""
    # ``install_apt_key`` stored a content-hash stub fingerprint; the real
    # keyring holds the vendor key whose long id ends with the short id the
    # role pins (D4's table row for focal). Only the Ubuntu host has any entry
    # to rewrite -- the RedHat ``gpgkey`` is a ``file://`` path, so no keyring
    # request runs there at all.
    for entry in host.apt_keys:
        entry["fingerprint"] = f"A183B5AC44C7EDCE1D4C46E6D9C99AEF{SIGN_KEY_SHORT}"
        entry["id"] = f"D9C99AEF{SIGN_KEY_SHORT}"
    refresh_search_seams(host)


@pytest.fixture
def rig() -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """An inventory plus the persistent simulated hosts it materializes into.

    Both target families are seeded; the Alpine host keeps its stock empty
    stores, so an accidental request on it shows up as an untouched host.
    """
    inventory = make_inventory()
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host)
        hosts[host.name] = host
    return inventory, hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, await the async factory, and run one wave pass."""
    v = resolve_vars(ZabbixAgentVars, "zabbix_agent", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    deploy = await zabbix_agent(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> list[str]:
    """Every log entry name for one host, in order."""
    return [e.name for e in report.merged().log if e.host == host]


def request_attr(report: Any, name: str, attr: str) -> Any:
    """One meta attribute of the one planned request called *name*."""
    record = next(
        record
        for record in report.records
        if record.planned is not None and record.planned.request.name == name
    )
    return getattr(record.planned.request, attr)


def request_kwargs(report: Any, name: str) -> dict[str, Any]:
    """The forwarded keyword arguments of the one planned request called *name*."""
    return request_attr(report, name, "kwargs")


def changed_names(report: Any, host: str) -> list[str]:
    """*host*'s changed log entry names of one pass, in stream order."""
    return [
        entry.name
        for entry in report.merged().log
        if entry.changed and entry.host == host
    ]


def waves(report: Any, host: str) -> list[int]:
    """The wave numbers *host* actually ran through, ascending."""
    return sorted({record.wave for record in report.records if record.host == host})


def barrier_waves(report: Any, host: str) -> list[str]:
    """The barrier class names *host* hit, in stream order."""
    return [
        type(record.barrier).__name__
        for record in report.records
        if record.host == host and record.barrier
    ]


def request_wave(report: Any, host: str, name: str) -> int:
    """The wave number *host*'s request called *name* ran in."""
    return next(
        record.wave
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_and_configures_the_agent(rig, canned_fetch):
    inventory, hosts = rig
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The async factory fetched the one signing key control-side.
    assert canned_fetch == ["http://repo.zabbix.com/zabbix-official-repo.key"]

    # The keyring landed at the frozen global-trust path (D3), mode 0644.
    assert host.remote_files[REPO_KEYRING] == KEY_TEXT.encode()
    assert host.file_stats[REPO_KEYRING]["mode"] == 644

    # The stale source is purged, the managed file carries both lines (D8).
    assert STALE_LIST not in host.existing_files
    repo_text = host.remote_files[MANAGED_LIST].decode()
    assert repo_text.splitlines() == [DEB_LINE, DEB_SRC_LINE]

    # The three agent packages are installed, without recommends.
    for package in ("zabbix-agent", "zabbix-sender", "zabbix-get"):
        assert package in host.apt_packages

    # The rendered conf, with the role's ownership and mode (D12/D13).
    conf = host.remote_files[CONF_PATH].decode()
    assert conf.startswith("# Ansible managed\n")
    assert "Server=10.0.0.1" in conf
    assert "ServerActive=10.0.0.1" in conf
    assert "Hostname=ubuntu" in conf
    assert "ListenPort=10050" in conf
    assert host.file_stats[CONF_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(conf.encode()),
    }

    # The service ends enabled and running; the handler restarted it.
    assert host.services["zabbix-agent.service"] == "active"
    assert "zabbix-agent.service" in host.enabled_services

    assert changed_names(report, "ubuntu") == [
        INSTALL_NAMES[0],
        REMOVE_NAME,
        *INSTALL_NAMES[1:],
        *CONFIGURE_NAMES,
        HANDLER_NAME,
    ]


async def test_first_pass_on_redhat_uses_the_dnf_task_file(rig, canned_fetch):
    """``tasks/RedHat.yml``: the two vendor files, the trio, the enable.

    Nothing apt-shaped runs on this host -- no keyring, no sources line, no
    ``apt-get`` -- and the SELinux package set stays empty because the *user*
    variable is what gates it (D9), even on an Enforcing host.
    """
    inventory, hosts = rig
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    # Both ``.repo`` files carry the six keys ``dnf.repo`` writes (D14), spliced
    # with the version and the host's effective EL major.
    assert host.remote_files[ZABBIX_REPO_PATH].decode() == EXPECTED_ZABBIX_REPO
    assert host.remote_files[UNSUPPORTED_REPO_PATH].decode() == EXPECTED_UNSUPPORTED_REPO
    assert not [path for path in host.remote_files if path.startswith("/etc/apt/")]

    # The trio installed through dnf, from the vendor repo the wave just wrote.
    for package in ("zabbix-agent", "zabbix-sender", "zabbix-get"):
        assert package in host.packages
    assert host.apt_packages == {}

    # The conf names this host, and the service ends enabled and running.
    conf = host.remote_files[CONF_PATH].decode()
    assert "Hostname=web1" in conf
    assert host.services["zabbix-agent.service"] == "active"
    assert "zabbix-agent.service" in host.enabled_services

    # The probe said Enforcing, so the permissive domain was opened on the
    # probe's verdict alone (D9), and the metadata clean ran because the
    # repository wave reported a change (D15).
    assert changed_names(report, "web1") == [
        REPO_NAMES[0],
        REPO_NAMES[1],
        "Do a yum clean",
        "RedHat | Installing zabbix-agent",
        "RedHat | Enable the service",
        "Allow zabbix_agent to start (SELinux)",
        *CONFIGURE_NAMES,
        HANDLER_NAME,
    ]


async def test_barriers_carry_the_interleaved_reads(rig, canned_fetch):
    """LsbRelease, FindFiles, the probe and the checkpoint all sit in-stream.

    The role's four reads -- the release fact, the repository ``find``, the
    getenforce ``command`` and the handler notification -- are the reason the
    play needed registered variables between its task files; here they are
    wave boundaries, and the install wave follows the purge sweep's answer.
    """
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    records = [record for record in report.records if record.host == "ubuntu"]
    barrier_kinds = [
        type(record.barrier).__name__ for record in records if record.barrier
    ]
    assert barrier_kinds == [
        "FactRequest",
        "FactRequest",
        "ActionRequest",
        "CheckpointRequest",
    ]
    assert sorted({record.wave for record in records}) == [0, 1, 2, 3, 4]

    # The getenforce probe's Result is data -- exit 1, no SELinux (D6).
    probe = next(
        record
        for record in records
        if type(record.barrier).__name__ == "ActionRequest"
    )
    assert probe.outcome["exit_status"] == 1

    # The install requests ride the wave after the FindFiles barrier, and the
    # removal names the stale path that barrier returned.
    removal_wave = next(
        record.wave
        for record in records
        if record.planned is not None and record.planned.request.name == REMOVE_NAME
    )
    assert removal_wave == 2


async def test_repo_purge_keeps_the_managed_file(rig, canned_fetch):
    """The find's ``excludes`` counterpart: the managed file is never removed.

    A host that already carries the managed repository file (both seams: the
    parsed source entry and the file itself) keeps it -- the ``deb`` request is
    a no-op there, and only the stale 4.2 file is purged.
    """
    inventory, hosts = rig
    host = hosts["ubuntu"]
    host.apt_sources = [
        {
            "type": "deb",
            "url": "http://repo.zabbix.com/zabbix/4.4/ubuntu",
            "distribution": "focal",
            "components": ["main"],
            "options": {},
            "filename": MANAGED_LIST,
        }
    ]
    host.remote_files[MANAGED_LIST] = f"{DEB_LINE}\n".encode()
    host.existing_files.add(MANAGED_LIST)
    host.file_stats[MANAGED_LIST] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(DEB_LINE) + 1,
    }
    refresh_search_seams(host)

    report = await run_role(inventory, hosts)

    assert STALE_LIST not in host.existing_files
    assert host.remote_files[MANAGED_LIST].decode().splitlines() == [
        DEB_LINE,
        DEB_SRC_LINE,
    ]
    changed = [e.name for e in changed_entries(report)]
    assert "Debian | Installing deb repository Ubuntu" not in changed
    assert "Debian | Installing deb-src repository Ubuntu" in changed


async def test_alpine_host_emits_nothing(rig, canned_fetch):
    """The family guard is the body's opening ``if`` (D1).

    Upstream ships no ``tasks/Alpine.yml``, so the parity surface is exactly these
    two families -- and an Alpine host emits no request, no barrier and no log
    line, while its neighbours run the full stream.
    """
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    skipped = hosts["db1"]
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.rpm_packages == {}
    assert skipped.packages == {}
    log = report.merged().log
    assert not [e for e in log if e.host == "db1"]
    assert [e.host for e in changed_entries(report)] and {
        e.host for e in changed_entries(report)
    } == {"ubuntu", "web1"}


async def test_src_reinstall_false_skips_the_purge_sweep(rig, canned_fetch):
    """D8's compound gate: ``src_reinstall`` skips the ``find`` barrier itself.

    The role's ``find`` task is gated on both ``zabbix_repo`` and
    ``zabbix_agent_src_reinstall``, so the whole wave vanishes offline — the
    keyring and the repository lines still install, the stale source stays.
    """
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["src_reinstall"] = False
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert "FindFiles" not in report.tree()
    assert STALE_LIST in host.remote_files
    assert REMOVE_NAME not in entry_names(report)
    # The vendor block is untouched: keyring and both repository lines.
    assert REPO_KEYRING in host.remote_files
    assert host_repo_text(host).splitlines() == [DEB_LINE, DEB_SRC_LINE]

    records = [record for record in report.records if record.host == "ubuntu"]
    barrier_kinds = [
        type(record.barrier).__name__ for record in records if record.barrier
    ]
    assert barrier_kinds == ["FactRequest", "ActionRequest", "CheckpointRequest"]
    # One wave fewer than the default stream: no purge read, no purge wave.
    assert sorted({record.wave for record in records}) == [0, 1, 2, 3]


# --- the second pass is a no-op ------------------------------------------------


async def test_second_pass_changes_nothing_and_queues_no_handler(rig, canned_fetch):
    inventory, hosts = rig
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    for host in hosts.values():
        settle(host)
    second = await run_role(inventory, hosts)

    assert changed_entries(second) == []
    log = second.merged().log
    assert not any(HANDLER_NAME in e.name for e in log)
    # RedHat converges to the same wave count as Ubuntu: the repository wave
    # reports no change, so the stateless ``dnf.clean`` is never issued (D15).
    assert waves(second, "web1") == waves(second, "ubuntu") == [0, 1, 2, 3]


# --- the scoped-out knobs raise (D11) ------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"userparameters": [{"name": "x"}]}, "out of scope"),
        ({"listeninterface": "eth0"}, "listeninterface"),
        ({"docker": True}, "Docker"),
        ({"tlspsk_auto": True}, "TLS-PSK"),
        ({"firewall_enable": True}, "iptables"),
        ({"firewalld_enable": True}, "firewalld"),
        ({"api_create_hosts": True}, "#72"),
        ({"api_create_hostgroup": True}, "#72"),
    ],
)
async def test_scoped_out_knobs_raise(rig, canned_fetch, overrides, expected):
    """A knob whose branch the migration does not carry refuses loudly (D11)."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"].update(overrides)
    with pytest.raises(ValueError, match=expected):
        await run_role(inventory, hosts)


async def test_api_values_are_rejected_as_unknown(rig):
    """The API-only variables never reach the model: the typo rule rejects them."""
    inventory, _hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["zabbix_url"] = "https://zabbix.example.com"
    with pytest.raises(RoleVarsError, match="zabbix_url"):
        resolve_vars(ZabbixAgentVars, "zabbix_agent", inventory)


async def test_unknown_signing_key_raises_with_hint(rig, canned_fetch):
    """A (version, codename) pair the frozen table misses fails loudly (D4)."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["distribution_release"] = "noble"
    with pytest.raises(ValueError, match="no Zabbix signing key"):
        await run_role(inventory, hosts)


# --- opt-in branches on the default path ---------------------------------------


async def test_distribution_release_override_skips_the_release_barrier(
    rig, canned_fetch
):
    """The codename override removes wave 0: the body never reads LsbRelease."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["distribution_release"] = "focal"
    report = await run_role(inventory, hosts)

    records = [record for record in report.records if record.host == "ubuntu"]
    first_barrier = next(record for record in records if record.barrier)
    assert first_barrier.wave == 0
    assert "LsbRelease" not in report.tree()
    assert DEB_LINE in host_repo_text(hosts["ubuntu"]).splitlines()


def host_repo_text(host: SimulatedHost) -> str:
    return host.remote_files[MANAGED_LIST].decode()


async def test_repo_without_zabbix_skips_the_vendor_block(rig, canned_fetch):
    """``repo != "zabbix"`` on *every* host: no fetch, no repository, no keyring.

    The factory's fetch gate reads all hosts' resolved vars (it cannot know
    families: D19), so switching the shared mapping is what switches it off -- and
    each family then skips only its own half: the apt block here, the two
    ``.repo`` writes and their gated clean there.
    """
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["repo"] = "distro"
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert canned_fetch == []
    assert REPO_KEYRING not in host.remote_files
    assert MANAGED_LIST not in host.remote_files
    assert "Debian | Install gpg key" not in entry_names(report)
    # The packages still install (from the distro's own archive now).
    assert "zabbix-agent" in host.apt_packages

    web1 = hosts["web1"]
    assert [path for path in web1.remote_files if path.startswith(REPO_DIR)] == []
    assert REPO_NAMES[0] not in entry_names(report, "web1")
    assert "Do a yum clean" not in entry_names(report, "web1")
    assert "zabbix-agent" in web1.packages


async def test_apt_priority_writes_the_pin(rig, canned_fetch):
    """``apt_priority`` lands the preferences file, in its own request pair."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["apt_priority"] = 600
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    pin = f"{APT_PREFERENCES_DIR}/zabbix-agent-4_4"
    assert host.remote_files[pin].decode() == (
        "Package: zabbix-agent\n"
        "Pin: origin repo.zabbix.com\n"
        "Pin-Priority: 600\n"
    )
    assert host.file_stats[pin]["mode"] == 644


async def test_proxy_variables_ride_the_apt_requests(rig, canned_fetch):
    """D5: ``op``'s ``env`` meta-parameter carries exactly the set pairs."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"].update(
        {"http_proxy": "http://proxy:3128", "https_proxy": "http://proxy:3128"}
    )
    report = await run_role(inventory, hosts)

    pairs = (("http_proxy", "http://proxy:3128"), ("https_proxy", "http://proxy:3128"))
    assert request_attr(report, "Debian | Installing deb repository Ubuntu", "env") == pairs
    assert request_attr(report, "Debian | Installing zabbix-agent", "env") == pairs
    # The keyring request never carried an environment in the role either.
    assert request_attr(report, "Debian | Install gpg key", "env") == ()


async def test_tls_psk_file_is_placed_and_notifies(rig, canned_fetch):
    """The PSK pair: directory + secret file, the file notifying the handler."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"].update(
        {
            "tlspskfile": "/etc/zabbix/tls_psk.txt",
            "tlspsk_secret": "b64secretvalue==",
            "tlspskidentity": "PSK_IDENTITY",
        }
    )
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.remote_files["/etc/zabbix/tls_psk.txt"] == b"b64secretvalue=="
    assert host.file_stats["/etc/zabbix/tls_psk.txt"] == {
        "user": "zabbix",
        "group": "zabbix",
        "mode": 400,
        "size": len(b"b64secretvalue=="),
    }
    assert "TLSPSKIdentity=PSK_IDENTITY" in host.remote_files[CONF_PATH].decode()
    names = [e.name for e in changed_entries(report)]
    assert "Place TLS PSK File" in names
    assert HANDLER_NAME in names


async def test_selinux_user_var_installs_policycoreutils(rig, canned_fetch):
    """D9's variable half: policycoreutils rides the install wave, and the
    permissive domain follows on the user variable alone."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["selinux"] = True
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert POLICYCOREUTILS_PACKAGE in host.apt_packages
    assert SELINUX_DOMAIN in host.selinux_permissive_domains
    # The policycoreutils request sits in the install wave, before the probe.
    records = [record for record in report.records if record.host == "ubuntu"]
    policy_wave = next(
        record.wave
        for record in records
        if record.planned is not None
        and record.planned.request.name == "Install policycoreutils-python"
    )
    assert policy_wave == 2


async def test_selinux_probe_alone_opens_the_permissive_gate(rig, canned_fetch):
    """D9's probe half: an Enforcing host gets the exemption without the
    user variable -- and no policycoreutils install (the probe ran too late
    for that task, exactly as in the role)."""
    inventory, hosts = rig
    hosts["ubuntu"].shell_results[GETENFORCE_SHELL] = {
        "exit_status": 0,
        "stdout": "Enforcing\n",
        "stderr": "",
    }
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert SELINUX_DOMAIN in host.selinux_permissive_domains
    assert POLICYCOREUTILS_PACKAGE not in host.apt_packages
    assert "Install policycoreutils-python" not in entry_names(report)


# --- the RedHat branch ---------------------------------------------------------


#: An EL7 host, for the policycoreutils name that predates ``python3-``.
ROCKY_7: dict[str, Any] = {
    **ROCKY_8,
    "major": "7",
    "minor": "9",
    "release_meta": {**ROCKY_8["release_meta"], "VERSION_ID": "7.9"},
}

#: Amazon Linux 2, which reports itself as ``NAME="Amazon Linux"``/``ID=amzn`` --
#: the shape that made ``distribution_keys`` read both spellings.
AMAZON_LINUX_2: dict[str, Any] = {
    "name": "Amazon Linux",
    "family": "RedHat",
    "major": "2",
    "minor": "",
    "release_meta": {
        "ID": "amzn",
        "NAME": "Amazon Linux",
        "VERSION_ID": "2",
    },
}


async def test_redhat_stream_shape(rig, canned_fetch):
    """RedHat's barriers: the distribution read, then the repository checkpoint.

    The two families carry the same *count* of waves but not the same reads: Ubuntu
    asks ``LsbRelease`` then ``FindFiles``, RedHat asks ``LinuxDistribution`` and
    closes the repository wave instead (D15), and both end on the same probe and
    the same handler checkpoint.
    """
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    assert barrier_waves(report, "web1") == [
        "FactRequest",
        "CheckpointRequest",
        "ActionRequest",
        "CheckpointRequest",
    ]
    assert waves(report, "web1") == [0, 1, 2, 3, 4]
    assert barrier_waves(report, "ubuntu") == [
        "FactRequest",
        "FactRequest",
        "ActionRequest",
        "CheckpointRequest",
    ]
    assert waves(report, "ubuntu") == [0, 1, 2, 3, 4]

    # The repository wave is its own: the clean follows the checkpoint that
    # authorized it, and the distribution read precedes the base URL built from it.
    assert request_wave(report, "web1", REPO_NAMES[0]) == 1
    assert request_wave(report, "web1", YUM_CLEAN_NAME) == 2
    assert request_wave(report, "web1", "RedHat | Installing zabbix-agent") == 2


async def test_redhat_reconverges_without_the_clean(rig, canned_fetch):
    """D15's negative half: a repository wave that changed nothing authorizes no
    ``dnf.clean`` at all, so the converged stream drops back to Ubuntu's waves."""
    inventory, hosts = rig
    await run_role(inventory, hosts)
    for host in hosts.values():
        settle(host)
    second = await run_role(inventory, hosts)

    assert YUM_CLEAN_NAME not in entry_names(second, "web1")
    assert REPO_NAMES[0] in entry_names(second, "web1")
    assert changed_names(second, "web1") == []


async def test_epel_repo_installs_the_epel_names(rig, canned_fetch):
    """D17: ``repo == "epel""`` installs EPEL's own names instead.

    The rename is a pure derivation of the same two variables the role's
    ``set_fact`` read, and because the EPEL branch is not the vendor repository it
    also skips both ``.repo`` writes -- the D15 clean with them. EPEL's answer is a
    pair rather than a trio: the version-qualified agent, and the stream package
    owning the two tool binaries EPEL has never subpackaged.
    """
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["repo"] = "epel"
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert ZABBIX_REPO_PATH not in host.remote_files
    assert YUM_CLEAN_NAME not in entry_names(report, "web1")
    assert request_kwargs(report, "RedHat | Installing zabbix-agent")["packages"] == (
        "zabbix4.4-agent",
        "zabbix4.4",
    )
    for package in epel_packages("4.4"):
        assert package in host.packages
    for vendor in ("zabbix-agent", "zabbix-sender", "zabbix-get"):
        assert vendor not in host.packages


async def test_selinux_user_var_selects_the_el8_policy_packages(rig, canned_fetch):
    """D20's EL8 arm: ``python3-policycoreutils`` plus the targeted policy."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["selinux"] = True
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert POLICYCOREUTILS_EL8 in host.packages
    assert SELINUX_POLICY_PACKAGE in host.packages
    assert POLICYCOREUTILS_LEGACY not in host.packages
    # The Debian side names the same dependency its own way (D17's spelling
    # difference runs both ways), so the two families never share a package name.
    assert POLICYCOREUTILS_PACKAGE in hosts["ubuntu"].apt_packages
    # Both requests ride the install wave, ahead of the probe (D9).
    assert request_wave(report, "web1", f"Install {POLICYCOREUTILS_EL8} on RHEL8") == 2
    assert request_wave(report, "web1", "Install selinux-policy-targeted") == 2


async def test_pre_el8_host_takes_the_legacy_policycoreutils(rig, canned_fetch):
    """The same variable on an EL7 host names the un-prefixed package instead."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["selinux"] = True
    hosts["web1"].linux_distribution = dict(ROCKY_7)
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert POLICYCOREUTILS_LEGACY in host.packages
    assert POLICYCOREUTILS_EL8 not in host.packages
    assert SELINUX_POLICY_PACKAGE in host.packages
    assert host.remote_files[ZABBIX_REPO_PATH].decode() == EXPECTED_ZABBIX_REPO.replace(
        "/rhel/8/", "/rhel/7/"
    )
    # No EL9 branch exists upstream, so a newer major gets only the policy.
    assert redhat_major(dict(ROCKY_8), None, "9") == "9"
    assert request_wave(report, "web1", "Install policycoreutils-python") == 2


async def test_run_sudo_boolean_follows_the_probe(rig, canned_fetch):
    """D16: the boolean needs both the variable and the probe's verdict, and it
    leads the configure wave -- the first wave after its only input."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["selinux_allow_run_sudo"] = True
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert host.selinux_booleans[RUN_SUDO_NAME] is True
    assert request_wave(report, "web1", RUN_SUDO_TASK) == 3
    assert RUN_SUDO_TASK not in entry_names(report, "ubuntu")

    # Idempotent on the fact, so the rerun neither re-issues it nor re-notifies.
    for candidate in hosts.values():
        settle(candidate)
    second = await run_role(inventory, hosts)
    assert RUN_SUDO_TASK in entry_names(second, "web1")
    assert changed_names(second, "web1") == []


async def test_run_sudo_boolean_needs_an_enforcing_host(rig, canned_fetch):
    """The other half of D16's gate: a host whose probe fails has no SELinux."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["selinux_allow_run_sudo"] = True
    hosts["web1"].shell_results[GETENFORCE_SHELL] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "",
    }
    report = await run_role(inventory, hosts)

    assert RUN_SUDO_TASK not in entry_names(report, "web1")
    assert hosts["web1"].selinux_booleans == {}
    assert SELINUX_DOMAIN not in hosts["web1"].selinux_permissive_domains


async def test_redhat_proxy_writes_the_repo_file_and_the_environment(
    rig, canned_fetch
):
    """The one variable that reaches both shapes: a ``proxy=`` line, and ``env``."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["http_proxy"] = "http://proxy:3128"
    report = await run_role(inventory, hosts)
    host = hosts["web1"]

    assert "proxy=http://proxy:3128" in host.remote_files[ZABBIX_REPO_PATH].decode()
    assert (
        request_attr(report, "RedHat | Installing zabbix-agent", "env")
        == (("http_proxy", "http://proxy:3128"),)
    )
    # Ubuntu gets the same treatment through its own tasks (D5).
    assert (
        request_attr(report, "Debian | Installing zabbix-agent", "env")
        == (("http_proxy", "http://proxy:3128"),)
    )


async def test_distribution_major_override_replaces_the_base_url(rig, canned_fetch):
    """The EL major the vendor URL splices is the override, not the fact (D20)."""
    inventory, hosts = rig
    inventory[0]["roles"]["zabbix_agent"]["distribution_major_version"] = "7"
    inventory[0]["roles"]["zabbix_agent"]["selinux"] = True
    await run_role(inventory, hosts)
    host = hosts["web1"]

    assert "/rhel/7/$basearch/" in host.remote_files[ZABBIX_REPO_PATH].decode()
    assert POLICYCOREUTILS_LEGACY in host.packages
    # The EL8 gate is the one that reads the raw fact, so both names install.
    assert POLICYCOREUTILS_EL8 in host.packages


async def test_key_fetch_is_inventory_wide(rig, canned_fetch):
    """D19: the async factory sees vars, not families, so a RedHat-only inventory
    still downloads the apt keyring it never installs -- and installs nothing
    apt-shaped."""
    inventory = [entry for entry in make_inventory() if entry["family"] == "RedHat"]
    hosts = {
        entry["host"]: SimulatedHost.from_inventory(entry) for entry in inventory
    }
    hosts["web1"].linux_distribution = dict(ROCKY_8)
    hosts["web1"].apt_packages = {}
    hosts["web1"].packages = {}
    hosts["web1"].rpm_packages = {}
    hosts["web1"].repositories = []
    hosts["web1"].shell_results = {
        GETENFORCE_SHELL: {"exit_status": 0, "stdout": "Permissive\n", "stderr": ""},
    }

    await run_role(inventory, hosts)

    assert canned_fetch == ["http://repo.zabbix.com/zabbix-official-repo.key"]
    assert REPO_KEYRING not in hosts["web1"].remote_files


# --- the pure derivations behind the RedHat branch ---------------------------


def test_distribution_major_reads_the_fact() -> None:
    assert distribution_major(dict(ROCKY_8)) == "8"
    assert distribution_major({"major": 20.04}) == "20"
    with pytest.raises(ValueError, match="numeric major version"):
        distribution_major({"major": None})


def test_distribution_keys_reads_both_spellings() -> None:
    assert distribution_keys(dict(ROCKY_8)) == frozenset({"rocky"})
    assert distribution_keys(dict(AMAZON_LINUX_2)) == frozenset(
        {"amazon linux", "amzn"}
    )


def test_redhat_major_applies_the_role_overrides() -> None:
    """Fact default, variable override, then the ``set_fact`` table (D20)."""
    assert redhat_major(dict(ROCKY_8), None, "8") == "8"
    assert redhat_major(dict(ROCKY_8), "7", "8") == "7"
    assert redhat_major(dict(AMAZON_LINUX_2), None, "2") == "7"
    assert redhat_major(dict(AMAZON_LINUX_2), None, "2018") == "6"
    assert redhat_major({"name": "Amazon Linux", "release_meta": {}}, None, "NA") == "6"
    assert redhat_major({"name": "Fedora", "major": "38"}, None, "38") == "7"
    assert redhat_major({"name": "XCP-ng", "major": "8"}, None, "8") == "7"


def test_epel_packages_keep_the_version_dot() -> None:
    """The measured EPEL spellings: the dotted agent plus its stream package."""
    assert epel_packages("4.4") == ("zabbix4.4-agent", "zabbix4.4")
    assert epel_packages("6.0") == ("zabbix6.0-agent", "zabbix6.0")
    assert epel_packages("7.0") == ("zabbix7.0-agent", "zabbix7.0")


def test_yum_repo_names_carry_the_item() -> None:
    """D15's gate reads these names out of the report, so they must be stable."""
    assert yum_repo_names() == (
        "RedHat | Install basic repo file (zabbix)",
        "RedHat | Install basic repo file (zabbix-non-supported)",
    )

# --- the trees ------------------------------------------------------------------


FIRST_PASS_TREE = r"""(root)
  wave 0
    barrier: LsbRelease → {'id': 'Ubuntu', 'description': 'Ubuntu 20.04.6 LTS', 'release': '20.04', 'codename': 'focal'}
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': '8', 'minor': '10', 'release_meta': {'ID': 'rocky', 'NAME': 'Rocky Linux', 'VERSION_ID': '8.10'}}
  wave 1
    web1: RedHat | Install basic repo file (zabbix) [changed: repo file /etc/yum.repos.d/zabbix.repo missing or differs from the desired content]
        $ scp <repo file> -> /tmp/reemote-dnf-repo-55758f3ceda5ea4f/repo
        $ sudo sh -c 'mkdir -p /etc/yum.repos.d && cp /tmp/reemote-dnf-repo-55758f3ceda5ea4f/repo /etc/yum.repos.d/zabbix.repo && chmod 0644 /etc/yum.repos.d/zabbix.repo && rm -rf /tmp/reemote-dnf-repo-55758f3ceda5ea4f'
    web1: RedHat | Install basic repo file (zabbix-non-supported) [changed: repo file /etc/yum.repos.d/zabbix-non-supported.repo missing or differs from the desired content]
        $ scp <repo file> -> /tmp/reemote-dnf-repo-35587fe43890a5b2/repo
        $ sudo sh -c 'mkdir -p /etc/yum.repos.d && cp /tmp/reemote-dnf-repo-35587fe43890a5b2/repo /etc/yum.repos.d/zabbix-non-supported.repo && chmod 0644 /etc/yum.repos.d/zabbix-non-supported.repo && rm -rf /tmp/reemote-dnf-repo-35587fe43890a5b2'
    barrier: FindFiles → ['/etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list']
    barrier: repository setup done → 1 host notified
  wave 2
    ubuntu: Debian | Install gpg key [changed: install GPG key from <stream> to /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg]
        $ scp <stream> -> /tmp/reemote-apt-key-860522ac1c657487/key.gpg
        $ sudo sh -c 'mkdir -p /etc/apt/trusted.gpg.d && if grep -q '"'"'BEGIN PGP PUBLIC KEY BLOCK'"'"' /tmp/reemote-apt-key-860522ac1c657487/key.gpg; then gpg --batch --yes --dearmor -o /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg /tmp/reemote-apt-key-860522ac1c657487/key.gpg; else cp /tmp/reemote-apt-key-860522ac1c657487/key.gpg /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg; fi && chmod 0644 /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg && rm -rf /tmp/reemote-apt-key-860522ac1c657487'
    web1: Do a yum clean           [changed: dnf clean all]
        $ sudo dnf clean all
    ubuntu: Debian | Remove unecessary zabbix repository /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list [changed: /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list present, will remove]
        $ sudo rm -f /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list
    web1: RedHat | Installing zabbix-agent [changed: 3 package(s) to install]
        $ sudo dnf install -y zabbix-agent zabbix-sender zabbix-get
    ubuntu: Debian | Installing deb repository Ubuntu [changed: apt repo "deb http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" missing, will be added to /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list]
        $ scp <apt sources> -> /tmp/reemote-apt-repo-edbe8a38730fa32b/repo
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-repo-edbe8a38730fa32b/repo /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list && chmod 0644 /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list && rm -rf /tmp/reemote-apt-repo-edbe8a38730fa32b'
    web1: RedHat | Enable the service [changed: zabbix-agent.service active state left alone; zabbix-agent.service not enabled, will enable]
        $ sudo systemctl enable zabbix-agent.service
    ubuntu: Debian | Installing deb-src repository Ubuntu [changed: apt repo "deb-src http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" missing, will be added to /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list; apt update]
        $ scp <apt sources> -> /tmp/reemote-apt-repo-edbe8a38730fa32b/repo
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-repo-edbe8a38730fa32b/repo /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list && chmod 0644 /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list && rm -rf /tmp/reemote-apt-repo-edbe8a38730fa32b'
        $ sudo apt-get update
    ubuntu: Debian | Installing zabbix-agent [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install --no-install-recommends zabbix-agent zabbix-sender zabbix-get
    ubuntu: Debian | Enable the service [changed: zabbix-agent.service active state left alone; zabbix-agent.service not enabled, will enable]
        $ sudo systemctl enable zabbix-agent.service
    barrier: Collect getenforce output → {'exit_status': 1, 'stdout': '', 'stderr': ''}
    barrier: Collect getenforce output → {'exit_status': 0, 'stdout': 'Enforcing\n', 'stderr': ''}
  wave 3
    ubuntu: Configure zabbix-agent   [changed: content /etc/zabbix/zabbix_agentd.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-13b7b99a297f1e81/content
        $ sudo sh -c 'mkdir -p /etc/zabbix && cp /tmp/reemote-install-13b7b99a297f1e81/content /etc/zabbix/zabbix_agentd.conf && chown root:root /etc/zabbix/zabbix_agentd.conf && chmod 644 /etc/zabbix/zabbix_agentd.conf && rm -rf /tmp/reemote-install-13b7b99a297f1e81'
    web1: Allow zabbix_agent to start (SELinux) [changed: domain 'zabbix_agent_t' enforcing, will make permissive]
        $ sudo semanage permissive -a zabbix_agent_t
    ubuntu: Create include dir zabbix-agent [changed: /etc/zabbix/zabbix_agentd.d missing, will create]
        $ sudo mkdir -p /etc/zabbix/zabbix_agentd.d
        $ sudo chmod 750 /etc/zabbix/zabbix_agentd.d
        $ sudo chown root:zabbix /etc/zabbix/zabbix_agentd.d
    web1: Configure zabbix-agent   [changed: content /etc/zabbix/zabbix_agentd.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-13b7b99a297f1e81/content
        $ sudo sh -c 'mkdir -p /etc/zabbix && cp /tmp/reemote-install-13b7b99a297f1e81/content /etc/zabbix/zabbix_agentd.conf && chown root:root /etc/zabbix/zabbix_agentd.conf && chmod 644 /etc/zabbix/zabbix_agentd.conf && rm -rf /tmp/reemote-install-13b7b99a297f1e81'
    ubuntu: Make sure the zabbix-agent service is running [changed: zabbix-agent.service not running (None), will start; zabbix-agent.service already enabled]
        $ sudo systemctl start zabbix-agent.service
    web1: Create include dir zabbix-agent [changed: /etc/zabbix/zabbix_agentd.d missing, will create]
        $ sudo mkdir -p /etc/zabbix/zabbix_agentd.d
        $ sudo chmod 750 /etc/zabbix/zabbix_agentd.d
        $ sudo chown root:zabbix /etc/zabbix/zabbix_agentd.d
    web1: Make sure the zabbix-agent service is running [changed: zabbix-agent.service not running (None), will start; zabbix-agent.service already enabled]
        $ sudo systemctl start zabbix-agent.service
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 4
    ubuntu: Restart zabbix-agent (handler) [changed: zabbix-agent.service already running; zabbix-agent.service will restart]
        $ sudo systemctl restart zabbix-agent.service
    web1: Restart zabbix-agent (handler) [changed: zabbix-agent.service already running; zabbix-agent.service will restart]
        $ sudo systemctl restart zabbix-agent.service"""

CONVERGED_TREE = r"""(root)
  wave 0
    barrier: LsbRelease → {'id': 'Ubuntu', 'description': 'Ubuntu 20.04.6 LTS', 'release': '20.04', 'codename': 'focal'}
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': '8', 'minor': '10', 'release_meta': {'ID': 'rocky', 'NAME': 'Rocky Linux', 'VERSION_ID': '8.10'}}
  wave 1
    web1: RedHat | Install basic repo file (zabbix) [no change: repo file already up to date (/etc/yum.repos.d/zabbix.repo)]
    web1: RedHat | Install basic repo file (zabbix-non-supported) [no change: repo file already up to date (/etc/yum.repos.d/zabbix-non-supported.repo)]
    barrier: FindFiles → ['/etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list']
    barrier: repository setup done → 0 hosts notified
  wave 2
    ubuntu: Debian | Install gpg key [no change: GPG key A14FE591 already in an apt keyring]
    web1: RedHat | Installing zabbix-agent [no change: all packages present]
    ubuntu: Debian | Installing deb repository Ubuntu [no change: apt repo "deb http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" exists]
    web1: RedHat | Enable the service [no change: zabbix-agent.service active state left alone; zabbix-agent.service already enabled]
    ubuntu: Debian | Installing deb-src repository Ubuntu [no change: apt repo "deb-src http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" exists]
    ubuntu: Debian | Installing zabbix-agent [no change: all packages present]
    ubuntu: Debian | Enable the service [no change: zabbix-agent.service active state left alone; zabbix-agent.service already enabled]
    barrier: Collect getenforce output → {'exit_status': 1, 'stdout': '', 'stderr': ''}
    barrier: Collect getenforce output → {'exit_status': 0, 'stdout': 'Enforcing\n', 'stderr': ''}
  wave 3
    ubuntu: Configure zabbix-agent   [no change: content already up to date (/etc/zabbix/zabbix_agentd.conf)]
    web1: Allow zabbix_agent to start (SELinux) [no change: domain 'zabbix_agent_t' is already permissive]
    ubuntu: Create include dir zabbix-agent [no change: directory /etc/zabbix/zabbix_agentd.d already exists]
    web1: Configure zabbix-agent   [no change: content already up to date (/etc/zabbix/zabbix_agentd.conf)]
    ubuntu: Make sure the zabbix-agent service is running [no change: zabbix-agent.service already running; zabbix-agent.service already enabled]
    web1: Create include dir zabbix-agent [no change: directory /etc/zabbix/zabbix_agentd.d already exists]
    web1: Make sure the zabbix-agent service is running [no change: zabbix-agent.service already running; zabbix-agent.service already enabled]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified"""

DRY_PREVIEW_TREE = r"""(root)
  wave 0
    barrier: LsbRelease → unknown until run
    barrier: LinuxDistribution → unknown until run"""


async def test_tree_snapshot(rig, canned_fetch):
    """The whole run as one tree: both families' reads, the checkpoint, handler.

    The two targets interleave through the shared waves -- Ubuntu's ``LsbRelease``
    and RedHat's ``LinuxDistribution`` close wave 0 together, the apt writes and the
    ``.repo`` writes share wave 1 with their families' own reads following. The
    second tree is what a rerun prints: one wave fewer, the handler wave simply
    gone, and no RedHat clean. That last tree is also what ``dry`` deliberately
    refuses to fake (§16.6), so the preview stops at the first barrier.
    """
    inventory, hosts = rig
    first = await run_role(inventory, hosts)
    assert first.tree() == FIRST_PASS_TREE

    for host in hosts.values():
        settle(host)
    second = await run_role(inventory, hosts)
    assert second.tree() == CONVERGED_TREE


async def test_dry_preview_stops_at_the_first_barrier(rig, canned_fetch):
    """The dry pass fetched the key (async factory IO is unconditional) but
    parked at each host's first barrier, so it planned nothing and mutated
    nothing."""
    inventory, hosts = rig
    before = dict(hosts["ubuntu"].remote_files)
    report = await run_role(inventory, hosts, dry=True)
    assert report.tree() == DRY_PREVIEW_TREE
    assert canned_fetch == ["http://repo.zabbix.com/zabbix-official-repo.key"]
    assert hosts["ubuntu"].remote_files == before
    assert hosts["web1"].remote_files == {}
