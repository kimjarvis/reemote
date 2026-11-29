# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``redis`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, redis(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable or a frozen constant --
so it is called, not awaited. The role dispatches its package, unit name and
modes off ``vars/<OS>.yml``, so the inventory carries an Ubuntu *and* a RedHat
target beside the off-target host.

The load-bearing assertion is the migration's shape claim: the stream is
**two waves** and the checkpoint is the **only barrier** -- the configure
requests, then ``checkpoint("configure done")`` closing that wave, then the
handler wave for the notified hosts. No ``fact``, no ``act``, no ``control``:
a speculative barrier would break the shape test, which reads the records
straight out of ``report.records``. On a converged rerun nothing notifies, so
the second request wave never appears at all (one wave, not two). The request
*names* are identical across families; their order is the role's own per-
family ordering, pinned within the one wave: Ubuntu runs configure before the
install (directory, config, companion, package, service), RedHat installs
first because an RPM replace or backup of a pre-existing config would break
idempotence (package, directory, config, companion, service).

**No between-pass bridge is needed**: the simulation's own mutators maintain
every seam the second pass reads -- ``install_apt_packages``/``install_packages``
(the dnf store) record the package, ``make_directory``/``chmod_path`` the
family's config-directory row, ``install_file`` the config content and its
full stat row, the ``SystemctlCommand`` arms the service state and enablement.
The service-owned config is unreadable -- and, inside a directory that denies
the login user traversal (Ubuntu's ``02770``; RedHat's ``0750`` to a login
outside the group) -- invisible, so the second pass rides
``FileContents``' two-tier elevated read-back: the shipped #12 unreadable
fallback and issue #70's traversal gate, exercised here offline.

The config file needs no pre-seed: ``files.install``'s spool-and-install
lands the content and the content-idempotent write converges on the second
pass. The drift tests do pre-seed it (right content, wrong mode, and stale
content) to drive the two notification paths the companion and the install
each own.
"""

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import RedisVars, redis
from reemote.roles.redis import (
    CONF_DIR,
    CONF_DIR_MODES,
    CONF_GROUP,
    CONF_MODES,
    CONF_PATH,
    CONF_USER,
    NOTIFY_RESTART,
    PACKAGE_DEFAULTS,
    SERVICES,
    TARGET_FAMILIES,
    RedisPlan,
    redis_plan,
    render_redis_conf,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler request keeps ``restart_handler``'s default label, not a name of
#: the role's own -- the notification is read from the notifying request names,
#: the handler logs under the library's generated one.
HANDLER_NAME = "Restart redis-server (handler)"

#: The same default label on the family's other unit name (D7): the RedHat
#: host's handler request restarts ``redis``, not ``redis-server``.
RH_HANDLER_NAME = "Restart redis (handler)"

#: The role template rendered with every default, byte-for-byte: the frozen
#: ``ansible_managed`` header, the double blank lines the false ``{% if %}``
#: guards leave, the default three ``save`` lines and the five empty lines the
#: empty loops and the blank ``redis_extra_config`` produce at the tail.
#: Verified against a render of the upstream ``redis.conf.j2`` through the same
#: environment (so a template or environment drift cannot hide).
DEFAULT_CONFIG = """\
# Ansible managed

daemonize yes
pidfile /var/run/redis/redis-server.pid
port 6379
bind 127.0.0.1


timeout 300

loglevel notice
logfile /var/log/redis/redis-server.log

# To enable logging to the system logger, just set 'syslog-enabled' to yes,
# and optionally update the other syslog parameters to suit your needs.
# syslog-enabled no
# syslog-ident redis
# syslog-facility local0

databases 16

save 900 1
save 300 10
save 60 10000

rdbcompression yes
dbfilename dump.rdb
dir /var/lib/redis

# maxclients 128


appendonly no
appendfsync everysec
no-appendfsync-on-rewrite no





"""

#: The same default render on the RedHat family: the bundled template is
#: shared, so only the ``pidfile`` line's ``redis_daemon`` differs (D7).
REDHAT_CONFIG = DEFAULT_CONFIG.replace("redis-server.pid", "redis.pid")

#: The family config modes as the simulation's integer stat rows spell them --
#: the seeded-drift helpers' shorthand next to the string tables.
CONF_MODES_NUM = {"ubuntu": 640, "web1": 644}


def make_inventory(**overrides) -> list[dict]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine host to skip.

    The role variables ride in the entries' ``roles`` mapping under ``"redis"``,
    bound by ``resolve_vars`` -- the *same* mapping object on all three hosts,
    so a silent off-target host proves the family guard rather than an absent
    configuration. With no overrides every ``defaults/main.yml`` value applies,
    so the render is :data:`DEFAULT_CONFIG` on Ubuntu and :data:`REDHAT_CONFIG`
    on RedHat.
    """
    mapping: dict = dict(overrides)
    return [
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
            "roles": {"redis": mapping},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "group": "centos",
            "tags": ["redhat_host", "dnf_package_manager"],
            "roles": {"redis": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
            "group": "alpine",
            "roles": {"redis": mapping},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock minimal machine with no Redis installed.

    Nothing redis-related exists yet: no package in either manager's store, no
    ``/etc/redis`` directory row, no config file, and the service is neither
    running nor enabled. The apt cache state is irrelevant here -- the role's
    Debian path carries no ``update_cache`` -- but is zeroed so a stray update
    command would show up.
    """
    host.packages = {}
    host.apt_packages = {}
    host.apt_sources = []
    host.apt_update_stamp = None
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.services = {}
    host.enabled_services = set()
    host.os_groups = ["root", "sudo"]
    host.os_users = {}


def make_hosts(inventory: list[dict]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Only the Ubuntu and RedHat entries are seeded, so an accidental request on
    the Alpine host is caught by the untouched-store assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(RedisVars, "redis", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = redis(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def names_for(report, host: str = "ubuntu") -> set[str]:
    """Every *host*'s log entry name of one pass."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def log_for(report, host: str = "ubuntu") -> dict[str, object]:
    """*host*'s log entries of one pass, keyed by name."""
    return {
        entry.name: entry for entry in report.merged().log if entry.host == host
    }


def wave_names(report, host: str) -> list[str]:
    """*host*'s log entry names of one pass, in stream order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def request_kwargs(report, name: str, host: str) -> dict:
    """The forwarded keyword arguments of *host*'s one planned request *name*."""
    record = next(
        record
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def _kind(barrier) -> tuple:
    """Classify one barrier record for the shape assertion.

    A ``fact`` barrier names the fact class it reads; a ``checkpoint`` names
    itself. An ``act``/``control`` barrier would fall through to a distinct
    label, so a speculatively-added barrier breaks the shape test rather than
    hiding.
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def _barrier_shape(report):
    """The ubuntu host's ordered ``(wave, kind)`` barrier list for one pass."""
    ubuntu = [r for r in report.records if r.host == "ubuntu"]
    return [(r.wave, _kind(r.barrier)) for r in ubuntu if r.barrier is not None]


def _request_waves(report) -> set[int]:
    """The set of wave numbers that carried at least one ubuntu request."""
    return {
        r.wave
        for r in report.records
        if r.host == "ubuntu" and r.log is not None
    }


def _wave_order(report) -> list[str]:
    """The ubuntu host's wave-0 request names, in stream order."""
    return [
        entry.name
        for r in report.records
        if r.host == "ubuntu" and r.wave == 0 and r.log is not None
        for entry in ([r.log] if not isinstance(r.log, list) else r.log)
    ]


# --- the stream shape ---------------------------------------------------------


async def test_stream_is_one_checkpoint_and_two_waves():
    """The role's shape: the requests, one checkpoint, then the handler wave.

    Exactly one ``checkpoint`` barrier and **no fact/act/control at all** -- the
    plan is entirely static, so anything else would be a barrier added
    speculatively. Requests land in two waves (configure 0, handler 1).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [(0, ("checkpoint", "configure done"))]
    assert _request_waves(report) == {0, 1}
    # The RedHat co-host has the same shape -- one checkpoint, no other
    # barrier, two waves (its handler restarts ``redis``).
    web1 = [r for r in report.records if r.host == "web1"]
    assert [(r.wave, _kind(r.barrier)) for r in web1 if r.barrier is not None] == [
        (0, ("checkpoint", "configure done"))
    ]
    assert {r.wave for r in web1 if r.log is not None} == {0, 1}

    # The rerun re-derives the same barrier; nothing notifies, so no second
    # request wave appears at all.
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second) == _barrier_shape(report)
    assert _request_waves(second) == {0}


async def test_configure_requests_precede_the_install():
    """The role's per-family orderings, pinned in the one wave.

    ``tasks/main.yml`` runs ``configure.yml`` before ``setup-Debian.yml`` on
    Debian because the package install starts Redis against the managed
    config; on the RedHat family the same file runs the install first, because
    an RPM replace or backup of a pre-existing config would break
    idempotence. Each single wave reproduces its family's order verbatim, and
    the request *names* are identical across the two.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert wave_names(report, "ubuntu") == [
        "Ensure Redis configuration directory",
        "Configure Redis",
        "Set Redis configuration attributes",
        "Install Redis",
        "Ensure Redis is started and enabled",
        HANDLER_NAME,
    ]
    assert wave_names(report, "web1") == [
        "Install Redis",
        "Ensure Redis configuration directory",
        "Configure Redis",
        "Set Redis configuration attributes",
        "Ensure Redis is started and enabled",
        RH_HANDLER_NAME,
    ]


async def test_redhat_installs_first_through_dnf_with_the_epel_knob():
    """The RedHat install request: ``dnf.packages`` + the additive ``enable_repos``.

    ``setup-RedHat.yml``'s generic ``package`` task carries
    ``enablerepo: {{ redis_enablerepo | default(omit, true) }}`` -- the
    default ``epel`` threads into the request as ``enable_repos=("epel",)``
    (D4), and the empty-string override omits the flag exactly as Ansible's
    ``default(omit, true)`` does.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, "Install Redis", "web1") == {
        "packages": ("redis",),
        "enable_repos": ("epel",),
    }

    quiet_inv = make_inventory(enablerepo="")
    quiet_hosts = make_hosts(quiet_inv)
    quiet = await run_role(quiet_inv, quiet_hosts)
    assert request_kwargs(quiet, "Install Redis", "web1")["enable_repos"] == ()


async def test_redhat_family_table_lands_on_the_host():
    """``vars/RedHat.yml`` end-to-end: package, unit, modes, pidfile, handler.

    The RedHat host converges on its own tables -- the ``redis`` package in
    the dnf store (never apt), the plain ``0750`` directory and world-
    readable ``0644`` config, the ``redis`` unit started and enabled, and the
    handler restarting ``redis`` -- and the second pass changes nothing.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    report = await run_role(inventory, hosts)

    assert "redis" in host.packages
    assert host.apt_packages == {}
    assert host.directory_stats[CONF_DIR] == {
        "mode": 750,
        "user": "redis",
        "group": "redis",
    }
    assert host.remote_files[CONF_PATH] == REDHAT_CONFIG.encode()
    assert host.file_stats[CONF_PATH] == {
        "user": "redis",
        "group": "redis",
        "mode": 644,
        "size": len(REDHAT_CONFIG.encode()),
    }
    assert host.services["redis.service"] == "active"
    assert "redis.service" in host.enabled_services

    log = log_for(report, "web1")
    assert log["Configure Redis"].changed
    assert log[RH_HANDLER_NAME].changed

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert RH_HANDLER_NAME not in names_for(second, "web1")
    assert host.ran_shells == []


async def test_explicit_package_wins_over_the_family_table():
    """The README's ``redis_package`` override beats both ``vars/<OS>.yml`` rows."""
    inventory = make_inventory(package="redis6")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    # One override, two managers: apt on Ubuntu, dnf on RedHat -- and the
    # service stays the family's unit, which the override never renames.
    assert "redis6" in hosts["ubuntu"].apt_packages
    assert "redis6" in hosts["web1"].packages
    assert hosts["web1"].services["redis.service"] == "active"
    assert request_kwargs(report, "Install Redis", "web1")["packages"] == ("redis6",)


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_configures_and_notifies():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The package (no cache refresh: the role's Debian path has none).
    assert "redis-server" in host.apt_packages
    assert host.apt_update_stamp is None

    # The config directory: created, then chmod'd to the setgid 02770 row, and
    # redis:redis so the daemon's own directory (D6).
    assert host.directory_stats[CONF_DIR] == {
        "mode": 2770,
        "user": "redis",
        "group": "redis",
    }

    # The config: the default render, redis:redis 0640 (readable by the
    # User=redis daemon, D6), full stat row.
    assert host.remote_files[CONF_PATH] == DEFAULT_CONFIG.encode()
    assert host.file_stats[CONF_PATH] == {
        "user": "redis",
        "group": "redis",
        "mode": 640,
        "size": len(DEFAULT_CONFIG.encode()),
    }

    # The service is started and enabled (the final task, no notify).
    assert host.services["redis-server.service"] == "active"
    assert "redis-server.service" in host.enabled_services

    # The checkpoint read the config change, so the handler fired on this host
    # (and on the RedHat co-target -- see test_redhat_family_table_lands).
    log = log_for(report)
    assert log["Configure Redis"].changed
    assert log[HANDLER_NAME].changed
    assert log[HANDLER_NAME].host == "ubuntu"

    # The whole migration is operations: no shell action ever ran.
    assert host.ran_shells == []


async def test_companion_is_quiet_when_install_wrote_the_metadata():
    """``files.install`` writes content *and* mode, so the companion no-ops.

    The companion's purpose is drift on an otherwise-converged file (the java
    precedent), not a first-pass double write.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert log_for(report)["Set Redis configuration attributes"].changed is False
    assert (
        log_for(report, "web1")["Set Redis configuration attributes"].changed is False
    )


async def test_second_pass_is_a_noop_with_no_handler_wave():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    # The migration's idempotence claim, on *both* families: nothing changed
    # anywhere and no handler ran -- package present, the family's directory
    # mode, config content-equal (through the two-tier elevated read-back of
    # the service-owned file) with the right metadata, service running and
    # enabled, so nobody notified.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in names_for(second)
    assert RH_HANDLER_NAME not in names_for(second, "web1")
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["web1"].ran_shells == []


@pytest.mark.parametrize(
    ("host", "config", "dir_mode", "handler"),
    [
        ("ubuntu", DEFAULT_CONFIG, 2770, HANDLER_NAME),
        ("web1", REDHAT_CONFIG, 750, RH_HANDLER_NAME),
    ],
)
async def test_the_hidden_config_stays_converged_through_the_elevated_probe(
    host, config, dir_mode, handler
):
    """Issue #70's live churn, pinned offline on both families.

    The role's own ``redis:redis`` directory (Ubuntu's setgid ``02770``,
    RedHat's ``0750``) hides ``/etc/redis/redis.conf`` from the login user's
    probe -- not merely from its reads: without the directory's ``x`` bit no
    name inside resolves, so ``test -e`` fails with ``EACCES`` and prints the
    shell's "no such file". A fact that trusted that answer would plan the
    write again on every pass, which is exactly what the live run did. The
    traversal gate turns the absence into an elevated re-probe, so the second
    pass still converges.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    simulated = hosts[host]

    # The converged state is there and the login cannot see it.
    assert simulated.remote_files[CONF_PATH] == config.encode()
    assert simulated.directory_stats[CONF_DIR]["mode"] == dir_mode
    assert not simulated.login_path_visible(CONF_PATH)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert handler not in names_for(second, host)


async def test_off_target_alpine_host_is_never_touched():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["db1"]

    # Both target families run; the family guard returns before the first
    # yield, so the off-target Alpine host is in no wave, emits no log line
    # and its stores never move.
    assert names_for(report, "web1")
    assert not any(entry.host == "db1" for entry in report.merged().log)
    assert not any(r.host == "db1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


async def test_dry_preview_plans_the_requests_and_parks_at_the_checkpoint():
    """``dry=True`` never runs a barrier, so the handler wave stays unplanned.

    The role's first barrier is the checkpoint *after* the request wave, so --
    unlike a role that opens with a ``fact`` -- the dry preview does plan all
    five configure requests (visible in the tree) and stops there. Nothing is
    applied and no notification is reported.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert host.apt_packages == {}
    assert host.remote_files == {}
    assert host.directory_stats == {}
    assert host.services == {}
    assert hosts["web1"].packages == {}
    assert hosts["web1"].remote_files == {}
    assert changed_entries(report) == []
    # The planned request records carry no apply log; one barrier record, at
    # wave 0, and no report for it to read.
    assert _barrier_shape(report) == [(0, ("checkpoint", "configure done"))]
    assert _request_waves(report) == set()
    assert report.merged().log == []


# --- the two notification paths ------------------------------------------------


@pytest.mark.parametrize(
    ("host", "config", "mode", "handler"),
    [
        ("ubuntu", DEFAULT_CONFIG, 640, HANDLER_NAME),
        ("web1", REDHAT_CONFIG, 644, RH_HANDLER_NAME),
    ],
)
async def test_metadata_drift_converges_and_notifies(host, config, mode, handler):
    """Right content, wrong mode: the companion converges it and queues the restart.

    ``files.install`` is content-idempotent, so the install request stays quiet;
    the paired ``files.file`` reports the mode change -- and its name notifies,
    because Ansible's template reports a change on owner/group/mode drift too
    (D3). The drifted file is pinned back to the *family's* mode.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host_state = hosts[host]
    host_state.remote_files[CONF_PATH] = config.encode()
    host_state.existing_files.add(CONF_PATH)
    host_state.file_stats[CONF_PATH] = {
        "user": "redis",
        "group": "redis",
        "mode": 600,
        "size": len(config.encode()),
    }

    report = await run_role(inventory, hosts)
    log = log_for(report, host)

    assert log["Configure Redis"].changed is False
    assert log["Set Redis configuration attributes"].changed
    assert log[handler].changed
    assert host_state.file_stats[CONF_PATH]["mode"] == mode

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert handler not in names_for(second, host)


@pytest.mark.parametrize(
    ("host", "config", "mode", "handler"),
    [
        ("ubuntu", DEFAULT_CONFIG, 640, HANDLER_NAME),
        ("web1", REDHAT_CONFIG, 644, RH_HANDLER_NAME),
    ],
)
async def test_content_drift_reinstalls_and_notifies(host, config, mode, handler):
    """Stale content: the install request rewrites the file and queues the restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host_state = hosts[host]
    host_state.remote_files[CONF_PATH] = b"# stale config\n"
    host_state.existing_files.add(CONF_PATH)
    host_state.file_stats[CONF_PATH] = {
        "user": "redis",
        "group": "redis",
        "mode": mode,
        "size": len(b"# stale config\n"),
    }

    report = await run_role(inventory, hosts)
    log = log_for(report, host)

    assert log["Configure Redis"].changed
    assert log[handler].changed
    assert host_state.remote_files[CONF_PATH] == config.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


@pytest.mark.parametrize(
    ("host", "config", "dir_drift", "dir_mode", "handler"),
    [
        ("ubuntu", DEFAULT_CONFIG, 2750, 2770, HANDLER_NAME),
        ("web1", REDHAT_CONFIG, 700, 750, RH_HANDLER_NAME),
    ],
)
async def test_directory_drift_converges_without_notifying(
    host, config, dir_drift, dir_mode, handler
):
    """The config dir changed but carries no ``notify`` in the role: no restart.

    A mode drift on the directory (Ubuntu's ``02750``, RedHat's ``0700``) is
    repaired by ``files.directory``, yet only the two config requests queue
    ``restart redis`` -- the wave's changed entry must not reach the handler.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host_state = hosts[host]
    # Converged config, drifted directory mode.
    host_state.remote_files[CONF_PATH] = config.encode()
    host_state.existing_files.add(CONF_PATH)
    host_state.file_stats[CONF_PATH] = {
        "user": "redis",
        "group": "redis",
        "mode": CONF_MODES_NUM[host],
        "size": len(config.encode()),
    }
    host_state.directory_stats[CONF_DIR] = {
        "mode": dir_drift,
        "user": "redis",
        "group": "redis",
    }

    report = await run_role(inventory, hosts)
    log = log_for(report, host)

    assert log["Ensure Redis configuration directory"].changed
    assert host_state.directory_stats[CONF_DIR]["mode"] == dir_mode
    assert handler not in names_for(report, host)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the override branches ------------------------------------------------------


async def test_port_and_save_overrides_ride_the_inventory():
    """The example's override pair: ``port 6380`` and no ``save`` lines."""
    inventory = make_inventory(port=6380, save=[])
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    expected = DEFAULT_CONFIG.replace("port 6379\n", "port 6380\n").replace(
        "save 900 1\nsave 300 10\nsave 60 10000\n", ""
    )
    assert hosts["ubuntu"].remote_files[CONF_PATH] == expected.encode()
    # The same override on the shared mapping renders the RedHat pidfile too.
    assert hosts["web1"].remote_files[CONF_PATH] == expected.replace(
        "redis-server.pid", "redis.pid"
    ).encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


@pytest.mark.parametrize(
    ("host", "unit"),
    [("ubuntu", "redis-server.service"), ("web1", "redis.service")],
)
async def test_enabled_false_leaves_the_unit_disabled_but_running(host, unit):
    """``redis_enabled: false`` maps to ``enabled=False`` on the service task."""
    inventory = make_inventory(enabled=False)
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    assert hosts[host].services[unit] == "active"
    assert unit not in hosts[host].enabled_services

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the notification channel ---------------------------------------------------


def test_only_the_config_requests_notify():
    """The directory, package and service names are deliberately not listeners.

    The role's one ``notify:`` sits on the template task; the companion joins it
    for metadata drift (D3). Nothing else in :data:`NOTIFY_RESTART`.
    """
    assert NOTIFY_RESTART == frozenset(
        {
            "Configure Redis",
            "Set Redis configuration attributes",
        }
    )
    assert "Ensure Redis configuration directory" not in NOTIFY_RESTART
    assert "Install Redis" not in NOTIFY_RESTART
    assert "Ensure Redis is started and enabled" not in NOTIFY_RESTART


def test_frozen_constants_are_the_vars_tables():
    """``vars/<OS>.yml`` collapsed to per-family tables: packages, units, modes."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert PACKAGE_DEFAULTS == {"Ubuntu": "redis-server", "RedHat": "redis"}
    assert SERVICES == {"Ubuntu": "redis-server", "RedHat": "redis"}
    assert CONF_PATH == "/etc/redis/redis.conf"
    assert CONF_DIR == "/etc/redis"
    assert CONF_DIR_MODES == {"Ubuntu": "02770", "RedHat": "0750"}
    assert CONF_MODES == {"Ubuntu": "0640", "RedHat": "0644"}
    # D6: the packaged unit's User=/Group=, not root -- the daemon must be able
    # to read the config, and both packagings own /etc/redis redis:redis anyway.
    assert CONF_USER == "redis"
    assert CONF_GROUP == "redis"


# --- the pure helpers, unit-tested directly --------------------------------------


def test_render_matches_the_template_defaults():
    """The Jinja2 render is the template source with every default filled."""
    rendered = render_redis_conf(RedisVars(), "Ubuntu")
    assert rendered == DEFAULT_CONFIG
    assert rendered.endswith("no-appendfsync-on-rewrite no\n\n\n\n\n\n")
    # The bundled template is family-shared; only redis_daemon enters the
    # pidfile line differently (D7).
    assert render_redis_conf(RedisVars(), "RedHat") == REDHAT_CONFIG


def test_render_conditional_branches():
    """Each ``{% if %}`` guard and ``{% for %}`` loop fills its branch exactly."""
    socketed = render_redis_conf(
        RedisVars(unixsocket="/var/run/redis/redis.sock"), "Ubuntu"
    )
    assert "unixsocket /var/run/redis/redis.sock\n" in socketed

    capped = render_redis_conf(RedisVars(maxmemory=134217728), "Ubuntu")
    assert (
        "# maxclients 128\n\nmaxmemory 134217728\n"
        "maxmemory-policy noeviction\nmaxmemory-samples 5\n\nappendonly no\n"
    ) in capped

    keyed = render_redis_conf(RedisVars(requirepass="s3cret"), "Ubuntu")
    assert "requirepass s3cret\n" in keyed

    renamed = render_redis_conf(
        RedisVars(disabled_commands=("FLUSHDB", "KEYS")), "Ubuntu"
    )
    assert 'rename-command FLUSHDB ""\nrename-command KEYS ""\n' in renamed

    extra = render_redis_conf(
        RedisVars(extra_config="# local\nprotected-mode no\n"), "Ubuntu"
    )
    # The trailing ``{{ redis_extra_config }}`` line keeps its own newline, so a
    # value that already ends in one renders a blank final line.
    assert extra.endswith("no-appendfsync-on-rewrite no\n\n\n\n\n# local\nprotected-mode no\n\n")


def test_render_save_loop():
    """The ``save`` for-loop: the default three rules, a custom list, or none."""
    listed = render_redis_conf(RedisVars(save=("3600 1", "60 100")), "Ubuntu")
    assert listed == DEFAULT_CONFIG.replace(
        "save 900 1\nsave 300 10\nsave 60 10000\n", "save 3600 1\nsave 60 100\n"
    )

    empty = render_redis_conf(RedisVars(save=()), "Ubuntu")
    assert empty == DEFAULT_CONFIG.replace(
        "save 900 1\nsave 300 10\nsave 60 10000\n", ""
    )
    assert "\nsave " not in empty


def test_redis_plan_freezes_the_render_and_vars():
    """The plan is the rendered string plus the family's tables, hashable."""
    plan = redis_plan(RedisVars(port=6380, package="redis", enabled=False), "Ubuntu")
    assert isinstance(plan, RedisPlan)
    assert plan.family == "Ubuntu"
    assert plan.config_content == render_redis_conf(RedisVars(port=6380), "Ubuntu")
    assert plan.package == "redis"
    assert plan.service == "redis-server"
    assert plan.dir_mode == "02770"
    assert plan.conf_mode == "0640"
    assert plan.enabled is False
    assert plan.enable_repos == ("epel",)
    assert hash(plan) == hash(
        RedisPlan(
            family="Ubuntu",
            config_content=plan.config_content,
            package="redis",
            service="redis-server",
            dir_mode="02770",
            conf_mode="0640",
            enabled=False,
            enable_repos=("epel",),
        )
    )


def test_redis_plan_substitutes_the_unset_family_table_entries():
    """An undefined package takes the *family's* default, not Debian's (D2)."""
    ubuntu = redis_plan(RedisVars(), "Ubuntu")
    redhat = redis_plan(RedisVars(), "RedHat")
    assert (ubuntu.package, ubuntu.service) == ("redis-server", "redis-server")
    assert (redhat.package, redhat.service) == ("redis", "redis")
    assert (redhat.dir_mode, redhat.conf_mode) == ("0750", "0644")
    assert redhat.config_content == REDHAT_CONFIG


def test_model_is_frozen_and_hashable():
    v = RedisVars()
    assert hash(v) is not None
    with pytest.raises(ValidationError):
        v.port = 6380


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"port": "not-a-number"}, "port"),
        ({"loglevel": "trace"}, "loglevel"),
        ({"appendonly": "true"}, "appendonly"),
        ({"appendfsync": "sometimes"}, "appendfsync"),
        ({"rdbcompression": "1"}, "rdbcompression"),
        ({"package": ""}, "package"),
        ({"dbdir": ""}, "dbdir"),
    ],
)
def test_invalid_role_values_fail_fast(overrides, match):
    """The role's implicit type gates are pydantic rejections now (D5).

    Only an *empty* package is rejected -- a bare ``None`` is the model's
    "undefined, use the family table" default (D2), covered by
    :func:`test_redis_plan_substitutes_the_unset_family_table_entries`.
    """
    inventory = make_inventory(**overrides)
    with pytest.raises(ValidationError, match=match):
        resolve_vars(RedisVars, "redis", inventory)


def test_numeric_strings_coerce_into_the_integer_fields():
    """The one widening over strict types: pydantic's lax int coercion (D5).

    ``"6380"`` binds to ``port`` as ``6380`` (the repo-wide convention, as in
    ``MemcachedVars.port``) and renders identically, so the fail-fast claim
    covers *unreadable* values, not merely differently-typed ones.
    """
    v = resolve_vars(RedisVars, "redis", make_inventory(port="6380"))
    assert v["ubuntu"].port == 6380
    assert "port 6380\n" in render_redis_conf(v["ubuntu"], "Ubuntu")


def test_inventory_role_variables_bind_and_typos_raise():
    """The nested mapping binds bare names; a typo raises RoleVarsError."""
    inventory = make_inventory(
        save=["3600 1"], includes=["/etc/redis/local.conf"], enabled=False
    )
    v = resolve_vars(RedisVars, "redis", inventory)
    # A JSON list arrives normalized to a hashable tuple (§8.1).
    assert v["ubuntu"].save == ("3600 1",)
    assert v["ubuntu"].includes == ("/etc/redis/local.conf",)
    assert v["ubuntu"].enabled is False
    # The RHEL-only knob binds on every host and is live on the RedHat install
    # request only (D4) -- the Ubuntu path ignores it.
    remi = resolve_vars(RedisVars, "redis", make_inventory(enablerepo="remi"))
    assert remi["ubuntu"].enablerepo == "remi"
    assert remi["web1"].enablerepo == "remi"
    assert RedisVars(enablerepo="remi").enablerepo == "remi"

    with pytest.raises(RoleVarsError, match="packagez"):
        resolve_vars(RedisVars, "redis", make_inventory(packagez="x"))
