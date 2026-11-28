# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``memcached`` role (§17.5, §18.13).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, memcached(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable or a frozen constant --
so it is called, not awaited.

The inventory is the three-host family-parity shape: one Ubuntu target, one
RedHat target (the ``vars/RedHat.yml`` + ``memcached-RedHat.conf.j2`` branch
sharing the *same* role mapping, so an override binds on both families), and
one Alpine host the guard must never touch.

The load-bearing assertion is the migration's shape claim from §18.13 -- on
**both** target families: the stream is two waves and the checkpoint is the
**only barrier** -- the configure requests, then
``checkpoint("configure done")`` closing that wave, then the handler wave for
the notified hosts. No ``fact``, no ``act``, no ``control``: a speculative
barrier would break the shape test, which reads the records straight out of
``report.records``. On a converged rerun nothing notifies, so the second
request wave never appears at all (one wave, not two).

**No between-pass bridge is needed**: the simulation's own mutators maintain
every seam the second pass reads -- on Ubuntu ``install_apt_packages`` records
the package and the ``AptUpdateCommand`` arm refreshes ``apt_update_stamp`` to
wall-clock now (so the 86400-second cache window skips on the second apply);
on RedHat ``install_packages`` records it in the dnf-side ``packages`` store
the ``DnfPackages`` fact reads; on both, ``install_file`` writes the config
content and its full stat row, ``chmod_path``/``chown_path`` the metadata
convergence, and the ``SystemctlCommand`` arms the service state and
enablement.

The config file needs no pre-seed: ``files.install``'s spool-and-install
mkdirs its parent (``/etc`` on Ubuntu, ``/etc/sysconfig`` on RedHat) and the
content-idempotent write converges on the second pass. The drift tests do
pre-seed it (right content, wrong mode, and stale content) to drive the two
notification paths the companion and the install each own.
"""

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import MemcachedVars, memcached
from reemote.roles.memcached import (
    CACHE_VALID_TIME,
    CONFIG_FILES,
    DEFAULT_USERS,
    NOTIFY_RESTART,
    SERVICE,
    TARGET_FAMILIES,
    MemcachedPlan,
    memcached_plan,
    render_memcached_conf,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler request keeps ``restart_handler``'s default label, not a name of
#: the role's own -- the notification is read from the notifying request names,
#: the handler logs under the library's generated one.
HANDLER_NAME = "Restart memcached (handler)"

#: The Ubuntu role's destination and family default, spelled out so the
#: assertions name what they pin (they are :data:`CONFIG_FILES` /
#: :data:`DEFAULT_USERS` entries).
UBUNTU_CONFIG = "/etc/memcached.conf"
REDHAT_CONFIG = "/etc/sysconfig/memcached"

#: The role's Debian template rendered with every default, byte-for-byte: the
#: frozen ``ansible_managed`` header, the blank line the empty
#: ``memcached_log_verbosity`` leaves, the string-branch ``-l`` line and the
#: kept trailing newline. Written out by hand (not re-rendered) so a template or
#: environment drift cannot hide behind the same renderer.
DEFAULT_CONFIG = """\
# Ansible managed
# memcached default config file
# 2003 - Jay Bonci <jaybonci@debian.org>
# This configuration file is read by the start-memcached script provided as
# part of the Debian GNU/Linux distribution.

# Run memcached as a daemon. This command is implied, and is not needed for the
# daemon to run. See the README.Debian that comes with this package for more
# information.
-d

# Threads count
-t 4

# Log memcached's output to /var/log/memcached
logfile /var/log/memcached.log


# Start with a cap of 64 megs of memory. It's reasonable, and the daemon default
# Note that the daemon will grow to this size, but does not start out holding this much
# memory
-m 64

# Default connection port is 11211
-p 11211

# Run the daemon as root. The start-memcached will default to running as root if no
# -u command is present in this config file
-u memcache

# Specify which IP address to listen on. The default is to listen on all IP addresses
# This parameter is one of the only security measures that memcached has, so make sure
# it's listening on a firewalled interface.
-l 127.0.0.1

# Limit the number of simultaneous incoming connections. The daemon default is 1024
-c 1024

# Lock down all paged memory. Consult with the README and homepage before you do this
# -k

# Return error when memory is exhausted (rather than removing items)
# -M

# Maximize core file limit
# -r

-I 1m
"""

#: The role's RedHat template rendered with every default, byte-for-byte,
#: written out by hand like :data:`DEFAULT_CONFIG`: the shell assignments, the
#: ``vars/RedHat.yml`` ``memcached`` user substituted for the undefined
#: ``memcached_user`` (D4), and the template's own double space before the
#: ``OPTIONS`` redirect when ``memcached_log_verbosity`` is empty.
REDHAT_DEFAULT_CONFIG = """\
# Ansible managed
# Default connection port is 11211
PORT="11211"

# The user to run memcached as.
USER="memcached"

# Limit the number of simultaneous incoming connections. The daemon default is 1024.
MAXCONN="1024"

# Start with a cap of 64 megs of memory. It's reasonable, and the daemon default
# Note that the daemon will grow to this size, but does not start out holding this much
# memory
CACHESIZE="64"

# Extra options:
# -l Specify which IP address to listen on. The default is to listen on all IP addresses
#    This parameter is one of the only security measures that memcached has, so make sure
#    it's listening on a firewalled interface.
OPTIONS="-l 127.0.0.1 -t 4 -I 1m  >> /var/log/memcached.log 2>&1"
"""


def make_inventory(**overrides) -> list[dict]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine skip.

    The role variables ride in **both** target entries' ``roles`` mapping
    under ``"memcached"`` -- one shared dict, so :func:`resolve_vars` binds an
    override identically on every target family -- and the Alpine host carries
    none: the guard returns it before the vars are ever read. With no
    overrides every ``defaults/main.yml`` value applies, so the renders are
    :data:`DEFAULT_CONFIG` (ubuntu) and :data:`REDHAT_DEFAULT_CONFIG` (web1).
    """
    mapping: dict = {}
    mapping.update(overrides)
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
            "roles": {"memcached": mapping},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "centos",
            "tags": ["redhat_host", "dnf_package_manager"],
            "roles": {"memcached": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "alpine"},
            "group": "alpine",
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock minimal Ubuntu machine with no Memcached installed.

    The apt cache has never been refreshed (so the 86400-second window runs),
    no config file exists yet, and the service is neither running nor enabled.
    """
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


def seed_redhat(host: SimulatedHost) -> None:
    """Pre-state: a stock minimal CentOS machine with no Memcached installed.

    The dnf-side counterpart of :func:`seed`: no package in the ``packages``
    store the ``DnfPackages`` fact reads (and an empty apt-side store, so an
    install reaching the wrong manager is visible), no config file, the service
    neither running nor enabled.
    """
    host.packages = {}
    host.rpm_packages = {}
    host.apt_packages = {}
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

    Both target families get their stock-machine seed; the Alpine entry keeps
    its untouched default state, so a role that reached it would be caught by
    the never-touched assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host)
        elif entry.get("family") == "RedHat":
            seed_redhat(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(MemcachedVars, "memcached", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = memcached(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def names(report, host: str) -> set[str]:
    """Every log entry name of one pass on *host*."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def log(report, host: str) -> dict[str, object]:
    """*host*'s log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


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


def _barrier_shape(report, host: str):
    """*host*'s ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [(r.wave, _kind(r.barrier)) for r in entries if r.barrier is not None]


def _request_waves(report, host: str) -> set[int]:
    """The set of wave numbers that carried at least one request on *host*."""
    return {
        r.wave for r in report.records if r.host == host and r.log is not None
    }


# --- the stream shape (§18.13's falsifier, both target families) --------------


async def test_stream_is_one_checkpoint_and_two_waves():
    """§18.13's shape: the requests, one checkpoint, then the handler wave.

    Exactly one ``checkpoint`` barrier and **no fact/act/control at all** -- the
    plan is entirely static, so anything else would be a barrier added
    speculatively. Requests land in two waves (configure 0, handler 1). The
    RedHat stream has the same shape on four requests instead of five (the
    cache refresh stays Debian-only): no barrier is family-specific.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for host in ("ubuntu", "web1"):
        assert _barrier_shape(report, host) == [(0, ("checkpoint", "configure done"))]
        assert _request_waves(report, host) == {0, 1}

    # The rerun re-derives the same barrier; nothing notifies, so no second
    # request wave appears at all.
    second = await run_role(inventory, hosts)
    for host in ("ubuntu", "web1"):
        assert _barrier_shape(second, host) == _barrier_shape(report, host)
        assert _request_waves(second, host) == {0}


# --- the first pass really deploys the role ----------------------------------


async def test_first_pass_installs_configures_and_notifies():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The package and the 86400-second-window cache refresh (the stamp was absent).
    assert "memcached" in host.apt_packages
    assert host.apt_update_stamp is not None

    # The config: the default render, root-owned 0644, full stat row.
    assert host.remote_files[UBUNTU_CONFIG] == DEFAULT_CONFIG.encode()
    assert host.file_stats[UBUNTU_CONFIG] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(DEFAULT_CONFIG.encode()),
    }

    # The service is started and enabled (the final task, no notify).
    assert host.services["memcached.service"] == "active"
    assert "memcached.service" in host.enabled_services

    # The checkpoint read the config change, so the handler fired on this host.
    entries = log(report, "ubuntu")
    assert entries["Copy Memcached configuration"].changed
    assert entries[HANDLER_NAME].changed
    assert entries[HANDLER_NAME].host == "ubuntu"

    # The whole migration is operations: no shell action ever ran.
    assert host.ran_shells == []


async def test_redhat_first_pass_uses_dnf_and_the_sysconfig_file():
    """The ``vars/RedHat.yml`` branch: dnf install, sysconfig dest, family user.

    Upstream gates its apt task on the Debian family, so RedHat carries four
    configure requests -- no cache refresh -- and the package install rides
    the dnf store (the apt store stays empty). The rendered file is the
    RedHat template with the ``memcached`` default user substituted (D4).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    report = await run_role(inventory, hosts)

    assert "memcached" in host.packages
    assert host.apt_packages == {}
    assert "Update apt cache" not in names(report, "web1")

    assert host.remote_files[REDHAT_CONFIG] == REDHAT_DEFAULT_CONFIG.encode()
    assert host.file_stats[REDHAT_CONFIG] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(REDHAT_DEFAULT_CONFIG.encode()),
    }

    assert host.services["memcached.service"] == "active"
    assert "memcached.service" in host.enabled_services

    entries = log(report, "web1")
    assert entries["Copy Memcached configuration"].changed
    assert entries["Set Memcached configuration attributes"].changed is False
    assert entries[HANDLER_NAME].changed
    assert host.ran_shells == []


async def test_companion_is_quiet_when_install_wrote_the_metadata():
    """``files.install`` writes content *and* mode, so the companion no-ops.

    The companion's purpose is drift on an otherwise-converged file (the java
    precedent), not a first-pass double write -- on both families.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert log(report, "ubuntu")["Set Memcached configuration attributes"].changed is False
    assert log(report, "web1")["Set Memcached configuration attributes"].changed is False


async def test_second_pass_is_a_noop_with_no_handler_wave():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    # The migration's idempotence claim, on both target families: nothing
    # changed anywhere and no handler ran -- stamp fresh, packages present via
    # each family's manager, both configs content-equal with the right
    # metadata, both services running and enabled, so nobody notified.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    for host in ("ubuntu", "web1"):
        assert HANDLER_NAME not in names(second, host)
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["web1"].ran_shells == []


async def test_alpine_host_is_never_touched():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["db1"]

    # The family guard returns before the first yield, so the off-target host is
    # in no wave, emits no log line and its stores never move.
    assert not any(entry.host == "db1" for entry in report.merged().log)
    assert not any(r.host == "db1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apk_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


async def test_dry_preview_plans_the_requests_and_parks_at_the_checkpoint():
    """``dry=True`` never runs a barrier, so the handler wave stays unplanned.

    The role's first barrier is the checkpoint *after* the request wave, so --
    unlike a role that opens with a ``fact`` -- the dry preview does plan all
    the configure requests on both target families (visible in the tree) and
    stops there. Nothing is applied and no notification is reported.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    for host in (hosts["ubuntu"], hosts["web1"]):
        assert host.apt_packages == {}
        assert host.packages == {}
        assert host.apt_update_stamp is None
        assert host.remote_files == {}
        assert host.services == {}
    assert changed_entries(report) == []
    # The planned request records carry no apply log; one barrier record per
    # target host, at wave 0, and no report for it to read.
    for host in ("ubuntu", "web1"):
        assert _barrier_shape(report, host) == [(0, ("checkpoint", "configure done"))]
        assert _request_waves(report, host) == set()
    assert report.merged().log == []


# --- the two notification paths ------------------------------------------------


async def test_metadata_drift_converges_and_notifies():
    """Right content, wrong mode: the companion converges it and queues the restart.

    ``files.install`` is content-idempotent, so the install request stays quiet;
    the paired ``files.file`` reports the mode change -- and its name notifies,
    because Ansible's template reports a change on owner/group/mode drift too
    (D3).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.remote_files[UBUNTU_CONFIG] = DEFAULT_CONFIG.encode()
    host.existing_files.add(UBUNTU_CONFIG)
    host.file_stats[UBUNTU_CONFIG] = {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(DEFAULT_CONFIG.encode()),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")

    assert entries["Copy Memcached configuration"].changed is False
    assert entries["Set Memcached configuration attributes"].changed
    assert entries[HANDLER_NAME].changed
    assert host.file_stats[UBUNTU_CONFIG]["mode"] == 644

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in names(second, "ubuntu")


async def test_content_drift_reinstalls_and_notifies():
    """Stale content: the install request rewrites the file and queues the restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.remote_files[UBUNTU_CONFIG] = b"# stale config\n"
    host.existing_files.add(UBUNTU_CONFIG)
    host.file_stats[UBUNTU_CONFIG] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(b"# stale config\n"),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")

    assert entries["Copy Memcached configuration"].changed
    assert entries[HANDLER_NAME].changed
    assert host.remote_files[UBUNTU_CONFIG] == DEFAULT_CONFIG.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_redhat_content_drift_reinstalls_and_notifies():
    """The sysconfig file's drift path mirrors Ubuntu's: rewrite, notify, converge."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    host.remote_files[REDHAT_CONFIG] = b'PORT="11210"\n'
    host.existing_files.add(REDHAT_CONFIG)
    host.file_stats[REDHAT_CONFIG] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(b'PORT="11210"\n'),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "web1")

    assert entries["Copy Memcached configuration"].changed
    assert entries[HANDLER_NAME].changed
    assert host.remote_files[REDHAT_CONFIG] == REDHAT_DEFAULT_CONFIG.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the override branches ------------------------------------------------------


async def test_listen_ip_list_renders_one_line_per_address():
    """The templates' else-branch: a list renders one ``-l`` per address, both families."""
    inventory = make_inventory(listen_ip=["127.0.0.1", "192.0.2.10"])
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    assert hosts["ubuntu"].remote_files[UBUNTU_CONFIG] == DEFAULT_CONFIG.replace(
        "-l 127.0.0.1\n", "-l 127.0.0.1\n-l 192.0.2.10\n"
    ).encode()
    assert hosts["web1"].remote_files[REDHAT_CONFIG] == REDHAT_DEFAULT_CONFIG.replace(
        '-l 127.0.0.1 ', '-l 127.0.0.1 -l 192.0.2.10 '
    ).encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_empty_listen_ip_renders_no_binding_line():
    """An empty list is a valid Ansible override: no ``-l`` at all, either family."""
    inventory = make_inventory(listen_ip=[])
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    assert b"-l " not in hosts["ubuntu"].remote_files[UBUNTU_CONFIG]
    assert hosts["ubuntu"].remote_files[UBUNTU_CONFIG] == DEFAULT_CONFIG.replace(
        "-l 127.0.0.1\n", ""
    ).encode()
    assert hosts["web1"].remote_files[REDHAT_CONFIG] == REDHAT_DEFAULT_CONFIG.replace(
        '-l 127.0.0.1 ', ''
    ).encode()


async def test_user_and_verbosity_overrides_ride_the_inventory():
    """An explicit ``user`` beats *both* family defaults; ``-v`` fills the gap."""
    inventory = make_inventory(user="daemon", log_verbosity="-v")
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)

    expected = DEFAULT_CONFIG.replace("-u memcache\n", "-u daemon\n").replace(
        "logfile /var/log/memcached.log\n\n\n",
        "logfile /var/log/memcached.log\n-v\n\n",
    )
    assert hosts["ubuntu"].remote_files[UBUNTU_CONFIG] == expected.encode()

    redhat_expected = REDHAT_DEFAULT_CONFIG.replace(
        'USER="memcached"', 'USER="daemon"'
    ).replace("-I 1m  >>", "-I 1m -v >>")
    assert hosts["web1"].remote_files[REDHAT_CONFIG] == redhat_expected.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the notification channel ---------------------------------------------------


def test_only_the_config_requests_notify():
    """The package, cache-refresh and service names are deliberately not listeners.

    The role's one ``notify:`` sits on the template task; the companion joins it
    for metadata drift (D3). Nothing else in :data:`NOTIFY_RESTART`.
    """
    assert NOTIFY_RESTART == frozenset(
        {
            "Copy Memcached configuration",
            "Set Memcached configuration attributes",
        }
    )
    assert "Install Memcached" not in NOTIFY_RESTART
    assert "Update apt cache" not in NOTIFY_RESTART
    assert "Ensure Memcached is started and enabled" not in NOTIFY_RESTART


def test_frozen_constants_are_the_os_vars_tables():
    """``vars/Debian.yml`` and ``vars/RedHat.yml`` collapsed to per-family tables."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert CONFIG_FILES == {
        "Ubuntu": "/etc/memcached.conf",
        "RedHat": "/etc/sysconfig/memcached",
    }
    assert DEFAULT_USERS == {"Ubuntu": "memcache", "RedHat": "memcached"}
    assert CACHE_VALID_TIME == 86400
    assert SERVICE == "memcached"


# --- the pure helpers, unit-tested directly --------------------------------------


def test_render_matches_the_template_defaults():
    """Both family renders are the template sources with every default filled."""
    assert render_memcached_conf(MemcachedVars(), "Ubuntu") == DEFAULT_CONFIG
    assert render_memcached_conf(MemcachedVars(), "RedHat") == REDHAT_DEFAULT_CONFIG
    assert DEFAULT_CONFIG.endswith("-I 1m\n")
    assert REDHAT_DEFAULT_CONFIG.endswith('2>&1"\n')


def test_render_listen_ip_shapes():
    """The str-or-sequence shape: one line, many lines, or none -- both templates."""
    defaults = render_memcached_conf(MemcachedVars(), "Ubuntu")

    listed = render_memcached_conf(MemcachedVars(listen_ip=("127.0.0.1", "192.0.2.10")), "Ubuntu")
    assert listed == defaults.replace("-l 127.0.0.1\n", "-l 127.0.0.1\n-l 192.0.2.10\n")

    empty = render_memcached_conf(MemcachedVars(listen_ip=()), "Ubuntu")
    assert empty == defaults.replace("-l 127.0.0.1\n", "")

    redhat = render_memcached_conf(MemcachedVars(), "RedHat")
    listed_rh = render_memcached_conf(
        MemcachedVars(listen_ip=("10.0.0.1", "10.0.0.2")), "RedHat"
    )
    assert listed_rh == redhat.replace(
        "-l 127.0.0.1 ", "-l 10.0.0.1 -l 10.0.0.2 "
    )

    empty_rh = render_memcached_conf(MemcachedVars(listen_ip=()), "RedHat")
    # The ``-l`` probes ride the OPTIONS line only -- the comment above it
    # literally contains ``# -l `` and stays in every render.
    options = next(
        line for line in empty_rh.splitlines() if line.startswith("OPTIONS=")
    )
    assert "-l " not in options
    assert 'OPTIONS="-t 4 -I 1m  >>' in empty_rh


def test_render_user_default_is_per_family():
    """``None`` means Ansible's "not defined": each family's ``__memcached_user``."""
    assert "-u memcache\n" in render_memcached_conf(MemcachedVars(), "Ubuntu")
    assert 'USER="memcached"\n' in render_memcached_conf(MemcachedVars(), "RedHat")
    # An explicit user wins over both family defaults, as the inventory
    # variable won over the ``set_fact``.
    assert "-u custom\n" in render_memcached_conf(MemcachedVars(user="custom"), "Ubuntu")
    assert 'USER="custom"' in render_memcached_conf(
        MemcachedVars(user="custom"), "RedHat"
    )


def test_memcached_plan_freezes_the_render_and_destination():
    """The plan is the family's dest plus one rendered string, frozen and hashable."""
    plan = memcached_plan(MemcachedVars(memory_limit=128), "Ubuntu")
    assert isinstance(plan, MemcachedPlan)
    assert plan.family == "Ubuntu"
    assert plan.dest == "/etc/memcached.conf"
    assert plan.config_content == render_memcached_conf(
        MemcachedVars(memory_limit=128), "Ubuntu"
    )
    assert "-m 128\n" in plan.config_content
    assert hash(plan) == hash(
        MemcachedPlan(
            family="Ubuntu",
            dest="/etc/memcached.conf",
            config_content=plan.config_content,
        )
    )

    redhat_plan = memcached_plan(MemcachedVars(), "RedHat")
    assert redhat_plan.dest == "/etc/sysconfig/memcached"
    assert 'CACHESIZE="64"' in redhat_plan.config_content


def test_model_is_frozen_and_hashable():
    v = MemcachedVars()
    assert hash(v) is not None
    assert v.user is None
    with pytest.raises(ValidationError):
        v.port = 11212


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"user": 42}, "user"),
        ({"log_file": None}, "log_file"),
        ({"log_verbosity": 1}, "log_verbosity"),
        ({"max_item_size": 1}, "max_item_size"),
        ({"listen_ip": 42}, "listen_ip"),
        ({"listen_ip": [42]}, "listen_ip"),
        ({"user": ""}, "user"),
        ({"max_item_size": ""}, "max_item_size"),
    ],
)
def test_invalid_role_values_fail_fast(overrides, match):
    """The old example's ``TypeError`` gates are pydantic rejections now (D5)."""
    inventory = make_inventory(**overrides)
    with pytest.raises(ValidationError, match=match):
        resolve_vars(MemcachedVars, "memcached", inventory)


def test_numeric_strings_coerce_into_the_integer_fields():
    """The one widening over the old example: pydantic's lax int coercion (D5).

    ``"11211"`` binds to ``port`` as ``11211`` (the repo-wide convention, as in
    ``ApacheVars.listen_port``) and renders identically, so the fail-fast claim
    covers *unreadable* values, not merely differently-typed ones.
    """
    v = resolve_vars(MemcachedVars, "memcached", make_inventory(port="11212"))
    assert v["ubuntu"].port == 11212
    assert "-p 11212\n" in render_memcached_conf(v["ubuntu"], "Ubuntu")


def test_inventory_role_variables_bind_and_typos_raise():
    """The nested mapping binds bare names on every target host; a typo raises.

    Both targets share one mapping dict, so the same override binds on the
    Ubuntu and the RedHat entry alike (the family-parity harness rule).
    """
    inventory = make_inventory(threads=8, listen_ip=["127.0.0.1", "192.0.2.10"])
    v = resolve_vars(MemcachedVars, "memcached", inventory)
    assert v["ubuntu"].threads == 8
    assert v["web1"].threads == 8
    # A JSON list arrives normalized to a hashable tuple (§8.1).
    assert v["ubuntu"].listen_ip == ("127.0.0.1", "192.0.2.10")
    assert v["web1"].listen_ip == ("127.0.0.1", "192.0.2.10")

    with pytest.raises(RoleVarsError, match="packagez"):
        resolve_vars(MemcachedVars, "memcached", make_inventory(packagez="x"))
