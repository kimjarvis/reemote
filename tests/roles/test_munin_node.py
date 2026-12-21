# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``munin_node`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, munin_node(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable, a frozen constant or a
controller-side file the body reads while it builds the plan -- so it is called,
not awaited. Only the ``files.download_url`` fetch needs stubbing, and it is stubbed
the way every other ``files.download_url`` caller stubs it: the module-level
``_fetch_url_bytes`` seam, requested explicitly by the tests that install a
remote plugin.

The inventory is the three-host family-parity shape: one Ubuntu target, one
RedHat target (``vars/RedHat.yml``'s log path plus the ``yum``/EPEL task, sharing
the *same* role mapping so an override binds on both families), and one Alpine
host the guard must never touch -- upstream ships no Alpine support, so none is
offered here.

The load-bearing assertion is the migration's shape claim: **two waves on a
fresh host, one on a converged host, and the checkpoint is the only barrier** --
the package, the two rendered files with their metadata companions, the plugin
installs, downloads and symlinks, then ``checkpoint("configure done")``, then the
handler wave for the notified hosts. No ``fact``, no ``act``, no ``control``: the
play's only between-task read was ``include_vars``, which froze to the two
per-family tables, so a speculative barrier would break the shape test that reads
the records straight out of ``report.records``. The plugin loops do not change
that shape; they only make the single wave longer.

**No between-pass bridge is needed**: the simulation's own mutators maintain
every seam the second pass reads -- ``install_apt_packages``/``install_packages``
for the two package managers, ``install_file`` for the config content and its
full stat row, the simulated ``ln``/``rm -f`` for ``links``/``link_stats``, the
``chmod``/``chown`` arms for the metadata companions and the ``SystemctlCommand``
arms for the service state and enablement. The converged rerun therefore proves
the role, not the seed: nothing changes anywhere, nobody notifies, and the
handler wave disappears instead of going quiet.

The config file needs no pre-seed: ``files.install``'s spool-and-install
``mkdir -p``'s the parent (``/etc/munin``, ``/etc/munin/plugin-conf.d``,
``/usr/share/munin/plugins``) and ``files.link`` creates ``/etc/munin/plugins``.
The drift tests do pre-seed the two config files and one symlink -- stale content,
a wrong mode, a wrong target -- to drive each notification path separately, since
the role has five of them (deviation D3).
"""

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.core import Privilege
from reemote.modules.files import files as files_module
from reemote.roles import (
    MuninInstallPlugin,
    MuninNodeVars,
    MuninPlugin,
    munin_node,
)
from reemote.roles.munin_node import (
    CONF_ATTRIBUTES,
    CONF_INSTALL,
    CONF_MODE,
    CONF_PATH,
    EPEL_REPO,
    LOG_BY_FAMILY,
    PID_BY_FAMILY,
    PLUGIN_CONF_ATTRIBUTES,
    PLUGIN_CONF_INSTALL,
    PLUGIN_CONF_PATH,
    PLUGIN_MODE,
    SERVICE,
    SERVICE_NAME,
    TARGET_FAMILIES,
    MuninNodePlan,
    _PluginLink,
    _RemotePlugin,
    local_plugin_names,
    munin_node_plan,
    notifying_names,
    plugin_link_name,
    read_plugin_source,
    remote_plugin_names,
    render_munin_node_conf,
    render_plugin_conf,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler keeps ``restart_handler``'s default label; the notification is read
#: from the requesting names, and the handler logs under the library's own.
HANDLER_NAME = "Restart munin-node (handler)"

#: The upstream example's own remote plugin, so the offline run exercises the
#: ``get_url`` branch with a plausible URL (the fetch is stubbed, never made).
REMOTE_URL = (
    "https://raw.githubusercontent.com/ohitz/phpfpm-multi-munin-plugin/master/phpfpm-multi"
)
REMOTE_BASENAME = "phpfpm-multi"
REMOTE_PLUGIN_PATH = f"/usr/share/munin/plugins/{REMOTE_BASENAME}"

#: A text body: munin plugins are shell/python scripts, so this rides
#: ``files.download_url``'s ``FileContents`` idempotence path rather than the sha1 one.
FAKE_PLUGIN = b"#!/bin/bash\n# a canned munin plugin\n"

#: The role's Debian-family render with every default, byte-for-byte: the
#: ``vars/Debian.yml`` log path, the two ``allow`` regexp lines, the empty
#: ``host_name``/cidr blocks leaving their surrounding blank lines, and the
#: template's single trailing newline. Written out by hand (not re-rendered) so a
#: template or environment drift cannot hide behind the same renderer.
UBUNTU_DEFAULT_CONF = r"""#
# Example config-file for munin-node
#

log_level 4
log_file /var/log/munin/munin-node.log
pid_file /var/run/munin/munin-node.pid

background 1
setsid 1

user root
group root

# This is the timeout for the whole transaction.
# Units are in sec. Default is 15 min
# global_timeout 900

# This is the timeout for each plugin.
# Units are in sec. Default is 1 min
# timeout 60

# Regexps for files to ignore
ignore_file [\#~]$
ignore_file DEADJOE$
ignore_file \.bak$
ignore_file %$
ignore_file \.dpkg-(tmp|new|old|dist)$
ignore_file \.rpm(save|new)$
ignore_file \.pod$

# Set this if the client doesn't report the correct hostname when
# telnetting to localhost, port 4949

# A list of addresses that are allowed to connect.  This must be a
# regular expression, since Net::Server does not understand CIDR-style
# network notation unless the perl module Net::CIDR is installed.  You
# may repeat the allow line as many times as you'd like

allow ^127\.0\.0\.1$
allow ^::1$

# If you have installed the Net::CIDR perl module, you can use one or more
# cidr_allow and cidr_deny address/mask patterns.  A connecting client must
# match any cidr_allow, and not match any cidr_deny.  Note that a netmask
# *must* be provided, even if it's /32
#
# Example:
#
# cidr_allow 127.0.0.1/32
# cidr_allow 192.0.2.0/24
# cidr_deny  192.0.2.42/32

# Which address to bind to;
host *

# And which port
port 4949
"""

#: ``vars/RedHat.yml``'s one difference, and the only difference between the two
#: family renders: the daemon log lives in a unit-named directory.
REDHAT_DEFAULT_CONF = UBUNTU_DEFAULT_CONF.replace(
    "log_file /var/log/munin/munin-node.log",
    "log_file /var/log/munin-node/munin-node.log",
)

#: One ``[section]`` block of ``plugin-conf.j2``: the heading, one directive per
#: mapping entry in insertion order, and the blank line that separates sections.
PLUGIN_CONF_SECTION = "[ps_test]\nenv.regex bash\nenv.name bash\n\n"

#: The overrides that exercise every stage of the role at once: both conditional
#: template blocks, one section of plugin configuration, one downloaded plugin
#: and two symlinks -- one of them the README's ``if_eth0`` -> ``if_`` rename.
RICH: dict = {
    "host_name": "node1.example.com",
    "allowed_cidrs": ["10.0.0.0/8", "2001:db8::/32"],
    "denied_cidrs": ["10.42.0.0/16"],
    "config": {"ps_test": {"env.regex": "bash", "env.name": "bash"}},
    "plugins": [{"name": "uptime"}, {"name": "if_eth0", "plugin": "if_"}],
    "install_plugins": [{"remote_src": REMOTE_URL}],
}


def make_inventory(**overrides) -> list[dict]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine skip.

    The role variables ride in **both** target entries' ``roles`` mapping under
    ``"munin_node"`` -- one shared dict, so :func:`resolve_vars` binds an override
    identically on every target family -- and the Alpine host carries none: the
    guard returns it before the vars are ever read. With no overrides every
    ``defaults/main.yml`` value applies, so the renders are
    :data:`UBUNTU_DEFAULT_CONF` and :data:`REDHAT_DEFAULT_CONF` and the plugin
    lists are empty.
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
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"munin_node": mapping},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["redhat_host", "dnf_package_manager"],
            "roles": {"munin_node": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "alpine"},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock target machine (either family) with no munin-node yet.

    Nothing munin: no package in either manager's store, no file under
    ``/etc/munin`` or ``/usr/share/munin/plugins``, no plugin symlink, and the
    service neither running nor enabled. The empty stores are what makes the
    first pass a real install and the second a real no-op.
    """
    host.apt_packages = {}
    host.packages = {}
    host.rpm_packages = {}
    host.apt_sources = []
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.links = {}
    host.link_stats = {}
    host.services = {}
    host.enabled_services = set()
    host.os_groups = ["root", "sudo"]
    host.os_users = {}


def make_hosts(inventory: list[dict]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Both target families get the same stock-machine seed; the Alpine entry keeps
    its untouched default state, so a role that reached it would be caught by the
    never-touched assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in TARGET_FAMILIES:
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(MuninNodeVars, "munin_node", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barrier.
        return hosts[entry["host"]]

    deploy = munin_node(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def names(report, host: str) -> set[str]:
    """Every log entry name of one pass on *host*."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def order(report, host: str) -> list[str]:
    """*host*'s log entry names of one pass, in the order they were reported."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def log(report, host: str) -> dict[str, object]:
    """*host*'s log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def request_record(report, name: str, host: str = "ubuntu"):
    """The one planning record whose request is called *name* on *host*."""
    return next(
        record
        for record in report.records
        if record.planned is not None
        and record.planned.request.name == name
        and record.host == host
    )


def request_kwargs(report, name: str, host: str = "ubuntu") -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    return request_record(report, name, host).planned.request.kwargs


def _kind(barrier) -> tuple:
    """Classify one barrier record for the shape assertion.

    A ``fact`` barrier names the fact class it reads; a ``checkpoint`` names
    itself. An ``act``/``control`` barrier falls through to a distinct label, so a
    speculatively-added barrier breaks the shape test rather than hiding.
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
    return {r.wave for r in report.records if r.host == host and r.log is not None}


# --- the stream shape (the one-checkpoint claim, both target families) ---------


async def test_stream_is_one_checkpoint_and_two_waves():
    """The role's shape: the requests, one checkpoint, then the handler wave.

    Exactly one ``checkpoint`` barrier and **no fact/act/control at all** -- the
    plan is entirely static, so anything else would be a barrier added
    speculatively. Requests land in two waves (configure 0, handler 1). The
    RedHat stream has the same shape on the same six requests: the family switch
    picks a package manager, never a barrier.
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


async def test_plugin_loops_add_requests_not_barriers(canned_fetch):
    """The three loops lengthen wave 0; they never add a barrier (D7).

    A downloaded plugin, two symlinks and one config section are the role's
    whole dynamic surface, and every one of them is a request the plan already
    knew about -- which is why the dry preview below can list them all.
    """
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for host in ("ubuntu", "web1"):
        assert _barrier_shape(report, host) == [(0, ("checkpoint", "configure done"))]
        assert _request_waves(report, host) == {0, 1}
        # 1 package + 2 config writes + 2 companions + 1 download + 1 companion
        # + 2 links + 1 service + 1 handler.
        assert len(order(report, host)) == 11


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_configures_and_notifies():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The package, through the family's own manager.
    assert "munin-node" in host.apt_packages
    install_name = "Ensure munin-node is installed (Debian)"
    assert request_kwargs(report, install_name)["packages"] == (SERVICE,)
    record = request_record(report, install_name)
    assert record.planned.request.sudo is Privilege.ON

    # The main config: the default render, root-owned 0644, full stat row.
    assert host.remote_files[CONF_PATH] == UBUNTU_DEFAULT_CONF.encode()
    assert host.file_stats[CONF_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(UBUNTU_DEFAULT_CONF.encode()),
    }

    # The plugin fragment is written even with no configuration at all (D11).
    assert host.remote_files[PLUGIN_CONF_PATH] == b""
    assert host.file_stats[PLUGIN_CONF_PATH]["mode"] == 644

    # The service is started and enabled (the final task, no notify).
    assert host.services["munin-node.service"] == "active"
    assert "munin-node.service" in host.enabled_services

    # The checkpoint read the config change, so the handler fired on this host.
    entries = log(report, "ubuntu")
    assert entries[CONF_INSTALL].changed
    assert entries[HANDLER_NAME].changed
    assert entries[HANDLER_NAME].host == "ubuntu"

    # The whole migration is operations: no shell action ever ran.
    assert host.ran_shells == []


async def test_redhat_first_pass_uses_dnf_epel_and_its_own_log_path():
    """The ``vars/RedHat.yml`` + ``yum: enablerepo=epel`` branch (D4, D10).

    The install carries the additive ``--enablerepo`` scope, lands in the dnf
    store and leaves the apt store empty, and the rendered config names the
    RedHat log directory.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    report = await run_role(inventory, hosts)

    assert "munin-node" in host.packages
    assert host.apt_packages == {}
    install_name = "Ensure munin-node is installed (RedHat)"
    kwargs = request_kwargs(report, install_name, "web1")
    assert kwargs["packages"] == (SERVICE,)
    assert kwargs["enable_repos"] == (EPEL_REPO,)
    record = request_record(report, install_name, "web1")
    assert record.planned.request.sudo is Privilege.ON

    assert host.remote_files[CONF_PATH] == REDHAT_DEFAULT_CONF.encode()
    redhat_log = f"log_file {LOG_BY_FAMILY['RedHat']}\n"
    assert redhat_log in host.remote_files[CONF_PATH].decode()
    assert host.file_stats[CONF_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(REDHAT_DEFAULT_CONF.encode()),
    }
    assert host.remote_files[PLUGIN_CONF_PATH] == b""
    assert host.services["munin-node.service"] == "active"
    assert log(report, "web1")[HANDLER_NAME].changed
    assert host.ran_shells == []


async def test_companion_is_quiet_when_install_wrote_the_metadata():
    """``files.install`` writes content *and* metadata, so the companion no-ops.

    The companion's purpose is drift on an otherwise-converged file (D3), not a
    first-pass double write -- on both families and for both config files.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ubuntu = log(report, "ubuntu")
    assert ubuntu[CONF_ATTRIBUTES].changed is False
    assert ubuntu[PLUGIN_CONF_ATTRIBUTES].changed is False
    web1 = log(report, "web1")
    assert web1[CONF_ATTRIBUTES].changed is False
    assert web1[PLUGIN_CONF_ATTRIBUTES].changed is False


async def test_second_pass_is_a_noop_with_no_handler_wave():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    # The migration's idempotence claim, on both target families: nothing changed
    # anywhere and no handler ran -- packages present via each family's manager,
    # both configs content-equal with the right metadata, both services running
    # and enabled, so nobody notified.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    for host in ("ubuntu", "web1"):
        assert HANDLER_NAME not in names(second, host)
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["web1"].ran_shells == []


async def test_alpine_host_is_never_touched(canned_fetch):
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["db1"]

    # The guard returns before the first yield (D1), so the off-target host
    # is in no wave, emits no log line and its stores never move.
    assert not any(entry.host == "db1" for entry in report.merged().log)
    assert not any(r.host == "db1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.links == {}
    assert skipped.apk_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []
    # Two target hosts fetched; the skipped one added no third call.
    assert len(canned_fetch) == 2


async def test_dry_preview_plans_the_requests_and_parks_at_the_checkpoint(canned_fetch):
    """``dry=True`` never runs a barrier, so the handler wave stays unplanned.

    The role's first barrier is the checkpoint *after* the request wave, so --
    unlike a role that opens with a ``fact`` -- the dry preview does plan every
    request, the plugin loops included, and stops there. Nothing is applied and
    no notification is reported.
    """
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    for host in (hosts["ubuntu"], hosts["web1"]):
        assert host.apt_packages == {}
        assert host.packages == {}
        assert host.remote_files == {}
        assert host.links == {}
        assert host.services == {}
    assert changed_entries(report) == []
    for host in ("ubuntu", "web1"):
        assert _barrier_shape(report, host) == [(0, ("checkpoint", "configure done"))]
        assert _request_waves(report, host) == set()
    assert report.merged().log == []


# --- the plugin loops ----------------------------------------------------------


@pytest.fixture
def canned_fetch(monkeypatch):
    """Replace the control-side plugin fetch with a canned-bytes stub.

    ``files.download_url`` looks ``_fetch_url_bytes`` up as a module global at call
    time, so patching the module attribute redirects the fetch. Returns the list
    of URLs the stub was called with, so a test can assert both that the fetch
    happened and that the local-``src`` path never reaches it. Every inventory
    carrying an ``install_plugins`` ``remote_src`` needs this fixture -- a remote
    plugin is staged as the request is built, so even the ``dry`` preview fetches
    one body per target host.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return FAKE_PLUGIN

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


async def test_remote_plugin_is_downloaded_and_made_executable(canned_fetch):
    """The ``get_url`` loop: control-side fetch, ``0755`` install (D3, D10).

    The URL's basename becomes the installed file's name, the file lands in
    :attr:`MuninNodeVars.plugin_src_path` (the *source* directory, not the enabled
    one) and its mode is the task's ``0755``. Its name notifies, because Ansible's
    ``get_url`` reports a change and notifies too.
    """
    inventory = make_inventory(install_plugins=[{"remote_src": REMOTE_URL}])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    install_name, attrs_name = remote_plugin_names(REMOTE_BASENAME)

    # One fetch per target host: ``files.download_url`` pulls the body on the
    # controller as each host's request is staged, and ``run_waves`` passes once.
    assert canned_fetch == [REMOTE_URL, REMOTE_URL]
    assert host.remote_files[REMOTE_PLUGIN_PATH] == FAKE_PLUGIN
    assert host.file_stats[REMOTE_PLUGIN_PATH]["mode"] == 755
    entries = log(report, "ubuntu")
    assert entries[install_name].changed
    assert entries[attrs_name].changed is False
    assert entries[HANDLER_NAME].changed

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in names(second, "ubuntu")


async def test_local_plugin_is_installed_from_the_controller_file(
    tmp_path, canned_fetch
):
    """The ``copy:`` loop, with ``src`` read controller-side (D5).

    Upstream resolved a bare ``src`` against the role's own ``files/`` directory;
    a library role has no such directory, so the field is a path the body reads
    while it builds the plan, and its basename names the installed file.
    """
    source = tmp_path / "redis_"
    source.write_bytes(b"#!/usr/bin/env python3\nprint('config')\n")
    inventory = make_inventory(install_plugins=[{"src": str(source)}])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    install_name, attrs_name = local_plugin_names("redis_")

    assert canned_fetch == [], "a local src must not reach the download loop"
    assert host.remote_files["/usr/share/munin/plugins/redis_"] == source.read_bytes()
    assert host.file_stats["/usr/share/munin/plugins/redis_"]["mode"] == 755
    entries = log(report, "ubuntu")
    assert entries[install_name].changed
    assert entries[attrs_name].changed is False
    assert entries[HANDLER_NAME].changed

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_local_plugins_install_before_remote_ones(tmp_path, canned_fetch):
    """One list, two upstream passes: every ``src`` item, then every URL (D7).

    The role ran its ``copy`` task over the whole list and only then its
    ``get_url`` task, so a mixed list installs all local plugins first even though
    the URL item comes first in the inventory.
    """
    local = tmp_path / "local_plugin"
    local.write_text("#!/bin/sh\n")
    inventory = make_inventory(
        install_plugins=[{"remote_src": REMOTE_URL}, {"src": str(local)}]
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ubuntu_order = order(report, "ubuntu")
    local_index = ubuntu_order.index(local_plugin_names("local_plugin")[0])
    remote_index = ubuntu_order.index(remote_plugin_names(REMOTE_BASENAME)[0])
    assert local_index < remote_index
    assert canned_fetch == [REMOTE_URL, REMOTE_URL]


async def test_plugin_symlinks_are_created_in_the_dest_directory(canned_fetch):
    """The ``file: state=link`` loop, with ``item.plugin | default(item.name)``.

    ``uptime`` links to itself; ``if_eth0`` links to the packaged ``if_`` plugin,
    the README's own case. Both targets are absolute paths under
    :attr:`MuninNodeVars.plugin_src_path`, and the link's mode is dropped (a symlink
    has no mode of its own to set).
    """
    inventory = make_inventory(
        plugins=[{"name": "uptime"}, {"name": "if_eth0", "plugin": "if_"}]
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert host.links["/etc/munin/plugins/uptime"] == "/usr/share/munin/plugins/uptime"
    assert host.links["/etc/munin/plugins/if_eth0"] == "/usr/share/munin/plugins/if_"
    entries = log(report, "ubuntu")
    assert entries[plugin_link_name("uptime")].changed
    assert entries[plugin_link_name("if_eth0")].changed
    assert "mode" not in request_kwargs(report, plugin_link_name("uptime"))

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in names(second, "ubuntu")


async def test_custom_plugin_paths_are_concatenated_not_joined(canned_fetch):
    """The trailing slash is part of the value, as the task strings had it (D9).

    A custom source/destination pair moves the download and both symlinks, and the
    concatenation means the caller supplies the separator.
    """
    inventory = make_inventory(
        plugin_src_path="/opt/munin-src/",
        plugin_dest_path="/opt/munin-enabled/",
        plugins=[{"name": "uptime"}],
        install_plugins=[{"remote_src": REMOTE_URL}],
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)

    assert host.remote_files["/opt/munin-src/phpfpm-multi"] == FAKE_PLUGIN
    assert host.links["/opt/munin-enabled/uptime"] == "/opt/munin-src/uptime"


async def test_missing_local_plugin_source_fails_before_any_host_is_contacted(tmp_path):
    """The plan is built in the body, so a bad ``src`` is a pre-flight error (D5).

    Driving the deploy generator directly shows the failure arrives on the first
    ``next()`` -- before a request is yielded, so the host is never reached.
    """
    v = resolve_vars(
        MuninNodeVars,
        "munin_node",
        make_inventory(install_plugins=[{"src": str(tmp_path / "absent-plugin")}]),
    )
    host = SimulatedHost.from_inventory(make_inventory()[0])
    seed(host)
    deploy = munin_node(v)

    with pytest.raises(FileNotFoundError):
        next(iter(deploy(host)))
    assert host.remote_files == {}
    assert host.links == {}


# --- the five notification paths (deviation D3) ---------------------------------


async def test_conf_content_drift_reinstalls_and_notifies():
    """Stale main config: the install request rewrites it and queues the restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    host.remote_files[CONF_PATH] = b"port 1234\n"
    host.file_stats[CONF_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(b"port 1234\n"),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")
    assert entries[CONF_INSTALL].changed
    assert entries[HANDLER_NAME].changed
    assert host.remote_files[CONF_PATH] == UBUNTU_DEFAULT_CONF.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_conf_metadata_drift_converges_and_notifies():
    """Right content, wrong mode: the companion converges it and queues the restart.

    ``files.install`` is idempotent on *content* only, so the install stays quiet
    while the paired ``files.file`` reports the mode change -- and its name
    notifies, because Ansible's ``template`` reports a change on owner/group/mode
    drift as well (D3).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    host.file_stats[CONF_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(UBUNTU_DEFAULT_CONF.encode()),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")
    assert entries[CONF_INSTALL].changed is False
    assert entries[CONF_ATTRIBUTES].changed
    assert entries[HANDLER_NAME].changed
    assert host.file_stats[CONF_PATH]["mode"] == 644

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in names(second, "ubuntu")


async def test_plugin_conf_content_drift_notifies(canned_fetch):
    """The second template task has its own pair of names and its own path."""
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["web1"]
    host.remote_files[PLUGIN_CONF_PATH] = b"[stale]\nuser nobody\n\n"
    host.file_stats[PLUGIN_CONF_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(b"[stale]\nuser nobody\n\n"),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "web1")
    assert entries[PLUGIN_CONF_INSTALL].changed
    assert entries[PLUGIN_CONF_ATTRIBUTES].changed is False
    assert entries[HANDLER_NAME].changed
    assert host.remote_files[PLUGIN_CONF_PATH] == PLUGIN_CONF_SECTION.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_plugin_link_drift_repoints_and_notifies():
    """A symlink aimed at the wrong plugin is removed, recreated and reported."""
    inventory = make_inventory(plugins=[{"name": "uptime", "plugin": "if_"}])
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    path = "/etc/munin/plugins/uptime"
    host.links[path] = "/usr/share/munin/plugins/elsewhere"
    host.link_stats[path] = {
        "mode": 777,
        "user": "root",
        "group": "root",
        "link_target": "/usr/share/munin/plugins/elsewhere",
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")
    assert entries[plugin_link_name("uptime")].changed
    assert entries[HANDLER_NAME].changed
    assert host.links[path] == "/usr/share/munin/plugins/if_"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_redhat_content_drift_reinstalls_and_notifies():
    """The RedHat branch drifts exactly like Ubuntu's: rewrite, notify, converge."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["web1"]
    host.remote_files[CONF_PATH] = b"host 127.0.0.1\n"
    host.file_stats[CONF_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(b"host 127.0.0.1\n"),
    }

    report = await run_role(inventory, hosts)
    entries = log(report, "web1")
    assert entries[CONF_INSTALL].changed
    assert entries[HANDLER_NAME].changed
    assert host.remote_files[CONF_PATH] == REDHAT_DEFAULT_CONF.encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- who may notify ------------------------------------------------------------


async def test_only_the_service_moving_does_not_notify():
    """``Ensure munin-node is running`` carries no ``notify`` upstream, so none here.

    With every file converged and the unit stopped and disabled, exactly one
    request changes and the handler wave never appears -- the checkpoint sees no
    notifying name.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    host.services["munin-node.service"] = "inactive"
    host.enabled_services.discard("munin-node.service")

    report = await run_role(inventory, hosts)
    entries = log(report, "ubuntu")
    assert entries[SERVICE_NAME].changed
    assert changed_entries(report) == [entries[SERVICE_NAME]]
    assert HANDLER_NAME not in names(report, "ubuntu")
    assert host.services["munin-node.service"] == "active"


async def test_only_the_package_moving_does_not_notify():
    """The install task is the other silent one: present/absent, never a notify."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["web1"]
    del host.packages["munin-node"]

    report = await run_role(inventory, hosts)
    entries = log(report, "web1")
    install_name = "Ensure munin-node is installed (RedHat)"
    assert entries[install_name].changed
    assert changed_entries(report) == [entries[install_name]]
    assert HANDLER_NAME not in names(report, "web1")


async def test_notification_is_per_host(canned_fetch):
    """``changed_hosts`` is host-granular: one drifted host, one restart.

    Only Ubuntu's config is made stale, so the checkpoint names Ubuntu alone and
    the RedHat host's stream ends at the checkpoint -- no second wave on it.
    """
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].remote_files[CONF_PATH] = b"host 10.0.0.1\n"

    report = await run_role(inventory, hosts)
    assert log(report, "ubuntu")[HANDLER_NAME].changed
    assert HANDLER_NAME not in names(report, "web1")
    assert _request_waves(report, "web1") == {0}
    assert _request_waves(report, "ubuntu") == {0, 1}


# --- the templates, unit-tested directly ---------------------------------------


def test_render_matches_the_template_defaults():
    """Both family renders are the template sources with every default filled."""
    assert render_munin_node_conf(MuninNodeVars(), "Ubuntu") == UBUNTU_DEFAULT_CONF
    assert render_munin_node_conf(MuninNodeVars(), "RedHat") == REDHAT_DEFAULT_CONF
    assert UBUNTU_DEFAULT_CONF.endswith("port 4949\n")
    assert len(UBUNTU_DEFAULT_CONF.encode()) + 5 == len(REDHAT_DEFAULT_CONF.encode())


def test_render_host_name_and_cidr_blocks():
    """The two conditional blocks: an empty ``host_name`` leaves no line at all."""
    plain = render_munin_node_conf(MuninNodeVars(), "Ubuntu")
    assert "\nhost_name " not in plain
    assert "\ncidr_" not in plain

    rich = MuninNodeVars(**RICH)
    expected = plain.replace(
        "telnetting to localhost, port 4949\n\n",
        "telnetting to localhost, port 4949\nhost_name node1.example.com\n\n",
    ).replace(
        "# cidr_deny  192.0.2.42/32\n\n",
        "# cidr_deny  192.0.2.42/32\n"
        "cidr_allow 10.0.0.0/8\n"
        "cidr_allow 2001:db8::/32\n"
        "cidr_deny 10.42.0.0/16\n\n",
    )
    assert render_munin_node_conf(rich, "Ubuntu") == expected


def test_render_empty_allowed_ips_omits_the_allow_lines():
    """An empty ``munin_node_allowed_ips`` is a valid override: no ``allow`` line."""
    empty = render_munin_node_conf(MuninNodeVars(allowed_ips=()), "Ubuntu")
    assert "\nallow " not in empty
    assert empty == UBUNTU_DEFAULT_CONF.replace(
        "allow ^127\\.0\\.0\\.1$\nallow ^::1$\n\n", "\n"
    )


def test_render_log_and_pid_override_wins_over_the_family_table():
    """``None`` takes ``vars/<OS>.yml``; an explicit key beats it (D4)."""
    assert f"log_file {LOG_BY_FAMILY['Ubuntu']}\n" in UBUNTU_DEFAULT_CONF
    assert f"log_file {LOG_BY_FAMILY['RedHat']}\n" in REDHAT_DEFAULT_CONF
    assert f"pid_file {PID_BY_FAMILY['Ubuntu']}\n" in UBUNTU_DEFAULT_CONF

    over = render_munin_node_conf(
        MuninNodeVars(log="/var/log/custom-munin.log", pid="/run/custom.pid"),
        "Ubuntu",
    )
    assert "log_file /var/log/custom-munin.log\n" in over
    assert "pid_file /run/custom.pid\n" in over
    assert LOG_BY_FAMILY["Ubuntu"] not in over


def test_render_plugin_conf_shapes():
    """Empty renders to nothing (D11); sections keep the mapping's insertion order."""
    assert render_plugin_conf(MuninNodeVars()) == ""
    rich_sections = render_plugin_conf(MuninNodeVars(config=RICH["config"]))
    assert rich_sections == PLUGIN_CONF_SECTION

    two = render_plugin_conf(
        MuninNodeVars(config={"a": {"user": "root"}, "b": {"env.X": "1"}})
    )
    assert two == "[a]\nuser root\n\n[b]\nenv.X 1\n\n"

    # Jinja's stringification of a bool and an int, exactly as Ansible rendered
    # them (the byte-parity probe's context C).
    typed = render_plugin_conf(
        MuninNodeVars(
            config={
                "postgres_": {
                    "user": "postgres",
                    "env.DB_PORT": 5432,
                    "env.VERBOSE": True,
                    "env.EMPTY": "",
                }
            }
        )
    )
    assert typed == (
        "[postgres_]\nuser postgres\nenv.DB_PORT 5432\nenv.VERBOSE True\nenv.EMPTY \n\n"
    )


# --- the plan and the pure helpers ---------------------------------------------


def test_plan_freezes_renders_paths_and_links():
    """The plan is one host's whole pure half: texts, destinations, links."""
    plan = munin_node_plan(MuninNodeVars(**RICH), "Ubuntu")
    assert isinstance(plan, MuninNodePlan)
    assert plan.family == "Ubuntu"
    assert plan.conf_content == render_munin_node_conf(MuninNodeVars(**RICH), "Ubuntu")
    assert plan.plugin_conf_content == PLUGIN_CONF_SECTION
    assert plan.extra_local == ()
    assert plan.extra_remote == (
        _RemotePlugin(
            basename=REMOTE_BASENAME,
            dest=REMOTE_PLUGIN_PATH,
            url=REMOTE_URL,
        ),
    )
    assert plan.links == (
        _PluginLink(
            name="uptime",
            path="/etc/munin/plugins/uptime",
            target="/usr/share/munin/plugins/uptime",
        ),
        _PluginLink(
            name="if_eth0",
            path="/etc/munin/plugins/if_eth0",
            target="/usr/share/munin/plugins/if_",
        ),
    )
    # Hashable, so the request sequence stays deterministic across waves.
    assert hash(plan) == hash(munin_node_plan(MuninNodeVars(**RICH), "Ubuntu"))
    assert hash(plan) != hash(munin_node_plan(MuninNodeVars(**RICH), "RedHat"))


def test_plan_splits_the_two_install_loops(tmp_path):
    """A mixed list becomes two ordered groups, local first (D7)."""
    text = tmp_path / "text_plugin"
    text.write_text("#!/bin/sh\necho yes\n")
    binary = tmp_path / "binary_plugin"
    binary.write_bytes(b"\x7fELF\x00\xff\xfe")

    assert read_plugin_source(str(text)) == "#!/bin/sh\necho yes\n"
    assert read_plugin_source(str(binary)) == b"\x7fELF\x00\xff\xfe"

    plan = munin_node_plan(
        MuninNodeVars(
            install_plugins=[
                {"remote_src": REMOTE_URL},
                {"src": str(text)},
                {"src": str(binary)},
            ]
        ),
        "Ubuntu",
    )
    assert [plugin.basename for plugin in plan.extra_local] == [
        "text_plugin",
        "binary_plugin",
    ]
    assert [plugin.basename for plugin in plan.extra_remote] == [REMOTE_BASENAME]
    assert isinstance(plan.extra_local[0].content, str)
    assert isinstance(plan.extra_local[1].content, bytes)


def test_notifying_names_enumerates_every_loop_item():
    """The channel is derived from the plan, so per-item names are included (D3).

    The role put ``notify`` on the two template tasks and on all three plugin
    loops; the package task and the final service task carry none, so their names
    are absent even though they ride the same wave.
    """
    rich = notifying_names(munin_node_plan(MuninNodeVars(**RICH), "Ubuntu"))
    assert set(rich) == {
        CONF_INSTALL,
        CONF_ATTRIBUTES,
        PLUGIN_CONF_INSTALL,
        PLUGIN_CONF_ATTRIBUTES,
        *remote_plugin_names(REMOTE_BASENAME),
        plugin_link_name("uptime"),
        plugin_link_name("if_eth0"),
    }
    # A tuple, not a set: the order is the request order, and no name repeats.
    assert len(rich) == len(set(rich))
    assert SERVICE_NAME not in rich
    assert "Ensure munin-node is installed (Debian)" not in rich

    # A static plan notifies on the four config names only.
    static = notifying_names(munin_node_plan(MuninNodeVars(), "Ubuntu"))
    assert set(static) == {
        CONF_INSTALL,
        CONF_ATTRIBUTES,
        PLUGIN_CONF_INSTALL,
        PLUGIN_CONF_ATTRIBUTES,
    }


def test_request_name_helpers_are_stable():
    """The names are the notification channel, so their spelling is pinned."""
    assert local_plugin_names("redis_") == (
        "Install extra plugin redis_",
        "Set extra plugin redis_ attributes",
    )
    assert remote_plugin_names("phpfpm-multi") == (
        "Install extra remote plugin phpfpm-multi",
        "Set extra remote plugin phpfpm-multi attributes",
    )
    assert plugin_link_name("if_eth0") == "Enable additional plugin if_eth0"
    assert CONF_MODE == "0644"
    assert PLUGIN_MODE == "0755"


def test_frozen_constants_are_the_upstream_values():
    """``defaults/main.yml``, ``vars/<OS>.yml`` and the task literals."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert SERVICE == "munin-node"
    assert EPEL_REPO == "epel"
    assert LOG_BY_FAMILY == {
        "Ubuntu": "/var/log/munin/munin-node.log",
        "RedHat": "/var/log/munin-node/munin-node.log",
    }
    assert PID_BY_FAMILY == {
        "Ubuntu": "/var/run/munin/munin-node.pid",
        "RedHat": "/var/run/munin/munin-node.pid",
    }
    assert CONF_PATH == "/etc/munin/munin-node.conf"
    # The README says ``ansible.conf``; the task says ``zzz-ansible.conf`` (D2).
    assert PLUGIN_CONF_PATH == "/etc/munin/plugin-conf.d/zzz-ansible.conf"


# --- the variables -------------------------------------------------------------


def test_model_is_frozen():
    """Assignment after construction is a validation error, on every field."""
    v = MuninNodeVars()
    assert v.host_name == ""
    assert v.plugins == ()
    assert v.install_plugins == ()
    assert v.log is None
    assert v.pid is None
    with pytest.raises(ValidationError):
        v.bind_port = "1234"


def test_nested_plugin_models():
    """The two list-item models state upstream's implicit contracts (D6)."""
    assert MuninPlugin(name="uptime").plugin is None
    assert MuninPlugin(name="if_eth0", plugin="if_").plugin == "if_"
    with pytest.raises(ValidationError, match="plugin"):
        MuninPlugin(name="if_eth0", plugin="")
    with pytest.raises(ValidationError, match="name"):
        MuninPlugin(name="")
    with pytest.raises(ValidationError, match="src"):
        MuninInstallPlugin()
    with pytest.raises(ValidationError, match="remote_src"):
        MuninInstallPlugin(remote_src="")
    # Both keys are legal, and then both loops run for that one item (D7).
    both = MuninInstallPlugin(src="/x/y", remote_src="https://h/z")
    assert (both.src, both.remote_src) == ("/x/y", "https://h/z")


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"bind_host": ""}, "bind_host"),
        ({"bind_port": ""}, "bind_port"),
        ({"plugin_src_path": ""}, "plugin_src_path"),
        ({"plugin_dest_path": ""}, "plugin_dest_path"),
        ({"log": ""}, "log"),
        ({"pid": ""}, "pid"),
        ({"plugins": [{"name": ""}]}, "name"),
        ({"plugins": [{"plugin": "if_"}]}, "plugins"),
        ({"install_plugins": [{}]}, "install_plugins"),
        ({"install_plugins": [{"src": 42}]}, "src"),
        ({"host_name": 42}, "host_name"),
        ({"allowed_ips": [42]}, "allowed_ips"),
    ],
)
def test_invalid_role_values_fail_fast(overrides, match):
    """A malformed variable is a pydantic rejection, not a broken config file."""
    inventory = make_inventory(**overrides)
    with pytest.raises(ValidationError, match=match):
        resolve_vars(MuninNodeVars, "munin_node", inventory)


def test_numeric_bind_port_is_coerced():
    """``4949`` and ``"4949"`` render the same ``port`` line; keep one spelling."""
    v = resolve_vars(MuninNodeVars, "munin_node", make_inventory(bind_port=1234))
    assert v["ubuntu"].bind_port == "1234"
    assert "port 1234\n" in render_munin_node_conf(v["ubuntu"], "Ubuntu")


def test_inventory_role_variables_bind_and_typos_raise():
    """The nested mapping binds bare names on every target host; a typo raises.

    Both targets share one mapping dict, so the same override binds on the Ubuntu
    and the RedHat entry alike (the family-parity harness rule). Upstream's two
    unprefixed path variables keep their bare names here (D8).
    """
    inventory = make_inventory(
        plugin_src_path="/opt/src/",
        plugins=[{"name": "uptime"}, {"name": "if_eth0", "plugin": "if_"}],
    )
    v = resolve_vars(MuninNodeVars, "munin_node", inventory)
    assert v["ubuntu"].plugin_src_path == v["web1"].plugin_src_path == "/opt/src/"
    # A JSON list arrives normalized to a hashable tuple (§8.1).
    assert v["ubuntu"].plugins == (
        MuninPlugin(name="uptime"),
        MuninPlugin(name="if_eth0", plugin="if_"),
    )
    assert v["web1"].plugins == v["ubuntu"].plugins

    with pytest.raises(RoleVarsError, match="plugns"):
        resolve_vars(MuninNodeVars, "munin_node", make_inventory(plugns=[]))


# --- the wave tree (§7.2) -------------------------------------------------------

# Pinned from a real simulated run over the default path (two target hosts, the
# Alpine witness appearing nowhere). The two ``scp`` spool directories are
# destination-addressed, so they are identical across the hosts and stable across
# processes. ``configure done`` reports the wave's changed-host count -- the raw
# checkpoint outcome; the notifying-name filter is the body's own
# ``changed_hosts`` read, visible here only through the handler's presence.
FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install munin-node
    web1: Ensure munin-node is installed (RedHat) [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel munin-node
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    web1: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    web1: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    web1: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 1
    ubuntu: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service
    web1: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service"""

CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [no change: all packages present]
    web1: Ensure munin-node is installed (RedHat) [no change: all packages present]
    ubuntu: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    web1: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    web1: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    web1: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
    web1: Ensure munin-node is installed (RedHat) [changed: 1 package(s) to install]
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
    web1: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
    ubuntu: Set munin-node configuration attributes [changed: /etc/munin/munin-node.conf missing, will create; parent /etc/munin missing, will create]
    web1: Set munin-node configuration attributes [changed: /etc/munin/munin-node.conf missing, will create; parent /etc/munin missing, will create]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
    web1: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
    ubuntu: Set plugin configuration attributes [changed: /etc/munin/plugin-conf.d/zzz-ansible.conf missing, will create; parent /etc/munin/plugin-conf.d missing, will create]
    web1: Set plugin configuration attributes [changed: /etc/munin/plugin-conf.d/zzz-ansible.conf missing, will create; parent /etc/munin/plugin-conf.d missing, will create]
    ubuntu: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
    web1: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
    barrier: configure done → unknown until run
    barrier: configure done → unknown until run"""

# The same two waves with every stage of the role live: the download and the two
# symlinks join wave 0, the handler tail is unchanged, and the Alpine host is
# still nowhere in the tree.
RICH_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install munin-node
    web1: Ensure munin-node is installed (RedHat) [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel munin-node
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    web1: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    web1: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Install extra remote plugin phpfpm-multi [changed: content /usr/share/munin/plugins/phpfpm-multi is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bacbe4706dbba46d/content
        $ sudo sh -c 'mkdir -p /usr/share/munin/plugins && cp /tmp/reemote-install-bacbe4706dbba46d/content /usr/share/munin/plugins/phpfpm-multi && chmod 755 /usr/share/munin/plugins/phpfpm-multi && rm -rf /tmp/reemote-install-bacbe4706dbba46d'
    web1: Install extra remote plugin phpfpm-multi [changed: content /usr/share/munin/plugins/phpfpm-multi is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bacbe4706dbba46d/content
        $ sudo sh -c 'mkdir -p /usr/share/munin/plugins && cp /tmp/reemote-install-bacbe4706dbba46d/content /usr/share/munin/plugins/phpfpm-multi && chmod 755 /usr/share/munin/plugins/phpfpm-multi && rm -rf /tmp/reemote-install-bacbe4706dbba46d'
    ubuntu: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    web1: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    ubuntu: Enable additional plugin uptime [changed: /etc/munin/plugins/uptime missing, will create; parent /etc/munin/plugins missing, will create]
        $ sudo mkdir -p /etc/munin/plugins
        $ sudo ln -s /usr/share/munin/plugins/uptime /etc/munin/plugins/uptime
    web1: Enable additional plugin uptime [changed: /etc/munin/plugins/uptime missing, will create; parent /etc/munin/plugins missing, will create]
        $ sudo mkdir -p /etc/munin/plugins
        $ sudo ln -s /usr/share/munin/plugins/uptime /etc/munin/plugins/uptime
    ubuntu: Enable additional plugin if_eth0 [changed: /etc/munin/plugins/if_eth0 missing, will create]
        $ sudo ln -s /usr/share/munin/plugins/if_ /etc/munin/plugins/if_eth0
    web1: Enable additional plugin if_eth0 [changed: /etc/munin/plugins/if_eth0 missing, will create]
        $ sudo ln -s /usr/share/munin/plugins/if_ /etc/munin/plugins/if_eth0
    ubuntu: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    web1: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 1
    ubuntu: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service
    web1: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service"""

RICH_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [no change: all packages present]
    web1: Ensure munin-node is installed (RedHat) [no change: all packages present]
    ubuntu: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    web1: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    web1: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Install extra remote plugin phpfpm-multi [no change: content already up to date (/usr/share/munin/plugins/phpfpm-multi)]
    web1: Install extra remote plugin phpfpm-multi [no change: content already up to date (/usr/share/munin/plugins/phpfpm-multi)]
    ubuntu: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    web1: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    ubuntu: Enable additional plugin uptime [no change: link /etc/munin/plugins/uptime already exists]
    web1: Enable additional plugin uptime [no change: link /etc/munin/plugins/uptime already exists]
    ubuntu: Enable additional plugin if_eth0 [no change: link /etc/munin/plugins/if_eth0 already exists]
    web1: Enable additional plugin if_eth0 [no change: link /etc/munin/plugins/if_eth0 already exists]
    ubuntu: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    web1: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified"""


async def test_tree_snapshot():
    """The default path as one tree: two waves fresh, one converged, no handler."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == CONVERGED_TREE


async def test_dry_preview_tree():
    """The preview plans the whole wave and prints no apply log for the barrier."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)
    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE


async def test_rich_tree_snapshot(canned_fetch):
    """Every stage of the role in one wave, then the same shape converged.

    The download and the symlinks are request lines like any other -- the loops
    add no barrier -- and the converged rerun reports the link store as already
    correct, which is what retires the handler wave.
    """
    inventory = make_inventory(**RICH)
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == RICH_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == RICH_CONVERGED_TREE
