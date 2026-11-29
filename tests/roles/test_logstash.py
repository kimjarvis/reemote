# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``logstash`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, logstash(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable or a frozen constant --
so it is called, not awaited. Both key paths -- the Ubuntu ``files.download``
fetch and the RedHat ``control(files.fetch_url)`` barrier -- ride the same
``_fetch_url_bytes`` stub the elasticsearch/kubectl tests use.

The load-bearing assertion is the migration's shape claim per family. The
Ubuntu stream leads with the request wave (setup-Debian, the package, the
user task, the rendered config installs and their metadata companions, the
five shipped filter files, the syslog input and -- when the SSL pair is set --
the ``secure`` stage), closed by ``checkpoint("configure done")``. Then come
the two ``logstash-plugin`` ``act`` barriers the role's ``command`` tasks
become (D6, D7): the ``list`` read *every* pass, and one ``install`` per
missing plugin. Finally the ``service`` task and the restart handler, in the
role's own flush-at-play-end order -- service first, handler last. The RedHat
stream leads with one ``control`` barrier closing an empty wave 0 (the
``repo_epel`` shape), then runs the same checkpoint/act/tail structure one wave
later.

The act barriers are why the converged rerun is *quieter* here than in the
elasticsearch role: an ``act`` produces no report entry, so a fully converged
Ubuntu host with its plugins already listed changes **nothing** on the second
pass and the handler never appears -- the port-wait-always-changed exception
this role has no equivalent of. The plugin installs feed the notification set
*synthetically* (``notified | {host.name}``, D7), which the
``test_missing_plugin_installs_notify_without_a_log_entry`` case isolates: a
converged host whose configs stay put but whose plugin list is emptied still
restarts, and no config line is changed.

**What the second pass reads is maintained by the simulation itself**, with a
documented seam per family: ``install_apt_packages``/``install_packages`` keep
the package rows, ``install_apt_repo_file``/``install_repo_file`` the
sources.list bytes and the ``.repo`` file, the ``SystemctlCommand`` arms the
service state and enablement, the ``usermod`` the ``adm`` group addition, and
the files mutators the key and every config with full stat rows. Two bridges
are what no simulated command can create: the canned key bytes behind the
fetch stub, and on RedHat the ``rpm_gpg_keys`` entry's *keyid* -- the
``rpm --import`` stub keys itself by content hash (no OpenPGP parsing), so the
convergence test rewrites the entry to the pinned ``ELASTIC_KEY_ID`` between
passes, which is what a real rpmdb records (D9). The plugin ``list``/``install``
answers ride ``host.shell_results``, keyed by the exact ``sudo``-prefixed
shell the ``act`` renders.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import CommandError, run_waves
from reemote.modules.files import files as files_module
from reemote.roles import LogstashVars, logstash
from reemote.roles.logstash import (
    BEATS_PATH,
    CONF_DIR,
    CONF_GROUP,
    CONF_MODE,
    CONF_USER,
    DEPENDENCIES,
    ELASTIC_KEY_ID,
    FILTER_FILES,
    KEY_MODE,
    KEY_PATH,
    KEY_URL,
    NOTIFY_RESTART,
    OUTPUT_PATH,
    REPO_URL_BASE,
    SERVICE,
    SOURCES_PATH,
    SYSLOG_PATH,
    TARGET_FAMILIES,
    USER_GROUP,
    USER_GROUPS,
    USER_NAME,
    LogstashPlan,
    logstash_plan,
    missing_plugins,
    plugin_install_command,
    plugin_list_command,
    render_beats_input,
    render_elasticsearch_output,
    render_local_syslog,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import (
    ActionRequest,
    CheckpointRequest,
    ControlRequest,
    FactRequest,
)
from tests.simulated_host import SimulatedHost

#: The handler request keeps ``restart_handler``'s default label, not a name of
#: the role's own -- the notification is read from the notifying request names.
HANDLER_NAME = "Restart logstash (handler)"
START_NAME = "Ensure Logstash is started and enabled on boot"

#: The Debian setup wave in yield order (``setup-Debian.yml``'s five tasks).
INSTALL_NAMES = (
    "Ensure required dependencies are installed",
    "Add Elasticsearch apt key",
    "Add Logstash repository",
    "Install Logstash",
    "Add Logstash user to adm group",
)

#: ``config.yml`` at the defaults (``setup_default_config`` on,
#: ``monitor_local_syslog`` on, SSL off): the two template pairs, the five
#: shipped filter pairs and the local-syslog pair, all notifying (D3, D4).
CONFIGURE_NAMES = (
    "Create beats input configuration",
    "Set beats input configuration attributes",
    "Create elasticsearch output configuration",
    "Set elasticsearch output configuration attributes",
    *(
        name
        for filename, _ in FILTER_FILES
        for name in (
            f"Create Logstash filter {filename}",
            f"Set {filename} attributes",
        )
    ),
    "Create Logstash configuration file for local syslog",
    "Set local syslog configuration attributes",
)

#: The full Ubuntu first-pass log order: the request wave, then the
#: flush-at-play-end tail (service task, then handler). The two ``act``
#: barriers in between emit nothing.
FIRST_PASS_ORDER = [*INSTALL_NAMES, *CONFIGURE_NAMES, START_NAME, HANDLER_NAME]

#: Canned armored-key bytes the ``files.download``/``fetch_url`` stub returns.
FAKE_KEY = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"elasticsearch-canned-armored-key\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)

#: The repo line the default ``7.x`` channel renders, appended to
#: ``/etc/apt/sources.list`` (D2).
REPO_LINE = f"deb {REPO_URL_BASE}/7.x/apt stable main"

#: The RedHat install names (``setup-RedHat.yml``'s three tasks -- no user
#: task on this family).
REDHAT_INSTALL_NAMES = (
    "Add Elasticsearch GPG key",
    "Add Logstash repository",
    "Install Logstash",
)

#: ``dnf.repo``'s constructed file for the default ``7.x`` channel (D10).
REPO_FILE_PATH = "/etc/yum.repos.d/logstash-7.x.repo"
EXPECTED_REPO_TEXT = (
    "[logstash-7.x]\n"
    "name=Elastic repository for 7.x packages\n"
    f"baseurl={REPO_URL_BASE}/7.x/yum\n"
    "enabled=1\n"
    "gpgcheck=1\n"
    f"gpgkey={KEY_URL}\n"
)

#: The three rendered configs, byte-for-byte against an upstream ``.j2`` render
#: through the same environment (see the parity check in ``dist``).
DEFAULT_BEATS = 'input {\n  beats {\n    port => 5044\n  }\n}\n'
DEFAULT_SYSLOG = 'input {\n  file {\n    path => "/var/log/syslog"\n  }\n}\n'
DEFAULT_OUTPUT = (
    'output {\n'
    '  elasticsearch {\n'
    '    hosts => ["http://localhost:9200"]\n'
    '    index => "%{[@metadata][beat]}-%{+YYYY.MM.dd}"\n'
    "  }\n"
    "}\n"
)


# --- the rendered ssl beats input, isolated so the SSL test can pin it ---------


def ssl_beats(cert: str, key: str) -> str:
    """The beats input the ``{% if ssl %}`` branch renders when the pair is set."""
    return (
        "input {\n"
        "  beats {\n"
        "    port => 5044\n"
        "    ssl => true\n"
        f'    ssl_certificate => "{cert}"\n'
        f'    ssl_key => "{key}"\n'
        '    ssl_verify_mode => "peer"\n'
        f'    ssl_certificate_authorities => "{cert}"\n'
        "  }\n"
        "}\n"
    )


# --- wave-shape classification -------------------------------------------------


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record: ``(family, label)``.

    A ``fact`` names its fact class; a ``checkpoint``/``control`` name
    themselves; an ``act`` names its label. Anything else falls through so a
    speculatively-added barrier breaks the shape test rather than hiding.
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    if isinstance(barrier, ControlRequest):
        return ("control", barrier.func.__name__)
    if isinstance(barrier, ActionRequest):
        return ("act", barrier.name)
    return ("other", type(barrier).__name__)


def _barrier_shape(report: Any, host: str) -> list:
    """*host*'s ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [(r.wave, _kind(r.barrier)) for r in entries if r.barrier is not None]


def _request_waves(report: Any, host: str) -> set[int]:
    """The set of wave numbers that carried at least one *host* request."""
    return {r.wave for r in report.records if r.host == host and r.log is not None}


def _wave_order(report: Any, wave: int, host: str) -> list[str]:
    """*host*'s request names in one wave, in stream order."""
    return [
        entry.name
        for r in report.records
        if r.host == host and r.wave == wave and r.log is not None
        for entry in ([r.log] if not isinstance(r.log, list) else r.log)
    ]


# --- inventories, seeds, drivers -----------------------------------------------


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    The role variables ride in the entry's ``roles`` mapping under
    ``"logstash"``, bound by ``resolve_vars``. With no overrides every
    ``defaults/main.yml`` value applies. The Alpine entry is the one family the
    role has no ``setup-*.yml`` branch for; RedHat gets its own inventory so
    each family's host-global assertions stay trivially scoped.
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
        "roles": {"logstash": {}},
    }
    entry["roles"]["logstash"].update(overrides)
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
    """A one-host inventory: a single declared-RedHat target."""
    entry: dict[str, Any] = {
        "host": "rocky1",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "group": "centos",
        "roles": {"logstash": {}},
    }
    entry["roles"]["logstash"].update(overrides)
    return [entry]


#: The plugin-list stdout that reports both default plugins present -- the
#: steady state, so no install ``act`` fires and the tail is a single act wave.
PLUGINS_PRESENT = "logstash-input-beats\nlogstash-filter-multiline\n"


def seed(host: SimulatedHost, plugins_stdout: str = PLUGINS_PRESENT) -> None:
    """Pre-state: a stock minimal Ubuntu machine with no Logstash installed.

    Nothing elastic-related exists yet: no package, no repo line, no key, no
    ``/etc/logstash`` content, the service neither running nor enabled. The
    packaged ``logstash`` account exists (the package install would have created
    it) but is not yet in the ``adm`` group, so the user task is a real change
    that notifies. ``plugins_stdout`` backs the ``logstash-plugin list`` ``act``.
    """
    host.apt_packages = {}
    host.apt_sources = []
    host.apt_update_stamp = None
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        "/tmp": {"mode": 1777, "user": "root", "group": "root"},
    }
    host.existing_files |= set(host.directory_stats)
    host.services = {}
    host.enabled_services = set()
    host.os_groups = ["root", "sudo", "adm", "logstash"]
    host.os_users = {
        "logstash": {
            "home": "/usr/share/logstash",
            "shell": "/bin/false",
            "group": "logstash",
            "groups": [],
            "uid": 998,
            "gid": 990,
        },
    }
    host.shell_results[f"sudo {plugin_list_command(LogstashVars())}"] = {
        "exit_status": 0,
        "stdout": plugins_stdout,
        "stderr": "",
    }


def seed_redhat(
    host: SimulatedHost, plugins_stdout: str = PLUGINS_PRESENT
) -> None:
    """Pre-state: a stock minimal CentOS machine with no Logstash installed.

    The dnf-side counterpart of :func:`seed`, without the user task (there is
    none in ``setup-RedHat.yml``). The same plugin-list ``act`` seam.
    """
    host.packages = {}
    host.rpm_packages = {}
    host.rpm_gpg_keys = []
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        "/tmp": {"mode": 1777, "user": "root", "group": "root"},
    }
    host.existing_files |= set(host.directory_stats)
    host.services = {}
    host.enabled_services = set()
    host.os_groups = ["root", "sudo", "adm", "logstash"]
    host.os_users = {}
    host.shell_results[f"sudo {plugin_list_command(LogstashVars())}"] = {
        "exit_status": 0,
        "stdout": plugins_stdout,
        "stderr": "",
    }


def make_hosts(inventory: list[dict[str, Any]], **seed_kwargs: Any) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Both target families get their stock-machine seed; an Alpine entry keeps its
    untouched default state, so a role that reached it is caught by the
    never-touched assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host, **seed_kwargs)
        elif entry.get("family") == "RedHat":
            seed_redhat(host, **seed_kwargs)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(LogstashVars, "logstash", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    deploy = logstash(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def changed_names(report: Any, host: str) -> list[str]:
    """The changed log entry names of one pass on *host*, in log order."""
    return [entry.name for entry in changed_entries(report) if entry.host == host]


def host_log(report: Any, host: str) -> dict[str, Any]:
    """*host*'s log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def ubuntu_log(report: Any) -> dict[str, Any]:
    """The Ubuntu host's log entries of one pass, keyed by name."""
    return {
        entry.name: entry for entry in report.merged().log if entry.host == "ubuntu"
    }


@pytest.fixture
def canned_fetch(monkeypatch):
    """Replace the control-side download with a canned-bytes stub.

    Both families' key handling looks ``_fetch_url_bytes`` up as a module
    global (inside ``files.download`` on Ubuntu, inside ``files.fetch_url`` on
    the RedHat ``control`` barrier), so patching it redirects both. Returns the
    list of URLs the stub was called with, so a test can assert the fetch
    happened -- and that a skipped host and a ``dry`` preview fetch nothing.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return FAKE_KEY

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


# --- the stream shape ----------------------------------------------------------


async def test_stream_is_checkpoint_acts_and_two_request_waves(canned_fetch):
    """The Ubuntu stream: request wave + checkpoint, one list act, then the tail.

    Exactly one checkpoint and one ``act`` (the plugin ``list``) when no plugin
    is missing, and **no fact/control barrier at all** on this family -- the
    plan is entirely static, so anything else is a barrier added speculatively.
    Requests land in waves 0 (configure) and 2 (service + handler); the act
    closes wave 1 alone.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "ubuntu") == [
        (0, ("checkpoint", "configure done")),
        (1, ("act", "Get list of installed plugins")),
    ]
    assert _request_waves(report, "ubuntu") == {0, 2}

    # The rerun re-derives the same barrier sequence -- the act runs every pass
    # like Ansible's ``changed_when: false`` list task -- and keeps two request
    # waves, because the service task always follows the checkpoint.
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "ubuntu") == _barrier_shape(report, "ubuntu")
    assert _request_waves(second, "ubuntu") == {0, 2}


async def test_wave_orders_reproduce_the_task_order(canned_fetch):
    """The role's own order: setup, config, then the flush-at-play-end tail.

    ``tasks/main.yml`` includes setup-Debian, then config.yml, then (after the
    checkpoint and the plugin acts) the service task and the handler. Wave 2 is
    service *then* handler -- Ansible flushed ``restart logstash`` at play end,
    after the ``Ensure Logstash is started`` task.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _wave_order(report, 0, "ubuntu") == [*INSTALL_NAMES, *CONFIGURE_NAMES]
    assert _wave_order(report, 2, "ubuntu") == [START_NAME, HANDLER_NAME]
    assert [entry.name for entry in report.merged().log if entry.host == "ubuntu"] == (
        FIRST_PASS_ORDER
    )


# --- the first pass really deploys the role ------------------------------------


async def test_first_pass_installs_configures_starts(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # setup-Debian: the two dependencies and the package (the Elastic repo
    # supplies it), with the change-gated refresh having run exactly once.
    assert canned_fetch == [KEY_URL]
    assert set(DEPENDENCIES) <= set(host.apt_packages)
    assert SERVICE in host.apt_packages
    assert host.apt_update_stamp is not None

    # D2: the unnamed apt_repository lands in /etc/apt/sources.list.
    assert REPO_LINE.encode() in host.remote_files[SOURCES_PATH]
    entry = next(s for s in host.apt_sources if s["filename"] == SOURCES_PATH)
    assert entry["url"] == f"{REPO_URL_BASE}/7.x/apt"
    assert entry["distribution"] == "stable"
    assert entry["components"] == ["main"]

    # The armored key, verbatim through the control-side fetch (D1). The
    # simulation records modes as the octal digits written as an int.
    assert host.remote_files[KEY_PATH] == FAKE_KEY
    assert host.file_stats[KEY_PATH]["mode"] == 644

    # setup-Debian's closing user task: the packaged account gains the adm
    # supplementary group, and the write reaches the ``os_users`` store.
    assert host.os_users[USER_NAME]["groups"] == list(USER_GROUPS)

    # Every rendered config: root:root 0644, full stat rows, and D4's side
    # effect -- the elevated install mkdir -p'ed conf.d, so no directory task.
    assert host.remote_files[BEATS_PATH] == DEFAULT_BEATS.encode()
    assert host.file_stats[BEATS_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(DEFAULT_BEATS.encode()),
    }
    assert host.remote_files[OUTPUT_PATH] == DEFAULT_OUTPUT.encode()
    assert host.remote_files[SYSLOG_PATH] == DEFAULT_SYSLOG.encode()
    assert CONF_DIR in host.directory_stats
    for filename, content in FILTER_FILES:
        assert host.remote_files[f"{CONF_DIR}/{filename}"] == content.encode()

    # The service task started and enabled the unit.
    assert host.services["logstash.service"] == "active"
    assert "logstash.service" in host.enabled_services

    # The checkpoint read the config changes, so the handler fired here; the
    # installs changed and their companions did not (files.install writes both).
    log = ubuntu_log(report)
    assert log["Create beats input configuration"].changed
    assert log["Set beats input configuration attributes"].changed is False
    assert log[HANDLER_NAME].changed
    assert log[HANDLER_NAME].host == "ubuntu"

    # The single ``act`` shell that ran was the plugin list (D6).
    assert host.ran_shells == [f"sudo {plugin_list_command(LogstashVars())}"]


async def test_second_pass_changes_nothing(canned_fetch):
    """The migration's idempotence claim -- fully quiet, no wait-style exception.

    Every state request converges -- deps and package present, key
    content-equal (refetched to compare), repo line in place so the gated
    refresh never re-runs, user already in adm, every config byte-identical
    with 0644 root:root metadata, service running and enabled -- so nobody
    notifies and the handler never appears. The plugin list act runs and reports
    both plugins present, so no install act and no synthetic notify either.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"
    stamp = hosts["ubuntu"].apt_update_stamp

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in ubuntu_log(second)
    # The converged pass refetches the key to compare content but writes
    # nothing and never re-runs apt-get update.
    assert canned_fetch == [KEY_URL, KEY_URL]
    assert hosts["ubuntu"].apt_update_stamp == stamp
    # The list act re-runs (changed_when: false counterpart), nothing else.
    assert hosts["ubuntu"].ran_shells.count(
        f"sudo {plugin_list_command(LogstashVars())}"
    ) == 2


# --- the notification channel --------------------------------------------------


async def test_companions_are_quiet_when_installs_wrote_the_metadata(canned_fetch):
    """``files.install`` writes content *and* metadata, so the companions no-op.

    Their purpose is drift on an otherwise-converged file, not a first-pass
    double write (the elasticsearch/java precedent).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    log = ubuntu_log(report)
    for name in CONFIGURE_NAMES:
        if name.startswith("Set "):
            assert log[name].changed is False


async def test_missing_plugin_installs_notify_without_a_log_entry(canned_fetch):
    """A missing plugin restarts Logstash with no config change (D7).

    On a converged host the configs stay put, but emptying the plugin list makes
    both ``logstash-plugin install`` acts run; an ``act`` produces no report
    entry, so the body adds this host to the notification set itself and the
    handler still fires -- the same ``restart logstash`` the ``notify`` queued.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)  # converge the configs
    host = hosts["ubuntu"]

    # Empty the plugin list so both configured plugins are "missing", and seed
    # each install command's answer.
    host.shell_results[f"sudo {plugin_list_command(LogstashVars())}"] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    for plugin in LogstashVars().install_plugins:
        host.shell_results[f"sudo {plugin_install_command(LogstashVars(), plugin)}"] = {
            "exit_status": 0,
            "stdout": "Installed plugins\n",
            "stderr": "",
        }

    second = await run_role(inventory, hosts)
    log = ubuntu_log(second)
    # No config line changed on a converged host, yet the handler restarts.
    assert changed_names(second, "ubuntu") == [HANDLER_NAME]
    assert log[HANDLER_NAME].changed
    # Both install acts ran after the list, in configured order.
    ran = host.ran_shells
    assert ran[-2:] == [
        f"sudo {plugin_install_command(LogstashVars(), p)}"
        for p in LogstashVars().install_plugins
    ]


async def test_plugin_install_failure_raises(canned_fetch):
    """A non-zero ``logstash-plugin install`` exit aborts before the restart (D7).

    An ``act`` Result is data, never an exception, so the body checks the exit
    itself and raises :class:`CommandError`; the service task and handler never
    run.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[f"sudo {plugin_list_command(LogstashVars())}"] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    failing = LogstashVars().install_plugins[0]
    host.shell_results[f"sudo {plugin_install_command(LogstashVars(), failing)}"] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "network unreachable",
    }

    with pytest.raises(CommandError):
        await run_role(inventory, hosts)
    # The body aborted inside the act loop: the service task never ran.
    assert host.services == {}


async def test_plugin_list_failure_raises(canned_fetch):
    """A failed ``logstash-plugin list`` read aborts the tail too (D6)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[f"sudo {plugin_list_command(LogstashVars())}"] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "no logstash bin",
    }
    with pytest.raises(CommandError):
        await run_role(inventory, hosts)


async def test_off_family_host_is_never_touched(canned_fetch):
    """The role has no Alpine branch (upstream ships none): the guard skips.

    The family guard returns before the first yield, so the off-target host is
    in no wave, emits no log line and its stores never move -- and no act shell
    ever reaches it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]
    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert not any(r.host == "web1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


async def test_dry_preview_plans_the_requests_and_parks_at_the_checkpoint(canned_fetch):
    """``dry=True`` never runs a barrier, so the act/tail waves stay unplanned.

    The Ubuntu role's first barrier is the checkpoint *after* the configure
    wave, so the dry preview plans all fifteen configure requests and stops. The
    key fetch *does* run: dry drives the operation generators, and the
    control-side fetch happens before ``files.download`` yields anything.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert canned_fetch == [KEY_URL]
    assert host.apt_packages == {}
    assert host.remote_files == {}
    assert host.services == {}
    assert host.ran_shells == []  # the list act never runs in dry mode
    assert changed_entries(report) == []
    assert _barrier_shape(report, "ubuntu") == [(0, ("checkpoint", "configure done"))]
    assert _request_waves(report, "ubuntu") == set()
    assert report.merged().log == []


# --- the RedHat branch ---------------------------------------------------------


async def test_redhat_stream_leads_with_one_control_barrier(canned_fetch):
    """setup-RedHat.yml's shape: the key fetch closes an empty wave 0.

    The ``control(files.fetch_url)`` barrier is the family's only addition to
    the barrier surface (the repo_epel shape); wave 1 then carries the dnf
    setup and configure requests up to the checkpoint, wave 2 the list act, and
    wave 3 the tail.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "rocky1") == [
        (0, ("control", "fetch_url")),
        (1, ("checkpoint", "configure done")),
        (2, ("act", "Get list of installed plugins")),
    ]
    assert _request_waves(report, "rocky1") == {1, 3}
    assert _wave_order(report, 1, "rocky1") == [
        *REDHAT_INSTALL_NAMES,
        *CONFIGURE_NAMES,
    ]
    assert _wave_order(report, 3, "rocky1") == [START_NAME, HANDLER_NAME]

    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "rocky1") == _barrier_shape(report, "rocky1")


async def test_redhat_first_pass_imports_key_adds_repo_installs(canned_fetch):
    """The setup tasks end to end, with no Debian user task.

    The armored key arrives through the control barrier and the import is pinned
    to ``ELASTIC_KEY_ID`` (D9); the repo file is ``dnf.repo``'s construction of
    the upstream template's still-meaningful lines (D10). Nothing apt-side moves.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    report = await run_role(inventory, hosts)

    assert canned_fetch == [KEY_URL]
    assert host.imported_keys == {FAKE_KEY}
    assert len(host.rpm_gpg_keys) == 1

    assert host.remote_files[REPO_FILE_PATH] == EXPECTED_REPO_TEXT.encode()
    assert host.file_stats[REPO_FILE_PATH]["mode"] == 644

    assert "logstash" in host.packages
    assert host.apt_packages == {}
    assert host.apt_sources == []

    # The shared config/service tail is family-neutral.
    assert host.remote_files[BEATS_PATH] == DEFAULT_BEATS.encode()
    assert host.remote_files[OUTPUT_PATH] == DEFAULT_OUTPUT.encode()
    assert host.services["logstash.service"] == "active"
    assert "logstash.service" in host.enabled_services

    # No user request on RedHat.
    log = host_log(report, "rocky1")
    assert "Add Logstash user to adm group" not in log
    assert log["Add Elasticsearch GPG key"].changed
    assert log[HANDLER_NAME].changed


async def test_redhat_second_pass_changes_nothing(canned_fetch):
    """The RedHat convergence claim, across the one documented keyid bridge.

    The ``rpm --import`` stub records a content-hash keyid no OpenPGP tool would
    name, so the test rewrites the entry to the pinned id -- what a real rpmdb
    holds -- before the rerun. With that, every state request short-circuits and
    the handler never appears.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    first = await run_role(inventory, hosts)
    assert changed_names(first, "rocky1")

    for entry in host.rpm_gpg_keys:  # the keyid bridge (D9's simulation limit)
        entry["keyid"] = ELASTIC_KEY_ID

    second = await run_role(inventory, hosts)
    assert changed_names(second, "rocky1") == []
    assert HANDLER_NAME not in host_log(second, "rocky1")
    assert canned_fetch == [KEY_URL, KEY_URL]


async def test_redhat_repo_drift_readds_without_notifying(canned_fetch):
    """A removed ``.repo`` is rewritten by the next pass -- and no restart.

    ``dnf.repo``'s fact gate reads the destination back, so deleting the file
    re-plans exactly the repo request; its name is not a listener.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    await run_role(inventory, hosts)
    for entry in host.rpm_gpg_keys:
        entry["keyid"] = ELASTIC_KEY_ID
    del host.remote_files[REPO_FILE_PATH]
    host.existing_files.discard(REPO_FILE_PATH)
    host.file_stats.pop(REPO_FILE_PATH, None)

    second = await run_role(inventory, hosts)
    log = host_log(second, "rocky1")
    assert log["Add Logstash repository"].changed
    assert host.remote_files[REPO_FILE_PATH] == EXPECTED_REPO_TEXT.encode()
    # The repo request does not notify, so the only changed state entry is it.
    assert changed_names(second, "rocky1") == ["Add Logstash repository"]


async def test_redhat_dry_preview_parks_at_the_control_barrier(canned_fetch):
    """The RedHat dry fetches nothing: the body stops *before* any request.

    Unlike the Ubuntu dry -- where the fetch rides the planned
    ``files.download`` because it lives inside the operation -- the RedHat
    barrier *is* the fetch, and ``dry=True`` never runs a barrier.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    report = await run_role(inventory, hosts, dry=True)

    assert canned_fetch == []
    assert _barrier_shape(report, "rocky1") == [(0, ("control", "fetch_url"))]
    assert _request_waves(report, "rocky1") == set()
    assert report.merged().log == []
    assert host.packages == {}
    assert host.rpm_gpg_keys == []
    assert host.remote_files == {}


# --- the opt-in branches -------------------------------------------------------


async def test_monitor_local_syslog_disabled_removes_the_file(canned_fetch):
    """``monitor_local_syslog: false``: the remove branch, not the create (D5).

    Both upstream tasks notify; both branches of the ``if``/``else`` do too. With
    the flag off the create pair never appears and the removal request does.
    """
    inventory = make_inventory(monitor_local_syslog=False)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}
    assert "Create Logstash configuration file for local syslog" not in names
    assert "Ensure configuration for local syslog is absent if disabled" in names
    assert SYSLOG_PATH not in host.remote_files
    assert "Ensure configuration for local syslog is absent if disabled" in NOTIFY_RESTART


async def test_setup_default_config_false_skips_templates_and_filters(canned_fetch):
    """``setup_default_config: false`` drops the two templates and five filters.

    The gate covers only those seven files upstream; the local-syslog input is
    not gated by it and stays put.
    """
    inventory = make_inventory(setup_default_config=False)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}
    assert "Create beats input configuration" not in names
    assert "Create Logstash filter 10-syslog.conf" not in names
    assert BEATS_PATH not in host.remote_files
    # The syslog input is independent of the default-config gate.
    assert "Create Logstash configuration file for local syslog" in names


async def test_ssl_branch_creates_directory_and_copies_pair(canned_fetch, tmp_path):
    """The opt-in SSL stage: a directory plus the key/cert pair, both notifying.

    The pair is controller-local files read inside the body (D11); setting both
    also flips the beats input's ``{% if ssl %}`` branch. Upstream the copy
    tasks notify and the directory task does not.
    """
    key = tmp_path / "logstash.key"
    cert = tmp_path / "logstash.crt"
    key.write_bytes(b"-----BEGIN PRIVATE KEY-----\nfake\n")
    cert.write_bytes(b"-----BEGIN CERTIFICATE-----\nfake\n")

    inventory = make_inventory(
        ssl_key_file=str(key), ssl_certificate_file=str(cert)
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    log = ubuntu_log(report)

    assert "Ensure Logstash SSL key pair directory exists" in log
    assert "Copy SSL key for logstash-forwarder" in log
    assert "Copy SSL certificate for logstash-forwarder" in log
    assert host.remote_files["/etc/pki/logstash/logstash.key"] == key.read_bytes()
    assert host.remote_files["/etc/pki/logstash/logstash.crt"] == cert.read_bytes()
    assert "/etc/pki/logstash" in host.directory_stats

    # The beats input now carries the ssl lines (basename on the file names).
    assert host.remote_files[BEATS_PATH] == ssl_beats(
        "/etc/pki/logstash/logstash.crt", "/etc/pki/logstash/logstash.key"
    ).encode()
    # The directory request does not notify.
    assert "Ensure Logstash SSL key pair directory exists" not in NOTIFY_RESTART

    second = await run_role(inventory, hosts)
    assert changed_names(second, "ubuntu") == []


async def test_version_channel_flows_to_the_repo(canned_fetch):
    """``version: 8.x`` selects the 8.x apt line and ``dnf.repo`` file (D10)."""
    inventory = make_inventory(version="8.x")
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)
    assert f"deb {REPO_URL_BASE}/8.x/apt stable main".encode() in host.remote_files[
        SOURCES_PATH
    ]
    plan = logstash_plan(LogstashVars(version="8.x"))
    assert plan.dnf_section == "logstash-8.x"
    assert plan.dnf_baseurl == f"{REPO_URL_BASE}/8.x/yum"


# --- the notification channel, static ------------------------------------------


def test_only_the_notifying_names_are_listeners():
    """The setup deps/key/repo/package and the service task are not listeners.

    Upstream ``notify:`` sits on the user task, both template loops, the filter
    copy, both syslog branches and the SSL copies; the metadata companions join
    for owner/group/mode drift (D4). The dependency, key, repository, package,
    SSL-directory and final ``service`` names are absent.
    """
    for name in (
        "Ensure required dependencies are installed",
        "Add Elasticsearch apt key",
        "Add Logstash repository",
        "Install Logstash",
        START_NAME,
        "Ensure Logstash SSL key pair directory exists",
    ):
        assert name not in NOTIFY_RESTART
    for name in (
        "Add Logstash user to adm group",
        "Create beats input configuration",
        "Create elasticsearch output configuration",
        "Create Logstash configuration file for local syslog",
        "Ensure configuration for local syslog is absent if disabled",
        "Copy SSL key for logstash-forwarder",
        "Copy SSL certificate for logstash-forwarder",
    ):
        assert name in NOTIFY_RESTART


def test_frozen_constants_are_the_role_files():
    """``defaults/main.yml`` + both ``setup-*.yml`` files, collapsed to constants."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert DEPENDENCIES == ("apt-transport-https", "gnupg2")
    assert KEY_URL == "https://artifacts.elastic.co/GPG-KEY-elasticsearch"
    assert ELASTIC_KEY_ID == "d88e42b4"
    assert KEY_PATH == "/etc/apt/trusted.gpg.d/logstash.asc"
    assert KEY_MODE == "0644"
    assert REPO_URL_BASE == "https://artifacts.elastic.co/packages"
    assert SOURCES_PATH == "/etc/apt/sources.list"
    assert SERVICE == "logstash"
    assert CONF_DIR == "/etc/logstash/conf.d"
    assert CONF_MODE == "0644"
    assert CONF_USER == "root"
    assert CONF_GROUP == "root"
    assert USER_NAME == "logstash"
    assert USER_GROUP == "logstash"
    assert USER_GROUPS == ("adm",)
    assert tuple(name for name, _ in FILTER_FILES) == (
        "10-syslog.conf",
        "11-nginx.conf",
        "12-apache.conf",
        "14-solr.conf",
        "15-drupal.conf",
    )


# --- the pure helpers, unit-tested directly ------------------------------------


def test_render_beats_input_default():
    assert render_beats_input(LogstashVars()) == DEFAULT_BEATS


def test_render_beats_input_ssl():
    v = LogstashVars(
        ssl_key_file="/tmp/logstash.p8", ssl_certificate_file="/host/logstash.crt"
    )
    rendered = render_beats_input(v)
    assert "ssl => true" in rendered
    assert 'ssl_certificate => "/etc/pki/logstash/logstash.crt"' in rendered
    assert 'ssl_key => "/etc/pki/logstash/logstash.p8"' in rendered
    # basename strips any directory component of the controller source.
    assert "/host/" not in rendered.split("ssl_certificate")[0]


def test_render_local_syslog():
    assert render_local_syslog(LogstashVars()) == DEFAULT_SYSLOG
    assert (
        'path => "/var/log/messages"'
        in render_local_syslog(LogstashVars(local_syslog_path="/var/log/messages"))
    )


def test_render_elasticsearch_output():
    assert render_elasticsearch_output(LogstashVars()) == DEFAULT_OUTPUT
    multi = render_elasticsearch_output(
        LogstashVars(elasticsearch_hosts=("http://a:9200", "http://b:9200"))
    )
    assert 'hosts => ["http://a:9200", "http://b:9200"]' in multi


def test_plugin_commands_inline_the_chdir():
    """The ``chdir`` becomes an explicit ``sh -c`` chain (the daemonize precedent)."""
    v = LogstashVars()
    assert plugin_list_command(v) == (
        "sh -c 'cd /usr/share/logstash && ./bin/logstash-plugin list'"
    )
    assert plugin_install_command(v, "logstash-input-beats") == (
        "sh -c 'cd /usr/share/logstash && ./bin/logstash-plugin install "
        "logstash-input-beats'"
    )


def test_missing_plugins_is_a_substring_test():
    """``item not in stdout`` is Ansible's substring test, not a line match (D8)."""
    plugins = ("logstash-input-beats", "logstash-filter-multiline")
    assert missing_plugins(PLUGINS_PRESENT, plugins) == ()
    assert missing_plugins("", plugins) == plugins
    # A plugin reported inside another line still counts as present (the quirk).
    assert missing_plugins("x logstash-input-beats y", plugins) == (
        "logstash-filter-multiline",
    )


def test_logstash_plan_freezes_the_renders_and_repo():
    plan = logstash_plan(LogstashVars(version="8.x", package="logstash-oss"))
    assert isinstance(plan, LogstashPlan)
    assert plan.beats_content == render_beats_input(LogstashVars(version="8.x"))
    assert plan.package == "logstash-oss"
    assert plan.apt_repo_src == f"deb {REPO_URL_BASE}/8.x/apt stable main"
    assert plan.ssl_enabled is False
    assert plan.ssl_files == ()
    assert hash(plan) == hash(logstash_plan(LogstashVars(version="8.x", package="logstash-oss")))


# --- typed variables -----------------------------------------------------------


def test_model_is_frozen_and_hashable():
    v = LogstashVars()
    assert hash(v) is not None
    with pytest.raises(ValidationError):
        v.version = "8.x"


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"package": ""}, "package"),
        ({"logstash_dir": ""}, "logstash_dir"),
        ({"ssl_dir": ""}, "ssl_dir"),
        ({"local_syslog_path": ""}, "local_syslog_path"),
        ({"ssl_key_file": "/tmp/k"}, "ssl_key_file"),  # pair both-or-neither (D11)
        ({"ssl_certificate_file": "/tmp/c"}, "ssl_certificate"),
    ],
)
def test_invalid_role_values_fail_fast(overrides, match):
    inventory = make_inventory(**overrides)
    with pytest.raises(ValidationError, match=match):
        resolve_vars(LogstashVars, "logstash", inventory)


def test_numeric_strings_coerce_into_the_integer_fields():
    v = resolve_vars(
        LogstashVars, "logstash", make_inventory(listen_port_beats="5045")
    )
    assert v["ubuntu"].listen_port_beats == 5045
    assert "port => 5045\n" in render_beats_input(v["ubuntu"])


def test_inventory_role_variables_bind_and_typos_raise():
    inventory = make_inventory(
        version="8.x", monitor_local_syslog=False, enabled_on_boot=False
    )
    v = resolve_vars(LogstashVars, "logstash", inventory)
    assert v["ubuntu"].version == "8.x"
    assert v["ubuntu"].monitor_local_syslog is False
    assert v["ubuntu"].enabled_on_boot is False

    with pytest.raises(RoleVarsError, match="packagez"):
        resolve_vars(LogstashVars, "logstash", make_inventory(packagez="x"))
