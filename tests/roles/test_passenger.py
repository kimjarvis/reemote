# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``passenger`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
PassengerVars, passenger``) and replayed against ``SimulatedHost`` through the
real wave driver: ``run_waves(inventory, passenger(v), host_factory=...)``. The
factory is plain (non-``async``) and the host objects persist across passes
through the factory closure, which is what lets the second pass prove
convergence.

The load-bearing assertion is the migration's shape claim: **two** remote reads
and **one** control read around one notification checkpoint --
``fact(LinuxDistribution)``, ``control(files.fetch_url)``, then the repository +
package wave closed by ``fact(hardware.Cpus)``, then ``configure`` closed by
``checkpoint("configure done")``, then the restart handler. Ansible ran the
handler once, at the end of the play, so one checkpoint is the faithful
notification read, and the shape is read straight out of ``report.records``.

Three simulation needs are worth naming.

* The keyserver lookup is fetched control-side, so the ``canned_fetch`` fixture
  monkeypatches **``files._fetch_url_bytes``** -- the same seam the repo_epel and
  zabbix_agent suites stub -- with a canned armored body, and records the URLs so
  a test can show the fetch happens once per pass and never for a host the family
  guard excluded.
* ``apt.key``'s idempotence gate reads ``AptKeys``, and the simulation derives a
  stub key id from the content hash rather than parsing OpenPGP. ``settle``
  therefore rewrites the installed entry to the vendor's real long id, the way
  the live keyring reports it -- without that bridge the second pass would
  legitimately re-import a key whose id it cannot recognise (the zabbix_agent
  precedent).
* The role's package payload does not exist in the simulation (it installs
  names), so ``seed`` plants the files ``nginx`` and
  ``libnginx-mod-http-passenger`` ship: the packaged ``nginx.conf``, the default
  vhost *as a symlink*, and the module load file the symlink targets. The default
  vhost needs the symlink shape -- ``file_stats[path] = False`` plus a ``links``
  row -- because that is what makes ``force=True`` the load-bearing argument (D5).

The rendered files are pinned byte-for-byte from the ansible-core 2.17.14
parity probe (both ``ansible_facts.distribution`` arms), and the pin is
self-checking: a test asserts each constant's ``sha256`` prefix and length
against the numbers the probe printed, so a transcription slip fails loudly
instead of quietly comparing two equal mistakes. The tree snapshots are pinned
from a real simulated run.
"""

import hashlib
from typing import Any

import pytest

import reemote.modules.files.files as files_module
from reemote import run_waves
from reemote.core import Privilege
from reemote.modules import hardware
from reemote.modules.server import LinuxDistribution
from reemote.roles import PassengerVars, passenger
from reemote.roles.passenger import (
    APT_FILENAME,
    APT_KEY_ID,
    CONF_PATH,
    DEFAULT_VHOST,
    KEYRING_PATH,
    KEYSERVER_URL,
    MODULE_LOAD_DEST,
    MODULE_LOAD_SRC,
    NOTIFY_CONF,
    NOTIFY_DEFAULT_REMOVAL,
    NOTIFY_VHOST,
    PACKAGES,
    REPO_URL,
    TRANSPORT_PACKAGE,
    VHOST_AVAILABLE,
    VHOST_ENABLED,
    configure_plan,
    distribution_codename,
    notifying_names,
    render_nginx_conf,
    render_passenger_vhost,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, ControlRequest, FactRequest
from tests.simulated_host import SimulatedHost

SOURCES_DIR = "/etc/apt/sources.list.d"
SOURCES_PATH = f"{SOURCES_DIR}/{APT_FILENAME}.list"
DEFAULT_VHOST_TARGET = "/etc/nginx/sites-available/default"
MODULES_DIR = "/etc/nginx/modules-enabled"
SITES_AVAILABLE = "/etc/nginx/sites-available"
SITES_ENABLED = "/etc/nginx/sites-enabled"
DEB_LINE = f"deb {REPO_URL} noble main"

KEY_NAME = "Add Passenger apt key"
TRANSPORT_NAME = "Add apt HTTPS capabilities"
REPO_NAME = "Add Phusion apt repo"
INSTALL_NAME = "Install Nginx and Passenger"
MODULE_NAME = "Ensure passenger module is enabled"
LINK_NAME = "Ensure passenger virtual host is enabled"
HANDLER_NAME = "Restart nginx (handler)"

#: The armored body the ``control(files.fetch_url)`` barrier receives (text --
#: ``files.fetch_url`` UTF-8-decodes it). Opaque to the simulation.
FAKE_KEY = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
    "mQINBFAKEpassenger9keymaterialnotreal0123456789\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)

#: The packaged stock ``nginx.conf`` the role overwrites -- present so the
#: ``files.install`` is a genuine content change, not a creation.
STOCK_CONF = b"user www-data;\nworker_processes auto;\n"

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

#: A Debian host, which reemote's three-label inventory declares ``Ubuntu``
#: (D1). Only the gathered ``name`` differs, and that is what flips both
#: templates' gates.
DEBIAN_12 = {
    "name": "Debian",
    "family": "Debian",
    "major": "12",
    "minor": None,
    "release_meta": {
        "ID": "debian",
        "VERSION_ID": "12",
        "VERSION_CODENAME": "bookworm",
    },
}

# --- the pinned renders -------------------------------------------------------


def _text(lines: list[str]) -> str:
    """Join rendered lines the way Jinja's ``keep_trailing_newline`` leaves them."""
    return "\n".join(lines) + "\n"


#: ``templates/nginx.conf.j2`` with the role's defaults on an **Ubuntu** host
#: (four CPUs from the ``Cpus`` barrier). The ``  `` line is the two-space
#: artifact the ``{% endif %}`` leaves on the Ubuntu arm; the ``modules-enabled``
#: include is present and no ``passenger_root``/``passenger_ruby`` pair is.
#: Probe: ``sha256`` prefix ``7a78a27a5aa3``, 1152 bytes.
UBUNTU_CONF_LINES = [
    "env PATH;",
    "user www-data;",
    "worker_processes 4;",
    "pid /run/nginx.pid;",
    "",
    "include /etc/nginx/modules-enabled/*.conf;",
    "",
    "events {",
    "  worker_connections 768;",
    "  # multi_accept on;",
    "}",
    "",
    "http {",
    "",
    "  ##",
    "  # Basic Settings",
    "  ##",
    "",
    "  sendfile on;",
    "  tcp_nopush on;",
    "  tcp_nodelay on;",
    "  keepalive_timeout 65;",
    "  types_hash_max_size 2048;",
    "  # server_tokens off;",
    "",
    "  # server_names_hash_bucket_size 64;",
    "  # server_name_in_redirect off;",
    "",
    "  include /etc/nginx/mime.types;",
    "  default_type application/octet-stream;",
    "",
    "  ##",
    "  # Logging Settings",
    "  ##",
    "",
    "  access_log /var/log/nginx/access.log;",
    "  error_log /var/log/nginx/error.log;",
    "",
    "  ##",
    "  # Gzip Settings",
    "  ##",
    "",
    "  gzip on;",
    '  gzip_disable "msie6";',
    "",
    "  # gzip_vary on;",
    "  # gzip_proxied any;",
    "  # gzip_comp_level 6;",
    "  # gzip_buffers 16 8k;",
    "  # gzip_http_version 1.1;",
    (
        "  # gzip_types text/plain text/css application/json"
        " application/x-javascript text/xml application/xml"
        " application/xml+rss text/javascript;"
    ),
    "",
    "  ##",
    "  # nginx-naxsi config",
    "  ##",
    "  # Uncomment it if you installed nginx-naxsi",
    "  ##",
    "",
    "  # include /etc/nginx/naxsi_core.rules;",
    "",
    "  ",
    "  ##",
    "  # Virtual Host Configs",
    "  ##",
    "",
    "  include /etc/nginx/conf.d/*.conf;",
    "  include /etc/nginx/sites-enabled/*;",
    "}",
]
UBUNTU_CONF = _text(UBUNTU_CONF_LINES)

#: The same template on a **Debian** host: no ``modules-enabled`` include (the
#: first gate renders nothing, which is why two blank lines follow the ``pid``
#: line), and the inline ``passenger_root``/``passenger_ruby`` pair, whose
#: ``##`` header keeps the four-space indent the ``{% if %}`` line carried.
#: Probe: ``sha256`` prefix ``63887d88a392``, 1332 bytes.
DEBIAN_CONF_LINES = [
    "env PATH;",
    "user www-data;",
    "worker_processes 4;",
    "pid /run/nginx.pid;",
    "",
    "",
    "events {",
    "  worker_connections 768;",
    "  # multi_accept on;",
    "}",
    "",
    "http {",
    "",
    "  ##",
    "  # Basic Settings",
    "  ##",
    "",
    "  sendfile on;",
    "  tcp_nopush on;",
    "  tcp_nodelay on;",
    "  keepalive_timeout 65;",
    "  types_hash_max_size 2048;",
    "  # server_tokens off;",
    "",
    "  # server_names_hash_bucket_size 64;",
    "  # server_name_in_redirect off;",
    "",
    "  include /etc/nginx/mime.types;",
    "  default_type application/octet-stream;",
    "",
    "  ##",
    "  # Logging Settings",
    "  ##",
    "",
    "  access_log /var/log/nginx/access.log;",
    "  error_log /var/log/nginx/error.log;",
    "",
    "  ##",
    "  # Gzip Settings",
    "  ##",
    "",
    "  gzip on;",
    '  gzip_disable "msie6";',
    "",
    "  # gzip_vary on;",
    "  # gzip_proxied any;",
    "  # gzip_comp_level 6;",
    "  # gzip_buffers 16 8k;",
    "  # gzip_http_version 1.1;",
    (
        "  # gzip_types text/plain text/css application/json"
        " application/x-javascript text/xml application/xml"
        " application/xml+rss text/javascript;"
    ),
    "",
    "  ##",
    "  # nginx-naxsi config",
    "  ##",
    "  # Uncomment it if you installed nginx-naxsi",
    "  ##",
    "",
    "  # include /etc/nginx/naxsi_core.rules;",
    "",
    "    ##",
    "  # Phusion Passenger config",
    "  ##",
    "  # Uncomment it if you installed passenger or passenger-enterprise",
    "  ##",
    "",
    "  passenger_root /usr/lib/ruby/vendor_ruby/phusion_passenger/locations.ini;",
    "  passenger_ruby /usr/bin/ruby;",
    "  ",
    "  ##",
    "  # Virtual Host Configs",
    "  ##",
    "",
    "  include /etc/nginx/conf.d/*.conf;",
    "  include /etc/nginx/sites-enabled/*;",
    "}",
]
DEBIAN_CONF = _text(DEBIAN_CONF_LINES)

#: ``templates/passenger.j2`` with the role's defaults, identical on both arms.
#: Probe: ``sha256`` prefix ``21b917718c01``, 154 bytes.
VHOST_LINES = [
    "server {",
    "  listen 80 default_server;",
    "  server_name www.example.com;",
    "  passenger_enabled on;",
    "  passenger_app_env production;",
    "  root /opt/example/public;",
    "}",
]
VHOST_TEXT = _text(VHOST_LINES)


# --- the rig ------------------------------------------------------------------


@pytest.fixture
def canned_fetch(monkeypatch):
    """Stub the control-side key fetch and record every URL asked for.

    ``files.fetch_url`` looks ``_fetch_url_bytes`` up as a module global at call
    time, so patching it keeps the suite offline. The list lets a test assert the
    key was fetched once per pass -- and never at all for a host the family guard
    excluded, which is the guard's "no work at all" claim.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        if url == KEYSERVER_URL:
            return FAKE_KEY.encode("utf-8")
        raise AssertionError(f"unexpected fetch URL: {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def make_inventory(distro: dict[str, Any] | None = None, **overrides: Any) -> list[dict]:
    """A two-host inventory: one Ubuntu target, one CentOS host to be skipped.

    The role variables ride the entry's ``roles`` mapping under
    ``"passenger"``, written with the model's bare field names, so a test changes
    a variable exactly the way an operator does. With no overrides the role's own
    defaults apply -- which is what the pinned renders above assume. ``distro``
    swaps the gathered distribution read, the only way to reach the Debian arm of
    both templates (D1).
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
        "roles": {"passenger": {}},
    }
    entry["roles"]["passenger"].update(overrides)
    if distro is not None:
        entry["simulated_distribution"] = distro
    return [
        entry,
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "group": "centos",
        },
    ]


def seed(host: SimulatedHost, distro: dict[str, Any]) -> None:
    """Pre-state: a stock Ubuntu machine with nginx installed but no Passenger.

    The payload the packages ship is seeded by hand -- the simulation installs
    names, not files -- so the module load file exists, the packaged
    ``nginx.conf`` and the default-vhost symlink are there to be changed, and the
    directories the links land in are present. The apt store starts empty so the
    key, the sources file and both packages are observable installs, and the CPU
    count rides the first-class ``cpus`` seam (four, so ``worker_processes 4;``).
    """
    host.linux_distribution = dict(distro)
    host.cpus = 4
    host.apt_packages = {"nginx": ["1.24.0-1ubuntu1"]}
    host.apt_keys = []
    host.apt_sources = []
    host.apt_update_stamp = None
    host.remote_files = {
        CONF_PATH: STOCK_CONF,
        DEFAULT_VHOST_TARGET: b"server {\n    listen 80 default_server;\n}\n",
        MODULE_LOAD_SRC: b"load_module modules/ngx_http_passenger_module.so;\n",
    }
    host.existing_files = set(host.remote_files) | {"/tmp"}
    host.file_stats = {
        path: {"user": "root", "group": "root", "mode": 644, "size": len(data)}
        for path, data in host.remote_files.items()
    }
    # The default vhost is a symlink: the ``File`` fact reads ``False`` for it,
    # which is the shape that makes ``force=True`` necessary (D5).
    host.file_stats[DEFAULT_VHOST] = False
    host.links = {DEFAULT_VHOST: DEFAULT_VHOST_TARGET}
    host.link_stats = {
        DEFAULT_VHOST: {
            "mode": 777,
            "user": "root",
            "group": "root",
            "link_target": DEFAULT_VHOST_TARGET,
        }
    }
    host.directory_stats = {
        path: {"mode": 755, "user": "root", "group": "root"}
        for path in ("/etc/nginx", SITES_AVAILABLE, SITES_ENABLED, MODULES_DIR)
    }
    host.directory_stats["/tmp"] = {"mode": 1777, "user": "root", "group": "root"}
    # ``nginx`` is running: the packaged postinst started it (D10 adds no task
    # that would have started it, so the handler's restart is the only verb).
    host.services = {"nginx.service": "active"}
    host.enabled_services = {"nginx.service"}
    host.systemd_reload_pending = set()


def settle(host: SimulatedHost) -> None:
    """Bridge the one subsystem the simulation cannot model, between passes.

    ``apt.key`` stored a content-hash stub fingerprint; a real keyring holds the
    vendor key whose long id is :data:`APT_KEY_ID`, and that id is what the
    operation's ``keyid`` gate compares against. Rewriting the entry is the only
    honest way to ask "would a converged host re-import this key?".
    """
    for entry in host.apt_keys:
        entry["fingerprint"] = f"1A2B3C4D5E6F708192A3B4C5D6E7F809{APT_KEY_ID}"
        entry["id"] = APT_KEY_ID


def make_hosts(inventory: list[dict]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Only the declared-Ubuntu host is seeded, so the RedHat entry keeps its stock
    empty stores and an accidental request on it is caught by the untouched-store
    assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host, entry.get("simulated_distribution") or UBUNTU_2404)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(PassengerVars, "passenger", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, passenger(v), host_factory=factory, dry=dry
    )
    return report


@pytest.fixture
def rig() -> tuple[list[dict], dict[str, SimulatedHost]]:
    """An inventory plus the persistent simulated hosts it materializes into."""
    inventory = make_inventory()
    return inventory, make_hosts(inventory)


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> list[str]:
    """Every log entry name for one host, in order."""
    return [e.name for e in report.merged().log if e.host == host]


def has_entry(report: Any, name: str, host: str = "ubuntu") -> bool:
    """Whether any log entry with *name* exists on *host*."""
    return any(e.name == name and e.host == host for e in report.merged().log)


def request_kwargs(report: Any, name: str) -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    record = next(
        record
        for record in report.records
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def conf_text(host: SimulatedHost) -> str:
    """What the role rendered into ``/etc/nginx/nginx.conf``."""
    return host.remote_files[CONF_PATH].decode("utf-8")


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record for the shape assertion.

    A ``fact`` names the fact class, a ``control`` the function, a
    ``checkpoint`` itself. Anything else falls through to a distinct label, so a
    speculatively-added barrier breaks the shape test rather than hiding.
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, ControlRequest):
        return ("control", getattr(barrier.func, "__name__", "control"))
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def barrier_shape(report: Any, host: str = "ubuntu") -> list[tuple]:
    """The ordered ``(wave, kind)`` barrier list for one host and pass."""
    mine = [r for r in report.records if r.host == host and r.barrier is not None]
    return [(r.wave, _kind(r.barrier)) for r in mine]


def request_waves(report: Any, host: str = "ubuntu") -> set[int]:
    """The set of wave numbers that carried at least one request for *host*."""
    return {r.wave for r in report.records if r.host == host and r.log is not None}


# --- the stream shape ---------------------------------------------------------


async def test_stream_is_two_reads_one_fetch_and_one_checkpoint(rig, canned_fetch):
    """fact -> control -> (repository + install) + Cpus -> configure + checkpoint.

    Exactly one checkpoint: the role has one handler and one flush point, so the
    notification read is one report (D9). A second checkpoint, or a handler wired
    to the whole report, breaks this.
    """
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    assert barrier_shape(report) == [
        (0, ("fact", LinuxDistribution)),
        (1, ("control", "fetch_url")),
        (2, ("fact", hardware.Cpus)),
        (3, ("checkpoint", "configure done")),
    ]
    # Requests land in three waves: repository + install (2), configure (3),
    # the restart handler (4).
    assert request_waves(report) == {2, 3, 4}
    assert canned_fetch == [KEYSERVER_URL]


async def test_converged_rerun_repeats_the_shape_without_the_handler(
    rig, canned_fetch
):
    """Same barriers on the rerun, one request wave fewer, nothing notified."""
    inventory, hosts = rig
    first = await run_role(inventory, hosts)
    settle(hosts["ubuntu"])

    second = await run_role(inventory, hosts)

    assert barrier_shape(second) == barrier_shape(first)
    assert request_waves(second) == {2, 3}
    assert not has_entry(second, HANDLER_NAME)


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_the_repository(rig, canned_fetch):
    inventory, hosts = rig
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The armored key was read on the controller and landed at the explicit
    # keyring path, dearmored-or-not by the operation (D2).
    assert canned_fetch == [KEYSERVER_URL]
    assert host.remote_files[KEYRING_PATH] == FAKE_KEY.encode("utf-8")
    assert host.file_stats[KEYRING_PATH]["mode"] == 644
    assert any(entry["id"] for entry in host.apt_keys)

    # The transport package and the sources file, under the name ansible-core's
    # ``_suggest_filename`` derives for this repo line (D3). The ``AptSources``
    # read splits the line into its parts, so each is asserted on its own.
    assert TRANSPORT_PACKAGE in host.apt_packages
    source = next(s for s in host.apt_sources if s["url"] == REPO_URL)
    assert source["type"] == "deb"
    assert source["distribution"] == "noble"
    assert source["components"] == ["main"]
    assert source["filename"] == SOURCES_PATH
    assert SOURCES_PATH in host.remote_files
    assert host.remote_files[SOURCES_PATH].decode() == f"{DEB_LINE}\n"
    # ``update_cache: true`` refreshed the index exactly once.
    assert host.apt_update_stamp is not None


async def test_first_pass_installs_the_packages_and_links_the_module(rig, canned_fetch):
    inventory, hosts = rig
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    for package in PACKAGES:
        assert package in host.apt_packages
    assert entry_names(report) == [
        KEY_NAME,
        TRANSPORT_NAME,
        REPO_NAME,
        INSTALL_NAME,
        MODULE_NAME,
        NOTIFY_CONF,
        NOTIFY_VHOST,
        LINK_NAME,
        NOTIFY_DEFAULT_REMOVAL,
        HANDLER_NAME,
    ]
    # The module symlink, in the directory the packaged nginx ships (D6).
    assert host.links[MODULE_LOAD_DEST] == MODULE_LOAD_SRC


async def test_first_pass_writes_the_ubuntu_render(rig, canned_fetch):
    """The two files land byte-for-byte as ansible-core rendered them."""
    inventory, hosts = rig
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    conf = conf_text(host)
    assert conf == UBUNTU_CONF
    assert "include /etc/nginx/modules-enabled/*.conf;" in conf
    assert "passenger_root" not in conf
    assert "worker_processes 4;" in conf
    assert host.file_stats[CONF_PATH]["mode"] == 644

    vhost = host.remote_files[VHOST_AVAILABLE].decode()
    assert vhost == VHOST_TEXT
    assert host.file_stats[VHOST_AVAILABLE]["mode"] == 644
    assert host.links[VHOST_ENABLED] == VHOST_AVAILABLE


async def test_first_pass_removes_the_default_vhost(rig, canned_fetch):
    inventory, hosts = rig
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # Only the symlink goes; the packaged file it pointed at survives, so the
    # task is reversible and Ubuntu's default site stops being served.
    assert DEFAULT_VHOST not in host.links
    assert DEFAULT_VHOST_TARGET in host.remote_files


async def test_handler_restarts_nginx_only_when_notified(rig, canned_fetch):
    """Every notifying request changed, so the checkpoint selected the host."""
    inventory, hosts = rig
    first = await run_role(inventory, hosts)

    assert has_entry(first, HANDLER_NAME)
    assert hosts["ubuntu"].services["nginx.service"] == "active"

    # The handler's request is the role's ``state=restarted``, not a start.
    assert "$ sudo systemctl restart nginx.service" in first.tree()


async def test_every_request_runs_elevated(rig, canned_fetch):
    """The play's ``become`` is spelled per-request (D8)."""
    inventory, hosts = rig
    report = await run_role(inventory, hosts)

    records = [
        record
        for record in report.records
        if record.host == "ubuntu" and record.planned is not None
    ]
    assert records
    for record in records:
        # ``op(sudo=True)`` normalizes onto the request as the Privilege enum.
        assert record.planned.request.sudo is Privilege.ON, record.planned.request.name


# --- convergence ---------------------------------------------------------------


async def test_second_pass_changes_nothing(rig, canned_fetch):
    """A converged host reports no change anywhere and notifies nobody."""
    inventory, hosts = rig
    await run_role(inventory, hosts)
    settle(hosts["ubuntu"])
    canned_fetch.clear()

    second = await run_role(inventory, hosts)

    assert changed_entries(second) == []
    # The key is re-fetched (the body reads it before the gate) but not
    # re-installed, and the index is not refreshed again.
    assert canned_fetch == [KEYSERVER_URL]
    assert hosts["ubuntu"].apt_update_stamp is not None
    tree = second.tree()
    assert "already in an apt keyring" in tree
    assert "$ sudo apt-get update" not in tree


async def test_converged_host_keeps_its_files_verbatim(rig, canned_fetch):
    inventory, hosts = rig
    await run_role(inventory, hosts)
    settle(hosts["ubuntu"])
    before = dict(hosts["ubuntu"].remote_files)
    before_links = dict(hosts["ubuntu"].links)

    await run_role(inventory, hosts)

    assert hosts["ubuntu"].remote_files == before
    assert hosts["ubuntu"].links == before_links


# --- the Debian arm of both templates -----------------------------------------


async def test_debian_host_gets_its_own_nginx_conf(canned_fetch):
    """The distribution gate rides the gathered name, not the declared family.

    The inventory still says ``Ubuntu`` -- there is no fourth label -- but the
    read says ``Debian``, and the render is upstream's Debian variant: inline
    ``passenger_root``/``passenger_ruby``, no ``modules-enabled`` include, and a
    repository line naming the Debian codename.
    """
    inventory = make_inventory(distro=DEBIAN_12)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    conf = conf_text(host)
    assert conf == DEBIAN_CONF
    assert "include /etc/nginx/modules-enabled/*.conf;" not in conf
    assert (
        "passenger_root /usr/lib/ruby/vendor_ruby/phusion_passenger/locations.ini;"
        in conf
    )
    assert "  passenger_ruby /usr/bin/ruby;" in conf
    source = next(s for s in host.apt_sources if s["url"] == REPO_URL)
    assert source["distribution"] == "bookworm"


# --- variables and branches ---------------------------------------------------


async def test_worker_processes_override_beats_the_fact(rig, canned_fetch):
    """An explicit value reaches the template verbatim; the fact still read."""
    inventory = make_inventory(worker_processes="2")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert "worker_processes 2;\n" in conf_text(hosts["ubuntu"])


async def test_user_override_replaces_the_fallback(rig, canned_fetch):
    """``user=...`` wins over the ``set_fact`` fallback of ``www-data``."""
    inventory = make_inventory(user="deploy")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert "user deploy;" in conf_text(hosts["ubuntu"])


async def test_nginx_directive_overrides_reach_the_render(rig, canned_fetch):
    inventory = make_inventory(worker_connections=1024, keepalive_timeout="30s")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    conf = conf_text(hosts["ubuntu"])
    # An integer in the inventory renders like the Jinja integer it was.
    assert "  worker_connections 1024;" in conf
    assert "  keepalive_timeout 30s;" in conf


async def test_vhost_variables_reach_the_render(rig, canned_fetch):
    inventory = make_inventory(
        server_name="app.example.org",
        app_root="/srv/app/public",
        app_env="staging",
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    vhost = hosts["ubuntu"].remote_files[VHOST_AVAILABLE].decode()
    assert vhost == _text(
        [
            "server {",
            "  listen 80 default_server;",
            "  server_name app.example.org;",
            "  passenger_enabled on;",
            "  passenger_app_env staging;",
            "  root /srv/app/public;",
            "}",
        ]
    )


async def test_remove_default_vhost_false_skips_the_removal(rig, canned_fetch):
    """The flag-gated task is absent, so the notification set shrinks by one."""
    inventory = make_inventory(remove_default_vhost=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert not has_entry(report, NOTIFY_DEFAULT_REMOVAL)
    assert DEFAULT_VHOST in hosts["ubuntu"].links
    # The restart handler still fired: both templates changed.
    assert has_entry(report, HANDLER_NAME)

    v = resolve_vars(PassengerVars, "passenger", inventory)
    plan = configure_plan(v.for_host(hosts["ubuntu"]), "Ubuntu", "4")
    assert notifying_names(plan) == (NOTIFY_CONF, NOTIFY_VHOST)


# --- family guard --------------------------------------------------------------


@pytest.mark.parametrize("family", ["RedHat", "Alpine"])
async def test_off_target_family_emits_nothing(canned_fetch, family):
    """An unsupported family returns before its first ``yield`` (D1).

    No request, no barrier, no log line -- and no key fetch, which is the point:
    the guard runs before the control-side IO.
    """
    entry = {
        "host": "other",
        "family": family,
        "connection": {"address": "192.0.2.20", "username": "admin"},
        "group": "others",
        "roles": {"passenger": {}},
    }
    inventory = [entry]
    hosts = {"other": SimulatedHost.from_inventory(entry)}

    report = await run_role(inventory, hosts)

    assert [r for r in report.records if r.host == "other"] == []
    assert canned_fetch == []
    assert hosts["other"].remote_files == {}


# --- errors --------------------------------------------------------------------


async def test_missing_codename_raises_before_any_request(canned_fetch):
    """A release file without ``VERSION_CODENAME`` fails instead of a bad source."""
    broken = {
        "name": "Ubuntu",
        "family": "Debian",
        "major": "24",
        "minor": "04",
        "release_meta": {"ID": "ubuntu", "VERSION_ID": "24.04"},
    }
    inventory = make_inventory(distro=broken)
    hosts = make_hosts(inventory)

    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        await run_role(inventory, hosts)

    assert canned_fetch == []
    assert hosts["ubuntu"].remote_files == {
        CONF_PATH: STOCK_CONF,
        DEFAULT_VHOST_TARGET: hosts["ubuntu"].remote_files[DEFAULT_VHOST_TARGET],
        MODULE_LOAD_SRC: hosts["ubuntu"].remote_files[MODULE_LOAD_SRC],
    }


def test_distribution_codename_reads_release_meta():
    assert distribution_codename(UBUNTU_2404, "ubuntu") == "noble"
    assert distribution_codename(DEBIAN_12, "web1") == "bookworm"
    with pytest.raises(ValueError, match="web1"):
        distribution_codename({"release_meta": {}}, "web1")
    with pytest.raises(ValueError, match="web1"):
        distribution_codename({}, "web1")


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"server_name": " "}, "cannot be empty"),
        ({"app_root": ""}, "cannot be empty"),
        ({"app_env": ""}, "cannot be empty"),
        ({"root": ""}, "cannot be empty"),
        ({"ruby": ""}, "cannot be empty"),
        ({"worker_connections": "  "}, "cannot be empty"),
        ({"keepalive_timeout": ""}, "cannot be empty"),
        ({"user": ""}, "omit the key"),
        ({"worker_processes": ""}, "omit the key"),
    ],
)
def test_blank_template_variables_are_rejected(overrides, fragment):
    """Validation happens in ``resolve_vars``, before any host is contacted."""
    inventory = make_inventory(**overrides)
    with pytest.raises(ValueError, match=fragment):
        resolve_vars(PassengerVars, "passenger", inventory)


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(passenger_server_nam="typo.example.com")
    with pytest.raises(RoleVarsError, match="passenger_server_nam"):
        resolve_vars(PassengerVars, "passenger", inventory)


# --- pure helpers --------------------------------------------------------------


def test_pinned_renders_match_the_ansible_probe():
    """The transcription is byte-exact against the ansible-core probe.

    These four numbers are what ``dist/pa_parity7.txt`` recorded for
    ``Templar.template`` under ansible-core 2.17.14 / jinja2 3.1.6; the probe
    found reemote's environment producing the same strings, so a mismatch here
    means this file drifted from the probe, not that the role did.
    """
    expected = {
        "ubuntu": (UBUNTU_CONF, "7a78a27a5aa3", 1152),
        "debian": (DEBIAN_CONF, "63887d88a392", 1332),
        "vhost": (VHOST_TEXT, "21b917718c01", 154),
    }
    for name, (text, sha, length) in expected.items():
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert digest.startswith(sha), name
        assert len(text) == length, name


def test_render_nginx_conf_uses_the_gathered_distribution():
    v = PassengerVars()
    assert render_nginx_conf(v, "Ubuntu", "4") == UBUNTU_CONF
    assert render_nginx_conf(v, "Debian", "4") == DEBIAN_CONF
    # Anything but the literal ``Ubuntu`` takes the second arm, as upstream did.
    assert render_nginx_conf(v, "Raspbian", "4") == DEBIAN_CONF


def test_render_nginx_conf_falls_back_to_the_packaged_user():
    """``user=None`` is the role's ``when: nginx_user is not defined`` path."""
    v = PassengerVars()
    assert "user www-data;" in render_nginx_conf(v, "Ubuntu", "1")
    assert "user nginx;" in render_nginx_conf(PassengerVars(user="nginx"), "Ubuntu", "1")


def test_render_passenger_vhost_substitutes_three_variables():
    v = PassengerVars(server_name="a.test", app_env="development", app_root="/srv/a")
    assert render_passenger_vhost(v) == _text(
        [
            "server {",
            "  listen 80 default_server;",
            "  server_name a.test;",
            "  passenger_enabled on;",
            "  passenger_app_env development;",
            "  root /srv/a;",
            "}",
        ]
    )


def test_configure_plan_freezes_both_renders():
    v = PassengerVars()
    plan = configure_plan(v, "Debian", "8")
    assert plan.conf_content == render_nginx_conf(v, "Debian", "8")
    assert plan.vhost_content == VHOST_TEXT
    assert plan.remove_default_vhost is True


def test_notifying_names_tracks_the_flag():
    v = PassengerVars()
    assert notifying_names(configure_plan(v, "Ubuntu", "4")) == (
        NOTIFY_CONF,
        NOTIFY_VHOST,
        NOTIFY_DEFAULT_REMOVAL,
    )
    plan = configure_plan(v.model_copy(update={"remove_default_vhost": False}), "Ubuntu", "4")
    assert notifying_names(plan) == (NOTIFY_CONF, NOTIFY_VHOST)


def test_repository_artifacts_are_the_ansible_derived_names():
    """The file and keyring names are the ones upstream's modules produced."""
    assert SOURCES_PATH == (
        "/etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list"
    )
    assert KEYRING_PATH == "/etc/apt/trusted.gpg.d/passenger.gpg"
    assert APT_KEY_ID == "D870AB033FB45BD1"
    assert KEYSERVER_URL == (
        "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xD870AB033FB45BD1"
    )


# --- the wave tree (§7.2) -------------------------------------------------------

# Pinned from a real simulated run (``pytest tests/roles/test_passenger.py -k
# tree`` prints the diff against it). The ``fetch_url`` line carries the
# barrier's raw multi-line ``str`` outcome -- a rendering wrinkle of
# ``format_waves``, not of this role (the repo_epel precedent).
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', 'minor': '04', 'release_meta': {'ID': 'ubuntu', 'VERSION_ID': '24.04', 'VERSION_CODENAME': 'noble'}}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----

mQINBFAKEpassenger9keymaterialnotreal0123456789
-----END PGP PUBLIC KEY BLOCK-----

  wave 2
    ubuntu: Add Passenger apt key    [changed: install GPG key from <stream> to /etc/apt/trusted.gpg.d/passenger.gpg]
        $ scp <stream> -> /tmp/reemote-apt-key-9b7337d685745f2c/key.gpg
        $ sudo sh -c 'mkdir -p /etc/apt/trusted.gpg.d && if grep -q '"'"'BEGIN PGP PUBLIC KEY BLOCK'"'"' /tmp/reemote-apt-key-9b7337d685745f2c/key.gpg; then gpg --batch --yes --dearmor -o /etc/apt/trusted.gpg.d/passenger.gpg /tmp/reemote-apt-key-9b7337d685745f2c/key.gpg; else cp /tmp/reemote-apt-key-9b7337d685745f2c/key.gpg /etc/apt/trusted.gpg.d/passenger.gpg; fi && chmod 0644 /etc/apt/trusted.gpg.d/passenger.gpg && rm -rf /tmp/reemote-apt-key-9b7337d685745f2c'
    ubuntu: Add apt HTTPS capabilities [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install apt-transport-https
    ubuntu: Add Phusion apt repo     [changed: apt repo "deb https://oss-binaries.phusionpassenger.com/apt/passenger noble main" missing, will be added to /etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list; apt update]
        $ scp <apt sources> -> /tmp/reemote-apt-repo-dffd80149369de71/repo
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-repo-dffd80149369de71/repo /etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list && chmod 0644 /etc/apt/sources.list.d/oss_binaries_phusionpassenger_com_apt_passenger.list && rm -rf /tmp/reemote-apt-repo-dffd80149369de71'
        $ sudo apt-get update
    ubuntu: Install Nginx and Passenger [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install libnginx-mod-http-passenger
    ubuntu: Ensure passenger module is enabled [changed: /etc/nginx/modules-enabled/50-mod-http-passenger.conf missing, will create]
        $ sudo ln -s /usr/share/nginx/modules-available/mod-http-passenger.load /etc/nginx/modules-enabled/50-mod-http-passenger.conf
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [changed: content /etc/nginx/nginx.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-8df6515b1e83040a/content
        $ sudo sh -c 'mkdir -p /etc/nginx && cp /tmp/reemote-install-8df6515b1e83040a/content /etc/nginx/nginx.conf && chown root:root /etc/nginx/nginx.conf && chmod 644 /etc/nginx/nginx.conf && rm -rf /tmp/reemote-install-8df6515b1e83040a'
    ubuntu: Configure passenger virtual host [changed: content /etc/nginx/sites-available/passenger is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-4c036c18dc2f9db0/content
        $ sudo sh -c 'mkdir -p /etc/nginx/sites-available && cp /tmp/reemote-install-4c036c18dc2f9db0/content /etc/nginx/sites-available/passenger && chown root:root /etc/nginx/sites-available/passenger && chmod 644 /etc/nginx/sites-available/passenger && rm -rf /tmp/reemote-install-4c036c18dc2f9db0'
    ubuntu: Ensure passenger virtual host is enabled [changed: /etc/nginx/sites-enabled/passenger missing, will create]
        $ sudo ln -s /etc/nginx/sites-available/passenger /etc/nginx/sites-enabled/passenger
    ubuntu: Ensure default virtual host is removed [changed: /etc/nginx/sites-enabled/default is not a file, will remove first; file /etc/nginx/sites-enabled/default does not exist]
        $ sudo rm -rf /etc/nginx/sites-enabled/default
    barrier: configure done → 1 host notified
  wave 4
    ubuntu: Restart nginx (handler)  [changed: nginx.service already running; nginx.service will restart]
        $ sudo systemctl restart nginx.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', 'minor': '04', 'release_meta': {'ID': 'ubuntu', 'VERSION_ID': '24.04', 'VERSION_CODENAME': 'noble'}}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----

mQINBFAKEpassenger9keymaterialnotreal0123456789
-----END PGP PUBLIC KEY BLOCK-----

  wave 2
    ubuntu: Add Passenger apt key    [no change: GPG key D870AB033FB45BD1 already in an apt keyring]
    ubuntu: Add apt HTTPS capabilities [no change: all packages present]
    ubuntu: Add Phusion apt repo     [no change: apt repo "deb https://oss-binaries.phusionpassenger.com/apt/passenger noble main" exists]
    ubuntu: Install Nginx and Passenger [no change: all packages present]
    ubuntu: Ensure passenger module is enabled [no change: link /etc/nginx/modules-enabled/50-mod-http-passenger.conf already exists]
    barrier: Cpus → 4
  wave 3
    ubuntu: Copy Nginx configuration into place [no change: content already up to date (/etc/nginx/nginx.conf)]
    ubuntu: Configure passenger virtual host [no change: content already up to date (/etc/nginx/sites-available/passenger)]
    ubuntu: Ensure passenger virtual host is enabled [no change: link /etc/nginx/sites-enabled/passenger already exists]
    ubuntu: Ensure default virtual host is removed [no change: file /etc/nginx/sites-enabled/default does not exist]
    barrier: configure done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → unknown until run"""


async def test_tree_snapshot(rig, canned_fetch):
    """The whole run as one tree: two reads, one fetch, the checkpoint, handler.

    The second tree is what a rerun prints -- one wave fewer, the handler wave
    simply gone -- and it is the preview ``dry`` deliberately refuses to fake
    (§16.6), whose own tree stops at the first barrier.
    """
    inventory, hosts = rig
    first = await run_role(inventory, hosts)
    assert first.tree() == FIRST_PASS_TREE

    settle(hosts["ubuntu"])
    second = await run_role(inventory, hosts)
    assert second.tree() == CONVERGED_TREE


async def test_dry_preview_stops_at_the_first_barrier(rig, canned_fetch):
    """The dry pass plans nothing and mutates nothing; no barrier ever runs."""
    inventory, hosts = rig
    before = dict(hosts["ubuntu"].remote_files)

    report = await run_role(inventory, hosts, dry=True)

    assert report.tree() == DRY_PREVIEW_TREE
    assert canned_fetch == []
    assert hosts["ubuntu"].remote_files == before
