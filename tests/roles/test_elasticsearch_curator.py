# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``elasticsearch_curator`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, elasticsearch_curator(v), host_factory=...)``. The
factory is plain (non-``async``); the two reads are the per-host
``fact(LinuxDistribution)`` barrier (the Ubuntu 20.04 wheel gate, D6) and the
``fact(server.Home, user=<elevated account>)`` barrier (D2).

The load-bearing assertions are the migration's three shape claims:

* **three waves on either family**, none of them empty but wave 0 -- the
  barrier-only distribution read, then setup + the two pip installs closed by
  the home read, then the directory, the two files with their mode companions
  and the cron entries. There is no fourth wave anywhere: the role ships no
  ``handlers/main.yml``, so no checkpoint and no handler ride.
* **byte-exact ``curator.yml``** -- the file store ends up holding exactly what
  ``copy: content='{{ elasticsearch_curator_yaml }}'`` wrote, including the
  blank line after ``hosts:`` (the ``to_yaml`` filter's own trailing newline)
  and the trailing space an empty ``http_auth`` leaves. The rendering was
  probed against ansible-core's ``Templar`` before these strings were pinned.
* **convergence** -- a second pass against the same persistent hosts reports no
  change anywhere, and drift in one file's mode or the other's content is
  caught by the request that owns it (the ``files.file`` companion of D3 chmods
  a drifted mode; the install re-writes drifted bytes).

Off-target proof: the Alpine host is skipped by the family guard, so it appears
in no wave, in no log line and in no tree row, and none of its seams move. The
same is asserted at the body level for a host the inventory schema would not
even carry, because the guard, not the orchestrator, is what skips it.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.core import Privilege
from reemote.modules.server import Home, LinuxDistribution
from reemote.roles import (
    CuratorCronJob,
    ElasticsearchCuratorVars,
    elasticsearch_curator,
)
from reemote.roles.elasticsearch_curator import (
    ACTION_FILE,
    ACTION_YAML,
    CURATOR_FILE,
    CURATOR_PACKAGE,
    TARGET_FAMILIES,
    curator_plan,
    derive_executable,
    elevated_user,
    needs_wheel,
    render_curator_yaml,
    resolve_directory,
    to_yaml,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, FactRequest, scoped
from tests.simulated_host import SimulatedHost

# --- names, seeds and expected bytes ------------------------------------------

UBUNTU_20 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 20,
    "minor": 4,
    "release_meta": {"VERSION_ID": "20.04", "VERSION_CODENAME": "focal"},
}
UBUNTU_24 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 24,
    "minor": 4,
    "release_meta": {"VERSION_ID": "24.04", "VERSION_CODENAME": "noble"},
}
ROCKY_9 = {"name": "Rocky", "family": "RedHat", "major": 9, "minor": 5, "release_meta": {}}

WHEEL_NAME = "Ensure wheel is installed (Ubuntu 20.04)."
PIP_NAME = "Ensure pip is installed."
CURATOR_PIP_NAME = "Install Elasticsearch Curator via pip."
DEPENDENCY_PIP_NAME = "Install required dependency."
DIRECTORY_NAME = "Ensure configuration directory exists."
CURATOR_WRITE_NAME = (
    "Write curator.yml and action.yml to configuration directory (curator.yml)."
)
ACTION_WRITE_NAME = f"Write curator.yml and action.yml to configuration directory ({ACTION_FILE})."
CURATOR_MODE_NAME = f"Set {CURATOR_FILE} attributes."
ACTION_MODE_NAME = f"Set {ACTION_FILE} attributes."
CRON_NAME = "Run elasticsearch curator actions."
CRON_LOG_NAME = f"Configure cron jobs for Elasticsearch Curator ({CRON_NAME})"
CRON_JOB = "/usr/local/bin/curator ~/.curator/action.yml"

# The curator.yml body ansible-core's ``Templar`` produced from defaults/main.yml
# (probed, then pasted verbatim): the flow-style hosts line, the blank line the
# filter's trailing newline leaves, and the trailing space of the empty auth.
EXPECTED_CURATOR = """---
client:
  hosts: ['localhost:9200']

  url_prefix:
  use_ssl: False
  certificate:
  client_cert:
  client_key:
  ssl_no_validate: False
  http_auth: 
  timeout: 30
  master_only: False
logging:
  loglevel: INFO
  logfile:
  logformat: default
  blacklist: ['elasticsearch', 'urllib3']
"""

# The default cron table, as the crontab module writes it (marker comment first).
EXPECTED_CRON = f"# reemote-name={CRON_NAME}\n0 1 * * * {CRON_JOB}\n"

CURATOR_PATH = f"/root/.curator/{CURATOR_FILE}"
ACTION_PATH = f"/root/.curator/{ACTION_FILE}"
DIRECTORY_PATH = "/root/.curator"


def make_inventory(
    *, drop: tuple[str, ...] = (), **overrides: Any
) -> list[dict[str, Any]]:
    """A three-host inventory: an Ubuntu and a Rocky target, one Alpine skip.

    The role variables ride in each target entry's ``roles`` mapping under
    ``"elasticsearch_curator"``, bound by ``resolve_vars`` with bare field names
    (``http_auth`` there is Ansible's ``elasticsearch_curator_http_auth``); the
    same overrides apply to both targets so the family paths run side by side.
    ``drop`` removes entries so a tree snapshot can carry exactly one target.
    """
    entries: list[dict[str, Any]] = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "ubuntu",
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"elasticsearch_curator": dict(overrides)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "group": "centos",
            "tags": ["rocky_host", "dnf_package_manager"],
            "roles": {"elasticsearch_curator": dict(overrides)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
            "group": "alpine",
        },
    ]
    return [entry for entry in entries if entry["host"] not in drop]


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    ubuntu: dict[str, Any] = UBUNTU_20,
    homes: dict[str, str] | None = None,
    cron: str = "",
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Each target gets its own distribution dict (the inventory's ``family`` never
    answers the ``LinuxDistribution`` fact), a ``root`` home for D2's
    ``~/.curator``, empty package stores, an empty crontab in either table and no
    files -- a stock machine where every request of the first pass is a real
    change. The Alpine host is deliberately left unseeded: it must never be
    consulted.
    """
    distributions = {"ubuntu": ubuntu, "rocky": ROCKY_9}
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if host.name not in distributions:
            hosts[host.name] = host
            continue
        host.linux_distribution = dict(distributions[host.name])
        host.home_directories = homes or {"": "/home/admin", "root": "/root"}
        host.apt_packages = {}
        host.apt_sources = []
        host.packages = {}
        host.pip_packages = {}
        # Every request of this role elevates (D1), so the table the role reads
        # and writes is the elevated one (#86); the login user's table is left
        # empty and asserted untouched where that matters.
        host.elevated_crontab_text = cron
        host.directory_stats = {}
        host.file_stats = {}
        host.remote_files = {}
        host.existing_files = set()
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(ElasticsearchCuratorVars, "elasticsearch_curator", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = elasticsearch_curator(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def host_log(report: Any, host: str) -> dict[str, Any]:
    """One host's log entries of one pass, keyed by request name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def request_names(report: Any, host: str) -> list[str]:
    """One host's applied request names, in wave/issue order."""
    return [
        record.log.name
        for record in report.records
        if record.host == host and record.log is not None
    ]


def request_kwargs(report: Any, host: str, name: str) -> dict:
    """The forwarded keyword arguments of the planned request *name* on *host*."""
    record = next(
        record
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record for the shape assertion.

    A speculatively-added ``checkpoint``/``act``/``control`` barrier shows up as
    a distinct label and breaks the shape test rather than hiding (§18.12).
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls, barrier.name)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def barriers(report: Any, host: str) -> list[tuple]:
    """One host's ordered ``(wave, kind)`` barrier list for one pass."""
    return [
        (record.wave, _kind(record.barrier))
        for record in report.records
        if record.host == host and record.barrier is not None
    ]


def waves_with_requests(report: Any, host: str) -> set[int]:
    """The wave numbers that carried at least one applied request for *host*."""
    return {
        record.wave
        for record in report.records
        if record.host == host and record.log is not None
    }


# --- the first pass installs, configures and schedules ------------------------


async def test_ubuntu_first_pass_installs_and_configures():
    """The whole apt path: wheel gate, pip package, two installs, config, cron."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # setup-Debian.yml, both tasks, in the file's order (D6).
    assert host.apt_packages["python3-wheel"] == [""]
    assert host.apt_packages["python3-pip"] == [""]
    # tasks/main.yml's two pip installs (D8 keeps argparse, verbatim).
    assert host.pip_packages == {CURATOR_PACKAGE: "", "argparse": ""}
    # The configuration directory at 0755 and both files at 0644.
    assert host.directory_stats[DIRECTORY_PATH]["mode"] == 755
    assert host.file_stats[CURATOR_PATH]["mode"] == 644
    assert host.file_stats[ACTION_PATH]["mode"] == 644
    # The rendered content, byte for byte (D9) and the static action.yml.
    assert host.remote_files[CURATOR_PATH] == EXPECTED_CURATOR.encode()
    assert host.remote_files[ACTION_PATH] == ACTION_YAML.encode()
    # The default cron entry, marker comment and schedule included (D5), in
    # root's table -- D1's elevation decides *which* crontab, read and write
    # alike (#86). The connecting user's own table is left alone.
    assert host.elevated_crontab_text == EXPECTED_CRON
    assert host.crontab_text == ""

    log = host_log(report, "ubuntu")
    assert set(log) == {
        WHEEL_NAME,
        PIP_NAME,
        CURATOR_PIP_NAME,
        DEPENDENCY_PIP_NAME,
        DIRECTORY_NAME,
        CURATOR_WRITE_NAME,
        ACTION_WRITE_NAME,
        CURATOR_MODE_NAME,
        ACTION_MODE_NAME,
        CRON_LOG_NAME,
    }
    installs = [name for name in log if name not in (CURATOR_MODE_NAME, ACTION_MODE_NAME)]
    assert all(log[name].changed for name in installs)
    # The mode companions report no change on a fresh install: files.install
    # already chmodded (D3 keeps them for drift, not for the happy path).
    assert not log[CURATOR_MODE_NAME].changed
    assert not log[ACTION_MODE_NAME].changed


async def test_redhat_first_pass_installs_with_epel():
    """setup-RedHat.yml: the dnf task with ``enablerepo: epel``, no wheel gate."""
    inventory = make_inventory(drop=("ubuntu",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert host.packages["python3-pip"] == [""]
    # The Debian-only wheel task is not carried over to the RedHat branch.
    assert WHEEL_NAME not in host_log(report, "rocky")
    assert request_kwargs(report, "rocky", PIP_NAME)["enable_repos"] == ("epel",)
    assert host.remote_files[CURATOR_PATH] == EXPECTED_CURATOR.encode()
    assert host.elevated_crontab_text == EXPECTED_CRON
    assert host.pip_packages == {CURATOR_PACKAGE: "", "argparse": ""}


async def test_every_request_elevates():
    """Upstream's play-level ``become`` became an explicit ``sudo=True`` (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    records = [
        record for record in report.records if record.planned is not None
    ]
    assert records, "the pass planned no requests"
    privileged = {
        record.planned.request.name: record.planned.request.sudo
        for record in records
    }
    assert set(privileged.values()) == {Privilege.ON}, privileged


# --- the wave shape (design doc section 7.2) ----------------------------------


async def test_three_waves_with_two_reads_on_both_families():
    """Wave 0 is the barrier-only distribution read; wave 1 closes on ``Home``."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barriers(report, "ubuntu") == [
        (0, ("fact", LinuxDistribution, "distribution")),
        (1, ("fact", Home, "elevated home")),
    ]
    assert barriers(report, "rocky") == [
        (0, ("fact", LinuxDistribution, "distribution")),
        (1, ("fact", Home, "elevated home")),
    ]
    # Requests only in waves 1 and 2 -- wave 0 carries the read alone, and no
    # third barrier (no handler, no checkpoint) exists anywhere.
    assert waves_with_requests(report, "ubuntu") == {1, 2}
    assert waves_with_requests(report, "rocky") == {1, 2}


async def test_request_order_within_the_waves():
    """The role's own ordering holds inside a wave: setup, installs, config, cron."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_names(report, "ubuntu") == [
        WHEEL_NAME,
        PIP_NAME,
        CURATOR_PIP_NAME,
        DEPENDENCY_PIP_NAME,
        DIRECTORY_NAME,
        CURATOR_WRITE_NAME,
        CURATOR_MODE_NAME,
        ACTION_WRITE_NAME,
        ACTION_MODE_NAME,
        CRON_LOG_NAME,
    ]
    # The one ``copy`` task's two items stay in item order (D4).
    assert request_names(report, "ubuntu").index(CURATOR_WRITE_NAME) < request_names(
        report, "ubuntu"
    ).index(ACTION_WRITE_NAME)


# --- the pinned wave trees ----------------------------------------------------

# Pinned from a real simulated run (``dist/ec_trees2.py``), pasted verbatim with
# the single-target inventory. The Ubuntu tree carries the wheel request, the
# Ubuntu-24 tree has none of it, and the Rocky tree trades the two apt lines for
# one dnf line. ``/tmp/reemote-install-*`` spool directories are keyed by
# destination, so they are stable enough to pin.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: distribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 20, 'minor': 4, 'release_meta': {'VERSION_ID': '20.04', 'VERSION_CODENAME': 'focal'}}
  wave 1
    ubuntu: Ensure wheel is installed (Ubuntu 20.04). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-wheel
    ubuntu: Ensure pip is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-pip
    ubuntu: Install Elasticsearch Curator via pip. [changed: 1 package(s) to install]
        $ sudo pip3 install elasticsearch-curator
    ubuntu: Install required dependency. [changed: 1 package(s) to install]
        $ sudo pip3 install argparse
    barrier: elevated home → /root
  wave 2
    ubuntu: Ensure configuration directory exists. [changed: /root/.curator missing, will create]
        $ sudo mkdir -p /root/.curator
        $ sudo chmod 755 /root/.curator
    ubuntu: Write curator.yml and action.yml to configuration directory (curator.yml). [changed: content /root/.curator/curator.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-83714963cd2bb037/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-83714963cd2bb037/content /root/.curator/curator.yml && chmod 644 /root/.curator/curator.yml && rm -rf /tmp/reemote-install-83714963cd2bb037'
    ubuntu: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (action.yml). [changed: content /root/.curator/action.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-5c4a732d1abb09a1/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-5c4a732d1abb09a1/content /root/.curator/action.yml && chmod 644 /root/.curator/action.yml && rm -rf /tmp/reemote-install-5c4a732d1abb09a1'
    ubuntu: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    ubuntu: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [changed: crontab entry /usr/local/bin/curator ~/.curator/action.yml absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c51d8a264e81581d/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-c51d8a264e81581d/crontab && rm -rf /tmp/reemote-crontab-c51d8a264e81581d'"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    barrier: distribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 20, 'minor': 4, 'release_meta': {'VERSION_ID': '20.04', 'VERSION_CODENAME': 'focal'}}
  wave 1
    ubuntu: Ensure wheel is installed (Ubuntu 20.04). [no change: all packages present]
    ubuntu: Ensure pip is installed. [no change: all packages present]
    ubuntu: Install Elasticsearch Curator via pip. [no change: all packages present]
    ubuntu: Install required dependency. [no change: all packages present]
    barrier: elevated home → /root
  wave 2
    ubuntu: Ensure configuration directory exists. [no change: directory /root/.curator already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (curator.yml). [no change: content already up to date (/root/.curator/curator.yml)]
    ubuntu: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (action.yml). [no change: content already up to date (/root/.curator/action.yml)]
    ubuntu: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    ubuntu: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [no change: crontab entry /usr/local/bin/curator ~/.curator/action.yml already up to date]"""

UBUNTU_24_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: distribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {'VERSION_ID': '24.04', 'VERSION_CODENAME': 'noble'}}
  wave 1
    ubuntu: Ensure pip is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-pip
    ubuntu: Install Elasticsearch Curator via pip. [changed: 1 package(s) to install]
        $ sudo pip3 install elasticsearch-curator
    ubuntu: Install required dependency. [changed: 1 package(s) to install]
        $ sudo pip3 install argparse
    barrier: elevated home → /root
  wave 2
    ubuntu: Ensure configuration directory exists. [changed: /root/.curator missing, will create]
        $ sudo mkdir -p /root/.curator
        $ sudo chmod 755 /root/.curator
    ubuntu: Write curator.yml and action.yml to configuration directory (curator.yml). [changed: content /root/.curator/curator.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-83714963cd2bb037/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-83714963cd2bb037/content /root/.curator/curator.yml && chmod 644 /root/.curator/curator.yml && rm -rf /tmp/reemote-install-83714963cd2bb037'
    ubuntu: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    ubuntu: Write curator.yml and action.yml to configuration directory (action.yml). [changed: content /root/.curator/action.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-5c4a732d1abb09a1/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-5c4a732d1abb09a1/content /root/.curator/action.yml && chmod 644 /root/.curator/action.yml && rm -rf /tmp/reemote-install-5c4a732d1abb09a1'
    ubuntu: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    ubuntu: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [changed: crontab entry /usr/local/bin/curator ~/.curator/action.yml absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c51d8a264e81581d/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-c51d8a264e81581d/crontab && rm -rf /tmp/reemote-crontab-c51d8a264e81581d'"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: distribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 5, 'release_meta': {}}
  wave 1
    rocky: Ensure pip is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel python3-pip
    rocky: Install Elasticsearch Curator via pip. [changed: 1 package(s) to install]
        $ sudo pip3 install elasticsearch-curator
    rocky: Install required dependency. [changed: 1 package(s) to install]
        $ sudo pip3 install argparse
    barrier: elevated home → /root
  wave 2
    rocky: Ensure configuration directory exists. [changed: /root/.curator missing, will create]
        $ sudo mkdir -p /root/.curator
        $ sudo chmod 755 /root/.curator
    rocky: Write curator.yml and action.yml to configuration directory (curator.yml). [changed: content /root/.curator/curator.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-83714963cd2bb037/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-83714963cd2bb037/content /root/.curator/curator.yml && chmod 644 /root/.curator/curator.yml && rm -rf /tmp/reemote-install-83714963cd2bb037'
    rocky: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    rocky: Write curator.yml and action.yml to configuration directory (action.yml). [changed: content /root/.curator/action.yml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-5c4a732d1abb09a1/content
        $ sudo sh -c 'mkdir -p /root/.curator && cp /tmp/reemote-install-5c4a732d1abb09a1/content /root/.curator/action.yml && chmod 644 /root/.curator/action.yml && rm -rf /tmp/reemote-install-5c4a732d1abb09a1'
    rocky: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    rocky: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [changed: crontab entry /usr/local/bin/curator ~/.curator/action.yml absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c51d8a264e81581d/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-c51d8a264e81581d/crontab && rm -rf /tmp/reemote-crontab-c51d8a264e81581d'"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    barrier: distribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 5, 'release_meta': {}}
  wave 1
    rocky: Ensure pip is installed. [no change: all packages present]
    rocky: Install Elasticsearch Curator via pip. [no change: all packages present]
    rocky: Install required dependency. [no change: all packages present]
    barrier: elevated home → /root
  wave 2
    rocky: Ensure configuration directory exists. [no change: directory /root/.curator already exists]
    rocky: Write curator.yml and action.yml to configuration directory (curator.yml). [no change: content already up to date (/root/.curator/curator.yml)]
    rocky: Set curator.yml attributes. [no change: file /root/.curator/curator.yml already exists]
    rocky: Write curator.yml and action.yml to configuration directory (action.yml). [no change: content already up to date (/root/.curator/action.yml)]
    rocky: Set action.yml attributes. [no change: file /root/.curator/action.yml already exists]
    rocky: Configure cron jobs for Elasticsearch Curator (Run elasticsearch curator actions.) [no change: crontab entry /usr/local/bin/curator ~/.curator/action.yml already up to date]"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: distribution → unknown until run"""


async def test_tree_snapshot_ubuntu():
    """The Ubuntu stream as one tree, first pass and converged: three waves."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree() == UBUNTU_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree() == UBUNTU_CONVERGED_TREE
    assert not changed_entries(second)


async def test_tree_snapshot_ubuntu_24_skips_the_wheel_wave_line():
    """A 24.04 host gets the identical tree minus the ``python3-wheel`` request."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory, ubuntu=UBUNTU_24)
    report = await run_role(inventory, hosts)

    assert report.tree() == UBUNTU_24_FIRST_PASS_TREE
    assert WHEEL_NAME not in host_log(report, "ubuntu")
    assert "python3-wheel" not in hosts["ubuntu"].apt_packages


async def test_tree_snapshot_redhat():
    """The Rocky stream: one dnf line where Ubuntu has two apt lines."""
    inventory = make_inventory(drop=("ubuntu",))
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree() == ROCKY_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree() == ROCKY_CONVERGED_TREE
    assert not changed_entries(second)


async def test_tree_snapshot_dry_preview():
    """The dry pass stops *at* the wave-0 barrier: the tree is the bare read."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree() == DRY_PREVIEW_TREE
    # Nothing was applied anywhere: the body's every path is built on the read.
    assert not hosts["ubuntu"].apt_packages
    assert not hosts["ubuntu"].remote_files
    assert hosts["ubuntu"].crontab_text == ""
    assert hosts["ubuntu"].elevated_crontab_text == ""


# --- idempotence and drift ----------------------------------------------------


async def test_second_pass_changes_nothing_on_either_family():
    """The migration's central claim: a converged host re-runs with no change."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)

    assert not changed_entries(second)
    # The table is not rewritten and the files are not re-uploaded. The second
    # pass *reads* the elevated table the first pass wrote, which is what lets
    # it converge (#86).
    assert hosts["ubuntu"].elevated_crontab_text == EXPECTED_CRON
    assert hosts["ubuntu"].remote_files[CURATOR_PATH] == EXPECTED_CURATOR.encode()


async def test_mode_drift_is_converged_by_the_companion():
    """Why D3 pairs the install with ``files.file``: install compares content only."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].file_stats[CURATOR_PATH]["mode"] = 600

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log[CURATOR_MODE_NAME].changed
    assert "chmod" in log[CURATOR_MODE_NAME].reason
    # The install itself still reports no change -- content matched all along.
    assert not log[CURATOR_WRITE_NAME].changed
    assert hosts["ubuntu"].file_stats[CURATOR_PATH]["mode"] == 644


async def test_content_drift_is_reinstalled():
    """Hand-edited action.yml bytes come back on the next pass."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].remote_files[ACTION_PATH] = b"drift\n"

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log[ACTION_WRITE_NAME].changed
    assert "differs" in log[ACTION_WRITE_NAME].reason
    assert hosts["ubuntu"].remote_files[ACTION_PATH] == ACTION_YAML.encode()


# --- the variables ------------------------------------------------------------


def test_defaults_are_upstreams_defaults():
    """``defaults/main.yml`` verbatim, ``default(omit)`` knobs included."""
    hv = ElasticsearchCuratorVars()

    assert hv.version == ""
    assert hv.config_directory == "~/.curator"
    assert hv.hosts == ("localhost:9200",)
    assert hv.http_auth == ""
    assert hv.pip_package == "python3-pip"
    assert hv.pip_executable == ""
    # The task reads it although defaults/main.yml never defines it (D7).
    assert hv.pip_extra_args == ""
    assert hv.cron_jobs == (
        CuratorCronJob(name=CRON_NAME, job=CRON_JOB, minute=0, hour=1),
    )
    assert hv.action_yaml == ACTION_YAML
    assert "hosts: {{ elasticsearch_curator_hosts | to_yaml }}" in hv.yaml


def test_inventory_binds_bare_field_names_under_the_role_prefix():
    """``elasticsearch_curator_http_auth`` in Ansible is ``http_auth`` here."""
    inventory = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10", "username": "admin"},
            "roles": {
                "elasticsearch_curator": {
                    "http_auth": "curator:secret",
                    "hosts": ["a:9200", "b:9200"],
                    "config_directory": "/etc/curator",
                    "cron_jobs": [{"name": "nightly", "job": "curator --dry-run"}],
                }
            },
        }
    ]
    hv = resolve_vars(ElasticsearchCuratorVars, "elasticsearch_curator", inventory).for_host(
        SimulatedHost.from_inventory(inventory[0])
    )

    assert hv.http_auth == "curator:secret"
    assert hv.hosts == ("a:9200", "b:9200")
    assert hv.config_directory == "/etc/curator"
    # A mapping list entry arrives as the model, its unset fields ``None`` (D5).
    assert hv.cron_jobs == (CuratorCronJob(name="nightly", job="curator --dry-run"),)


def test_lists_normalize_to_tuples():
    """Every sequence is a tuple, so the frozen model stays hashable (§ rule 8)."""
    hv = ElasticsearchCuratorVars(
        hosts=["a:9200", "b:9200"],
        cron_jobs=[{"name": "one", "job": "curator one", "minute": [0, 30]}],
    )
    assert isinstance(hv.hosts, tuple)
    assert isinstance(hv.cron_jobs, tuple)
    assert hv.cron_jobs[0].minute == (0, 30)


def test_invalid_variables_are_rejected_before_any_host_is_contacted():
    """The model's validators: empty paths, empty host entries, bad states."""
    with pytest.raises(ValidationError, match="non-empty"):
        ElasticsearchCuratorVars(config_directory="")
    with pytest.raises(ValidationError, match="non-empty"):
        ElasticsearchCuratorVars(hosts=[""])
    with pytest.raises(ValidationError, match="state"):
        ElasticsearchCuratorVars(
            cron_jobs=[{"name": "x", "job": "y", "state": "enabled"}]
        )
    with pytest.raises(ValidationError):
        ElasticsearchCuratorVars(bogus=1)


def test_unknown_inventory_key_is_a_role_vars_error():
    """A typo in the inventory is reported as such, not silently ignored."""
    inventory = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10", "username": "admin"},
            "roles": {"elasticsearch_curator": {"http_uth": "a:b"}},
        }
    ]
    with pytest.raises(RoleVarsError):
        resolve_vars(ElasticsearchCuratorVars, "elasticsearch_curator", inventory)


# --- the pure helpers ---------------------------------------------------------


def test_derive_executable_matches_the_defaults_jinja_expression():
    """``pip3 if pip_package.startswith('python3') else pip`` (D7)."""
    assert derive_executable("python3-pip") == "pip3"
    assert derive_executable("python-pip") == "pip"


def test_needs_wheel_is_the_role_when_clause():
    """Both halves of the Ubuntu-20 gate, string-compared like Ansible's (D6)."""
    assert needs_wheel(UBUNTU_20)
    assert not needs_wheel(UBUNTU_24)
    assert not needs_wheel(ROCKY_9)
    # A host that reports no version never matches, exactly as ``== '20'`` did.
    assert not needs_wheel({"name": "Ubuntu", "major": None})
    assert not needs_wheel({})


def test_resolve_directory_expands_only_a_leading_tilde():
    """Absolute paths pass through; ``~`` and ``~/…`` take the gathered home (D2)."""
    assert resolve_directory("/etc/curator", "/root") == "/etc/curator"
    assert resolve_directory("~/.curator", "/root") == "/root/.curator"
    assert resolve_directory("~", "/root") == "/root"
    # ``~user`` is not the role's shape, and an unresolvable home fails loudly.
    with pytest.raises(ValueError, match="elevated user is unknown"):
        resolve_directory("~/.curator", None)
    # An absolute path needs no home at all.
    assert resolve_directory("/etc/curator", None) == "/etc/curator"


def test_to_yaml_is_ansibles_flow_style_dump():
    """``to_yaml`` = PyYAML with ``default_flow_style=None`` and its newline (D9)."""
    assert to_yaml(["localhost:9200"]) == "['localhost:9200']\n"
    assert to_yaml(["a:9200", "b:9200"]) == "['a:9200', 'b:9200']\n"


def test_render_curator_yaml_carries_the_interpolations():
    """The two holes of the template: the hosts list and the bare auth string."""
    rendered = render_curator_yaml(
        ElasticsearchCuratorVars().yaml, ("a:9200", "b:9200"), "curator:secret"
    )
    assert "  hosts: ['a:9200', 'b:9200']\n\n" in rendered
    assert "  http_auth: curator:secret\n" in rendered
    # The default pair leaves the blank line and the trailing space.
    assert render_curator_yaml(
        ElasticsearchCuratorVars().yaml, ("localhost:9200",), ""
    ) == EXPECTED_CURATOR


def test_curator_plan_freezes_the_resolved_targets():
    """Everything but the directory is decided before a request is built."""
    plan = curator_plan(ElasticsearchCuratorVars(), UBUNTU_20, "Ubuntu")
    assert (plan.wheel, plan.epel) == (True, False)
    assert plan.executable == "pip3"
    assert plan.curator_spec == CURATOR_PACKAGE
    assert plan.extra_install_args is None
    assert plan.curator_content == EXPECTED_CURATOR
    assert plan.action_content == ACTION_YAML

    pinned = curator_plan(
        ElasticsearchCuratorVars(
            version="5.8.4", pip_extra_args="--break-system-packages"
        ),
        UBUNTU_24,
        "Ubuntu",
    )
    assert (pinned.wheel, pinned.epel) == (False, False)
    assert pinned.curator_spec == f"{CURATOR_PACKAGE}==5.8.4"
    assert pinned.extra_install_args == "--break-system-packages"

    rh = curator_plan(ElasticsearchCuratorVars(), ROCKY_9, "RedHat")
    assert (rh.wheel, rh.epel) == (False, True)


def test_elevated_user_follows_the_inventory_privilege():
    """The run-as account comes from the inventory, never from an operation (D1)."""
    plain = SimulatedHost.from_inventory(
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10", "username": "admin"},
        }
    )
    assert elevated_user(plain) == "root"

    def user_for(privilege: dict[str, Any]) -> str:
        entry = {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10", "username": "admin"},
            "privilege": privilege,
        }
        return elevated_user(SimulatedHost.from_inventory(entry))

    assert user_for({"method": "sudo", "sudo_user": "deployer"}) == "deployer"
    assert user_for({"method": "su", "su_user": "postgres"}) == "postgres"


# --- request-level knobs ------------------------------------------------------


async def test_pip_knobs_reach_the_requests():
    """The pin, the derived executable, the explicit override and extra args (D7)."""
    inventory = make_inventory(
        drop=("ubuntu",),
        version="5.8.4",
        pip_extra_args="--break-system-packages",
        pip_executable="/opt/venv/bin/pip",
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    curator = request_kwargs(report, "rocky", CURATOR_PIP_NAME)
    assert curator["packages"] == (f"{CURATOR_PACKAGE}==5.8.4",)
    assert curator["pip"] == "/opt/venv/bin/pip"
    assert curator["extra_install_args"] == "--break-system-packages"
    # The argparse task passes no ``extra_args`` upstream, so neither does D8.
    dependency = request_kwargs(report, "rocky", DEPENDENCY_PIP_NAME)
    assert dependency["packages"] == ("argparse",)
    assert dependency["pip"] == "/opt/venv/bin/pip"
    assert "extra_install_args" not in dependency


async def test_derived_executable_is_used_when_none_is_given():
    """The default ``pip_package`` is ``python3-pip``, so the default is ``pip3``."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, "ubuntu", CURATOR_PIP_NAME)["pip"] == "pip3"
    # The omitted ``default(omit)`` arrives as no pin and no extra args at all.
    curator = request_kwargs(report, "ubuntu", CURATOR_PIP_NAME)
    assert curator["extra_install_args"] is None
    assert curator["packages"] == (CURATOR_PACKAGE,)


async def test_absolute_config_directory_lands_verbatim():
    """An absolute ``config_directory`` is used as-is (D2), the read still runs."""
    inventory = make_inventory(drop=("rocky",), config_directory="/etc/curator")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert sorted(hosts["ubuntu"].remote_files) == [
        "/etc/curator/action.yml",
        "/etc/curator/curator.yml",
    ]
    assert list(hosts["ubuntu"].directory_stats) == ["/etc/curator"]


async def test_tilde_follows_the_elevated_account():
    """The ``~`` resolves against the D1 account, which is whose crontab it is."""
    inventory = make_inventory(drop=("rocky",))
    inventory[0]["privilege"] = {"method": "sudo", "sudo_user": "deployer"}
    hosts = make_hosts(
        inventory, homes={"": "/home/admin", "deployer": "/home/deployer"}
    )
    await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    assert sorted(host.remote_files) == [
        "/home/deployer/.curator/action.yml",
        "/home/deployer/.curator/curator.yml",
    ]
    # The job's own ``~`` stays literal: cron resolves it as the table owner's
    # -- and the owner is the elevated account, whose table this is (D1, #86).
    assert host.elevated_crontab_text == EXPECTED_CRON


async def test_unresolvable_home_fails_before_the_configuration_wave():
    """No half-written config: the raise lands before wave 2 is built (D2)."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory, homes={"": "/home/admin"})

    with pytest.raises(ValueError, match="elevated user is unknown"):
        await run_role(inventory, hosts)

    # The install wave still ran (it preceded the read); nothing after it did.
    host = hosts["ubuntu"]
    assert host.pip_packages == {CURATOR_PACKAGE: "", "argparse": ""}
    assert not host.remote_files
    assert host.elevated_crontab_text == ""


async def test_custom_template_renders_with_only_to_yaml():
    """A caller's own ``elasticsearch_curator_yaml`` is rendered the same way (D9)."""
    template = (
        "hosts: {{ elasticsearch_curator_hosts | to_yaml }}\n"
        "auth: {{ elasticsearch_curator_http_auth }}\n"
    )
    inventory = make_inventory(drop=("rocky",), yaml=template, hosts=["only:9200"])
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].remote_files[CURATOR_PATH] == (
        b"hosts: ['only:9200']\n\nauth: \n"
    )


async def test_undefined_variable_in_a_custom_template_raises():
    """``StrictUndefined`` turns a caller's typo into an error, not an empty hole."""
    inventory = make_inventory(drop=("rocky",), yaml="x: {{ nope }}\n")
    hosts = make_hosts(inventory)

    with pytest.raises(Exception, match="undefined"):
        await run_role(inventory, hosts)
    assert not hosts["ubuntu"].remote_files


# --- cron jobs ---------------------------------------------------------------


async def test_bare_job_gets_the_star_schedule():
    """A field the item omits is ``*``, the same answer ``default('*')`` gave."""
    inventory = make_inventory(
        drop=("rocky",), cron_jobs=[{"name": "bare", "job": "curator --help"}]
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].elevated_crontab_text == (
        "# reemote-name=bare\n* * * * * curator --help\n"
    )


async def test_every_schedule_field_and_multiples():
    """``day``/``weekday`` become ``day_of_month``/``day_of_week``; lists are sets."""
    inventory = make_inventory(
        drop=("rocky",),
        cron_jobs=[
            {
                "name": "full",
                "job": "curator x",
                "minute": [0, 30],
                "hour": 4,
                "day": 1,
                "weekday": [1, 2],
                "month": 6,
            }
        ],
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].elevated_crontab_text == (
        "# reemote-name=full\n0,30 4 1 6 1,2 curator x\n"
    )


async def test_absent_state_removes_the_entry():
    """``state: absent`` is ``present=False``, and the marker is the identity (D5)."""
    inventory = make_inventory(
        drop=("rocky",),
        cron_jobs=[{"name": CRON_NAME, "job": CRON_JOB, "minute": 0, "hour": 1, "state": "absent"}],
    )
    hosts = make_hosts(inventory, cron=EXPECTED_CRON)
    report = await run_role(inventory, hosts)

    # Absence removes the entry from the table the request manages, the same one
    # the presence pass wrote (#86).
    assert hosts["ubuntu"].elevated_crontab_text == ""
    assert host_log(report, "ubuntu")[CRON_LOG_NAME].changed


async def test_jobs_are_written_in_the_configured_order():
    """The ``with_items`` loop became one request per entry, in order (D5)."""
    inventory = make_inventory(
        drop=("rocky",),
        cron_jobs=[
            {"name": "first", "job": "curator one"},
            {"name": "second", "job": "curator two", "hour": 5},
        ],
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    names = [
        name
        for name in request_names(report, "ubuntu")
        if name.startswith("Configure cron jobs")
    ]
    assert names == [
        "Configure cron jobs for Elasticsearch Curator (first)",
        "Configure cron jobs for Elasticsearch Curator (second)",
    ]
    table = hosts["ubuntu"].elevated_crontab_text
    assert table.index("# reemote-name=first") < table.index("# reemote-name=second")


# --- the family guard ---------------------------------------------------------


async def test_alpine_host_is_never_contacted():
    """No requests, no barriers, no log lines and no tree rows for Alpine (rule 7)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["db1"].apk_packages = {}
    report = await run_role(inventory, hosts)

    assert "db1" not in report.tree()
    assert [record for record in report.records if record.host == "db1"] == []
    assert [entry for entry in report.merged().log if entry.host == "db1"] == []
    assert hosts["db1"].apk_packages == {}
    assert hosts["db1"].crontab_text == ""
    assert hosts["db1"].elevated_crontab_text == ""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")


async def test_guard_returns_before_the_first_yield():
    """The body of an off-target host is exhausted by the guard alone (rule 7).

    Driven directly, because the orchestrator validates the inventory up front:
    the guard, not ``run_waves``, is what skips the host.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(ElasticsearchCuratorVars, "elasticsearch_curator", inventory)

    body = elasticsearch_curator(v)(hosts["db1"])
    with pytest.raises(StopIteration) as stop:
        next(body)
    # The guard returns on the family test itself, before any variable is read
    # and before a single ``yield``: no item at all, so no outputs either.
    assert stop.value.args == ()


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on every path, skip included."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(ElasticsearchCuratorVars, "elasticsearch_curator", inventory)
    captured: dict[str, Any] = {}

    def parent(host: SimulatedHost):
        outputs = yield from scoped(
            "elasticsearch_curator", elasticsearch_curator(v)
        )(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "rocky": None, "db1": None}
    assert "elasticsearch_curator" in report.tree()
