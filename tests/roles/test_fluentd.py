# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``fluentd`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, fluentd(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable or a frozen constant -- so
it is called, not awaited. Two seams feed the key fetches: the Ubuntu
``apt.sources_file(signed_by=<url>)`` runs through the apt namespace's own
``_fetch_url_bytes``, the RedHat ``control(files.fetch_url)`` through the files
namespace's, so the ``fetch`` fixture patches both and records every URL asked
for; nothing touches the network.

The load-bearing assertion is the migration's shape claim per family. On **both**
families the stream is **four waves and one checkpoint**: the family's one read
(the Ubuntu ``fact(LinuxDistribution)`` codename, the RedHat ``control`` key
fetch) closes wave 0, the setup + ``td-agent`` package requests run in wave 1 and
are closed by the ``fact(files.FileExists, fluent-gem)`` binary gate (D13), the
gated config/plugin/service tail runs in wave 2 up to ``checkpoint("configure
done")``, and the ``restart td-agent`` handler is wave 3. Once converged nothing
notifies, so the handler wave never appears (three waves, not four) and the
repository's change-gated refresh leaves its ``apt-get update`` stamp alone. The
D13 barrier is the live-safety claim the SimulatedHost cannot itself prove -- its
apt/dnf mutators record package *names* only, never the shipped ``fluent-gem``
payload -- so the tests bridge it by hand with ``existing_files.add(gem_bin)``,
and one dedicated test withholds the binary to show the tail defers instead of
crashing on the same-wave ``gem list --local``.

The RedHat convergence carries the documented ``rpm --import`` bridge: the stub
records a content-hash keyid no OpenPGP tool would name, so the rerun rewrites the
``rpm_gpg_keys`` entry to the pinned ``TD_KEY_ID`` before the second pass (D4's
simulation limit, not a library gap).

The drift tests exercise the two notification paths on both families: content
drift (the config install rewrites and notifies) and metadata drift (the
``files.file`` companion converges a mode change and notifies, D7); the plugin
task is a real ``gem.packages`` operation, so a pinned plugin records a change and
an ``absent`` entry removes an installed gem -- both under names that carry no
``notify``, so neither restarts the service.
"""

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules.apt import apt as apt_module
from reemote.modules.files import files as files_module
from reemote.modules.server import LinuxDistribution
from reemote.roles import FluentdVars, fluentd
from reemote.roles.fluentd import (
    APT_REPO_NAME,
    CONFIG_MODE,
    CONFIG_PATH,
    DEFAULT_CONF_FILTERS,
    DEFAULT_CONF_MATCHES,
    DEFAULT_CONF_SOURCES,
    DEPENDENCIES,
    GEM_EXECUTABLE_V3,
    GEM_EXECUTABLE_V4,
    KEY_URL,
    NOTIFY_RESTART,
    REPO_URL_BASE,
    TARGET_FAMILIES,
    TD_AGENT_CONF_TEMPLATE,
    TD_KEY_ID,
    YUM_DESCRIPTION,
    YUM_SECTION,
    FluentdPlan,
    Plugin,
    apt_repo_url,
    distribution_parts,
    fluent_gem_executable,
    fluentd_plan,
    plugin_specs,
    render_td_agent_conf,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, ControlRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler keeps ``restart_handler``'s default label, formatted with the
#: service-name variable (``td-agent``), not a name the role chose itself.
HANDLER_NAME = "Restart td-agent (handler)"

#: The default single plugin, and the request name its ``gem.packages`` records.
DEFAULT_PLUGIN = "fluent-plugin-elasticsearch"
PLUGIN_NAME = f"Ensure Fluentd plugin {DEFAULT_PLUGIN} is installed"

#: An armored OpenPGP-shaped body: valid UTF-8, so ``apt.sources_file``'s URL
#: ``signed_by`` takes the armored-key path and the RedHat ``files.fetch_url``
#: decodes to text exactly as the real ``GPG-KEY-td-agent`` does.
FAKE_KEY = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n\n"
    b"mQINfake tdata td-agent key material not real 0123456789\n"
    b"=ABCD\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)

#: The Ubuntu release the ``fact(LinuxDistribution)`` barrier reads -- only the
#: lower-cased ``name`` and ``release_meta.VERSION_CODENAME`` feed the apt URL.
UBUNTU_DIST = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": "24",
    "minor": "04",
    "release_meta": {"ID": "ubuntu", "VERSION_ID": "24.04", "VERSION_CODENAME": "noble"},
}

#: The Ubuntu ``apt.sources_file`` outputs (D3): the repo-named ``.sources``
#: drop-in plus the ``.asc`` keyring it fetched from the URL.
SOURCES_PATH = f"/etc/apt/sources.list.d/{APT_REPO_NAME}.sources"
KEYRING_PATH = f"/etc/apt/keyrings/{APT_REPO_NAME}.asc"

#: The ``td-agent`` version the default vars select, so the apt URL and the
#: ``fluent-gem`` path are computed exactly as the body does them.
DEFAULT_VERSION = 3

#: The constructed deb822 file for the default vars, in the operation's fixed
#: field order (the docker precedent).
def expected_sources() -> str:
    return (
        "Types: deb\n"
        f"URIs: {apt_repo_url(DEFAULT_VERSION, 'ubuntu', 'noble')}\n"
        "Suites: noble\n"
        "Components: contrib\n"
        f"Signed-By: {KEYRING_PATH}\n"
    )


#: ``dnf.repo``'s constructed file (D5): the ``[treasuredata]`` section id is
#: also the filename; the ``$releasever``/``$basearch`` tokens stay verbatim.
REPO_FILE_PATH = f"/etc/yum.repos.d/{YUM_SECTION}.repo"
EXPECTED_REPO_TEXT = (
    f"[{YUM_SECTION}]\n"
    f"name={YUM_DESCRIPTION}\n"
    f"baseurl={REPO_URL_BASE}/{DEFAULT_VERSION}/redhat/$releasever/$basearch\n"
    "enabled=1\n"
    "gpgcheck=1\n"
    f"gpgkey={KEY_URL}\n"
    # skip_if_unavailable so a tree TreasureData does not publish for this
    # $releasever/$basearch cannot fail every later unrelated dnf transaction.
    "skip_if_unavailable=1\n"
)

#: The role's config template rendered with every default, computed through the
#: module's own render (so template/environment drift cannot hide).
def expected_config(**overrides) -> str:
    return render_td_agent_conf(FluentdVars(**overrides))


#: The setup names in yield order, per family (before the D13 barrier).
UBUNTU_SETUP_NAMES = ("Add required dependencies", "Add td-agent repository")
REDHAT_SETUP_NAMES = ("Add td-agent GPG key", "Add td-agent repository")

#: The tail names in yield order (after the barrier, in the checkpoint's wave).
TAIL_NAMES = (
    "Configure Fluentd",
    "Set Fluentd configuration attributes",
    PLUGIN_NAME,
    "Ensure td-agent is started and enabled at boot",
)


@pytest.fixture
def fetch(monkeypatch):
    """Make both control-side key fetches offline and observable.

    The Ubuntu ``apt.sources_file(signed_by=<url>)`` fetches through the apt
    namespace's own ``_fetch_url_bytes``; the RedHat ``control(files.fetch_url)``
    through the files namespace's. One fixture patches both seams, records
    ``(namespace, url)`` pairs, and hands back the same armored body, so the
    total silence of a converged or skipped host is asserted through the list.
    """
    fetched: list[tuple[str, str]] = []

    def fake_apt(url: str) -> bytes:
        fetched.append(("apt", url))
        return FAKE_KEY

    def fake_files(url: str) -> bytes:
        fetched.append(("files", url))
        return FAKE_KEY

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_apt)
    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_files)
    return fetched


def make_inventory(**overrides) -> list[dict]:
    """A two-host inventory: one Ubuntu target, one Alpine host that must be skipped.

    The role variables ride in the entry's ``roles`` mapping under ``"fluentd"``,
    bound by ``resolve_vars``. With no overrides every ``defaults/main.yml``
    value applies, so the render is :func:`expected_config`. The skipped host is
    Alpine -- the one family the role has no ``setup-*.yml`` branch for; the
    RedHat target gets its own inventory (``make_redhat_inventory``) so each
    family's global "nothing changed" assertion stays trivially host-scoped.
    """
    entry = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ubuntu_host", "apt_package_manager"],
        "roles": {"fluentd": {}},
    }
    entry["roles"]["fluentd"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_redhat_inventory(**overrides) -> list[dict]:
    """A one-host inventory: a single declared-RedHat target.

    The ``setup-RedHat.yml`` twin of :func:`make_inventory`: same bare-field role
    mapping, so an override binds exactly the way an operator writes it, and a
    lone target host keeps the RedHat pass assertions host-global.
    """
    entry = {
        "host": "rocky1",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"fluentd": {}},
    }
    entry["roles"]["fluentd"].update(overrides)
    return [entry]


def seed(host: SimulatedHost, *, gem_bin_present: bool = True) -> None:
    """Pre-state: a stock minimal Ubuntu machine with no td-agent installed.

    Nothing fluentd-related exists yet: no packages, no repository, no key, no
    config, no installed gems, and the service is neither running nor enabled.
    The apt update stamp is zeroed so the repository's change-gated refresh is
    visible on the first pass. ``gem_bin_present`` seeds the ``fluent-gem`` the
    D13 barrier reads -- the apt/dnf mutators create no payload files, so a
    provisioning pass bridges it by hand (and the deferral test withholds it).
    """
    host.linux_distribution = dict(UBUNTU_DIST)
    host.apt_packages = {}
    host.apt_sources = []
    host.apt_update_stamp = None
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.services = {}
    host.enabled_services = set()
    host.gem_packages = {}
    host.os_groups = ["root", "sudo"]
    host.os_users = {}
    if gem_bin_present:
        host.existing_files.add(GEM_EXECUTABLE_V3)


def seed_redhat(host: SimulatedHost, *, gem_bin_present: bool = True) -> None:
    """Pre-state: a stock minimal CentOS machine with no td-agent installed.

    The dnf-side counterpart of :func:`seed`: no package in the
    ``DnfPackages``/``rpm_packages`` stores, no imported key in ``rpm_gpg_keys``,
    no ``.repo`` file or ``/etc/td-agent`` content, and the service neither
    running nor enabled.
    """
    host.packages = {}
    host.rpm_packages = {}
    host.rpm_gpg_keys = []
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {"/tmp": {"mode": 1777, "user": "root", "group": "root"}}
    host.existing_files |= set(host.directory_stats)
    host.services = {}
    host.enabled_services = set()
    host.gem_packages = {}
    host.os_groups = ["root", "sudo"]
    host.os_users = {}
    if gem_bin_present:
        host.existing_files.add(GEM_EXECUTABLE_V3)


def make_hosts(inventory: list[dict], *, gem_bin_present: bool = True) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Both target families get their stock-machine seed (with the ``fluent-gem``
    bridge unless a test withholds it); an Alpine entry keeps its untouched
    default state, so a role that reached it would be caught by the never-touched
    assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host, gem_bin_present=gem_bin_present)
        elif entry.get("family") == "RedHat":
            seed_redhat(host, gem_bin_present=gem_bin_present)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(FluentdVars, "fluentd", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    deploy = fluentd(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def host_names(report, host: str) -> list[str]:
    """*host*'s log entry names of one pass, in stream order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def host_log(report, host: str) -> dict[str, object]:
    """*host*'s log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def changed_names(report, host: str) -> list[str]:
    """The changed log entry names of one pass on *host*, in log order."""
    return [entry.name for entry in changed_entries(report) if entry.host == host]


def _kind(barrier) -> tuple:
    """Classify one barrier record for the shape assertion (the kibana harness)."""
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    if isinstance(barrier, ControlRequest):
        return ("control", barrier.func.__name__)
    return ("other", type(barrier).__name__)


def _barrier_shape(report, host: str) -> list:
    """*host*'s ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [(r.wave, _kind(r.barrier)) for r in entries if r.barrier is not None]


def _request_waves(report, host: str) -> set[int]:
    """The set of wave numbers that carried at least one *host* request."""
    return {r.wave for r in report.records if r.host == host and r.log is not None}


# --- the Ubuntu stream shape --------------------------------------------------


async def test_stream_is_two_facts_one_checkpoint_and_three_request_waves(fetch):
    """The D13 role's shape: distro read, setup, gem gate, config wave, handler.

    Exactly the fact/.../checkpoint surface the migration claims on Ubuntu --
    ``fact(LinuxDistribution)`` closing wave 0, the setup + package wave closed by
    ``fact(files.FileExists)``, and the config/plugin/service wave closed by the
    one ``checkpoint``. A speculatively-added barrier or a missing gate breaks it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "ubuntu") == [
        (0, ("fact", LinuxDistribution)),
        (1, ("fact", files_module.FileExists)),
        (2, ("checkpoint", "configure done")),
    ]
    assert _request_waves(report, "ubuntu") == {1, 2, 3}

    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "ubuntu") == _barrier_shape(report, "ubuntu")
    # Converged: no notification, so the handler wave disappears entirely.
    assert _request_waves(second, "ubuntu") == {1, 2}


async def test_request_order_matches_the_role(fetch):
    """``setup-Debian.yml`` before the gate before ``main.yml``'s config tail.

    dependencies, repository, package -- the FileExists barrier -- then config,
    companion, plugin, service, and the checkpoint-selected handler.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_names(report, "ubuntu") == [
        *UBUNTU_SETUP_NAMES,
        "Install td-agent",
        *TAIL_NAMES,
        HANDLER_NAME,
    ]


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_configures_plugin_and_notifies(fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The two dependency packages and the role package.
    assert set(DEPENDENCIES) <= set(host.apt_packages)
    assert "td-agent" in host.apt_packages

    # The URL-signed repository (D3): the deb822 drop-in names the repo, the
    # suite and ``contrib``, and a Signed-By pointing at the fetched keyring,
    # which landed under the repo's own name.
    assert ("apt", KEY_URL) in fetch
    assert host.remote_files[SOURCES_PATH].decode() == expected_sources()
    assert host.remote_files[KEYRING_PATH] == FAKE_KEY
    assert host.file_stats[KEYRING_PATH]["mode"] == 644
    assert host.apt_update_stamp is not None

    # The config: the default render, root:root 0644 (D7).
    assert host.remote_files[CONFIG_PATH] == expected_config().encode()
    assert host.file_stats[CONFIG_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(expected_config().encode()),
    }

    # The plugin installed through td-agent's own fluent-gem, system scope (D9).
    assert DEFAULT_PLUGIN in host.gem_packages["system"]

    # The service is started and enabled (main.yml's service task).
    assert host.services["td-agent.service"] == "active"
    assert "td-agent.service" in host.enabled_services

    # The checkpoint read the config change, so the handler fired on this host.
    log = host_log(report, "ubuntu")
    assert log["Configure Fluentd"].changed
    assert log[PLUGIN_NAME].changed
    assert log[HANDLER_NAME].changed

    # The whole migration is operations: no shell action ever ran.
    assert host.ran_shells == []


async def test_companion_is_quiet_when_install_wrote_the_metadata(fetch):
    """``files.install`` writes content *and* metadata, so the companion no-ops."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_log(report, "ubuntu")["Set Fluentd configuration attributes"].changed is False


async def test_second_pass_is_a_noop_with_no_handler_wave(fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"
    stamp = hosts["ubuntu"].apt_update_stamp

    # The migration's idempotence claim: package present, repository in place (so
    # the gated refresh never re-ran), config byte-identical with the right
    # metadata, plugin installed, service running and enabled -- nobody notified.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER_NAME not in host_names(second, "ubuntu")
    assert hosts["ubuntu"].apt_update_stamp == stamp
    assert hosts["ubuntu"].ran_shells == []


async def test_off_target_alpine_host_is_never_touched(fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    # The family guard returns before the first yield: no wave, no log line, the
    # stores never move, and no key fetched for the off-target host.
    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert not any(r.host == "web1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.gem_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


async def test_missing_fluent_gem_defers_the_config_tail(fetch):
    """D13 offline face: barrier ``no`` -> setup wave only, nothing is dropped.

    With no ``fluent-gem`` bridged in, the same-wave ``gem list --local`` would
    crash a real host; the gate instead ends the run after the package wave. No
    config, no plugin, no service, and no notification. Bridging the binary (what
    the live package install does) lets the next invocation finish the job.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, gem_bin_present=False)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert host_names(report, "ubuntu") == [*UBUNTU_SETUP_NAMES, "Install td-agent"]
    assert CONFIG_PATH not in host.remote_files
    assert host.gem_packages == {}
    assert host.services == {}
    # The gem gate is the last barrier the body reaches; the checkpoint closes an
    # empty following wave and the handler never appears.
    shape = _barrier_shape(report, "ubuntu")
    assert shape[1] == (1, ("fact", files_module.FileExists))
    assert _request_waves(report, "ubuntu") == {1}

    # The next invocation, with the binary present, lays down the whole tail.
    host.existing_files.add(GEM_EXECUTABLE_V3)
    second = await run_role(inventory, hosts)
    assert "Configure Fluentd" in host_names(second, "ubuntu")
    assert host.remote_files[CONFIG_PATH] == expected_config().encode()
    assert DEFAULT_PLUGIN in host.gem_packages["system"]


async def test_dry_preview_parks_at_the_distribution_barrier(fetch):
    """``dry=True`` never runs a barrier, so it stops on the very first item.

    The Ubuntu body opens with ``fact(LinuxDistribution)``, so the dry preview
    plans no request and applies nothing; no key is fetched (that rides the
    post-barrier repository request).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert host.apt_packages == {}
    assert SOURCES_PATH not in host.remote_files
    assert CONFIG_PATH not in host.remote_files
    assert host.services == {}
    assert changed_entries(report) == []
    assert _barrier_shape(report, "ubuntu") == [(0, ("fact", LinuxDistribution))]
    assert _request_waves(report, "ubuntu") == set()
    assert fetch == []


# --- the RedHat branch ----------------------------------------------------------


async def test_redhat_stream_leads_with_control_then_the_gem_gate(fetch):
    """setup-RedHat.yml's shape: key fetch closes wave 0, FileExists wave 1."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "rocky1") == [
        (0, ("control", "fetch_url")),
        (1, ("fact", files_module.FileExists)),
        (2, ("checkpoint", "configure done")),
    ]
    assert _request_waves(report, "rocky1") == {1, 2, 3}
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "rocky1") == _barrier_shape(report, "rocky1")


async def test_redhat_first_pass_imports_key_adds_repo_installs(fetch):
    """The setup tasks end to end: ``dnf.key``, the constructed ``dnf.repo``,
    ``dnf.packages``, then the family-neutral config/plugin/service tail.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    report = await run_role(inventory, hosts)

    assert ("files", KEY_URL) in fetch
    # ``rpm --import`` ran on the fetched bytes, leaving one rpmdb entry (bridged
    # to the pinned id in the rerun test -- D4's simulation limit).
    assert host.imported_keys == {FAKE_KEY}
    assert len(host.rpm_gpg_keys) == 1

    # The constructed repo file (D5): the section-id filename, the template's
    # still-meaningful lines in the operation's fixed order, mode 0644.
    assert host.remote_files[REPO_FILE_PATH] == EXPECTED_REPO_TEXT.encode()
    assert host.file_stats[REPO_FILE_PATH]["mode"] == 644

    # The package landed through dnf, not apt; nothing apt-side moved.
    assert "td-agent" in host.packages
    assert host.apt_packages == {}

    # The shared tail: config, plugin through dnf-installed fluent-gem, service.
    assert host.remote_files[CONFIG_PATH] == expected_config().encode()
    assert DEFAULT_PLUGIN in host.gem_packages["system"]
    assert host.services["td-agent.service"] == "active"

    log = host_log(report, "rocky1")
    assert log["Add td-agent GPG key"].changed
    assert log["Add td-agent repository"].changed
    assert log["Configure Fluentd"].changed
    assert log[HANDLER_NAME].changed
    assert host.ran_shells == []


async def test_redhat_second_pass_is_a_noop(fetch):
    """The RedHat convergence claim, across the one documented simulation bridge.

    Rewrite the ``rpm --import`` stub keyid to the pinned id (what a real rpmdb
    holds) before the rerun: ``dnf.key`` short-circuits through ``RpmGpgKeys``,
    the repo file, package, plugin and service are state-equal, nobody notifies,
    and the handler wave never appears. The control fetch runs every pass -- it
    feeds the import's gate; the converged import writes nothing.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    first = await run_role(inventory, hosts)
    assert changed_names(first, "rocky1")

    for entry in host.rpm_gpg_keys:  # the keyid bridge (D4's simulation limit)
        entry["keyid"] = TD_KEY_ID

    second = await run_role(inventory, hosts)
    assert changed_names(second, "rocky1") == []
    assert HANDLER_NAME not in host_log(second, "rocky1")
    assert host.ran_shells == []


async def test_redhat_repo_drift_readds_without_notifying(fetch):
    """A removed ``.repo`` is rewritten by the next pass -- and no restart."""
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory)
    host = hosts["rocky1"]
    await run_role(inventory, hosts)
    for entry in host.rpm_gpg_keys:
        entry["keyid"] = TD_KEY_ID
    del host.remote_files[REPO_FILE_PATH]
    host.existing_files.discard(REPO_FILE_PATH)
    host.file_stats.pop(REPO_FILE_PATH, None)

    second = await run_role(inventory, hosts)
    log = host_log(second, "rocky1")
    assert log["Add td-agent repository"].changed
    assert host.remote_files[REPO_FILE_PATH] == EXPECTED_REPO_TEXT.encode()
    assert HANDLER_NAME not in log
    assert changed_names(second, "rocky1") == ["Add td-agent repository"]


# --- the plugin surface (D9) ----------------------------------------------------


async def test_versioned_plugin_installs_the_pin(fetch):
    """A ``{name, version}`` plugin becomes a ``<pkg>=<version>`` gem pin."""
    inventory = make_inventory(
        plugins=[{"name": "fluent-plugin-rewrite-tag-filter", "version": "2.4.0"}]
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert (
        "Ensure Fluentd plugin fluent-plugin-rewrite-tag-filter is installed"
        in host_names(report, "ubuntu")
    )
    assert host.gem_packages["system"]["fluent-plugin-rewrite-tag-filter"] == ["2.4.0"]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_absent_plugin_removes_an_installed_gem(fetch):
    """``state: absent`` maps to ``present=False`` on the gem operation."""
    inventory = make_inventory(plugins=[{"name": "fluent-plugin-old", "state": "absent"}])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.gem_packages = {"system": {"fluent-plugin-old": ["1.0.0"]}}

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert "Ensure Fluentd plugin fluent-plugin-old is removed" in log
    assert log["Ensure Fluentd plugin fluent-plugin-old is removed"].changed
    assert "fluent-plugin-old" not in host.gem_packages["system"]


async def test_multiple_plugins_each_get_a_request(fetch):
    """``fluentd_plugins`` is one request per item, in list order (D9)."""
    inventory = make_inventory(plugins=[DEFAULT_PLUGIN, "fluent-plugin-systemd"])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    names = host_names(report, "ubuntu")
    assert "Ensure Fluentd plugin fluent-plugin-elasticsearch is installed" in names
    assert "Ensure Fluentd plugin fluent-plugin-systemd is installed" in names
    assert DEFAULT_PLUGIN in host.gem_packages["system"]
    assert "fluent-plugin-systemd" in host.gem_packages["system"]


# --- the notification paths -----------------------------------------------------


async def test_content_drift_reinstalls_and_notifies(fetch):
    """Stale config: the install rewrites the file and queues the restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.remote_files[CONFIG_PATH] = b"# stale\n"
    host.existing_files.add(CONFIG_PATH)
    host.file_stats[CONFIG_PATH] = {"user": "root", "group": "root", "mode": 644, "size": 9}

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log["Configure Fluentd"].changed
    assert log[HANDLER_NAME].changed
    assert host.remote_files[CONFIG_PATH] == expected_config().encode()

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_metadata_drift_converges_and_notifies(fetch):
    """Right content, wrong mode: the companion converges it and queues the restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.remote_files[CONFIG_PATH] = expected_config().encode()
    host.existing_files.add(CONFIG_PATH)
    host.file_stats[CONFIG_PATH] = {
        "user": "td-agent",
        "group": "td-agent",
        "mode": 600,
        "size": len(expected_config().encode()),
    }

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log["Configure Fluentd"].changed is False
    assert log["Set Fluentd configuration attributes"].changed
    assert log[HANDLER_NAME].changed
    assert host.file_stats[CONFIG_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(expected_config().encode()),
    }


async def test_plugin_change_does_not_restart(fetch):
    """The plugin task carries no ``notify``: a fresh gem installs without a restart."""
    inventory = make_inventory(plugins=[])
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)  # converge with no plugins

    # Now ask for a plugin on the converged host; config is unchanged.
    inventory2 = make_inventory(plugins=[DEFAULT_PLUGIN])
    hosts2 = {"ubuntu": hosts["ubuntu"], "web1": hosts["web1"]}
    report = await run_role(inventory2, hosts2)
    log = host_log(report, "ubuntu")
    assert log[PLUGIN_NAME].changed
    assert log["Configure Fluentd"].changed is False
    assert HANDLER_NAME not in log


async def test_package_absent_removes_the_package(fetch):
    """``package_state: absent`` maps to ``present=False`` on the packages op (D6)."""
    inventory = make_inventory(package_state="absent")
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.apt_packages["td-agent"] = [""]
    report = await run_role(inventory, hosts)

    assert "td-agent" not in host.apt_packages
    assert host_log(report, "ubuntu")["Install td-agent"].changed


# --- the version branch ---------------------------------------------------------


async def test_version_four_switches_gem_path_and_repo(fetch):
    """``fluentd_version: 4`` re-keys the apt URL and the ``fluent-gem`` path (D8)."""
    inventory = make_inventory(version=4)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.existing_files.add(GEM_EXECUTABLE_V4)

    await run_role(inventory, hosts)
    assert host.remote_files[SOURCES_PATH].decode() == (
        "Types: deb\n"
        f"URIs: {apt_repo_url(4, 'ubuntu', 'noble')}\n"
        "Suites: noble\n"
        "Components: contrib\n"
        f"Signed-By: {KEYRING_PATH}\n"
    )
    # The v4 binary is what the barrier probed and the plugin installed through.
    assert DEFAULT_PLUGIN in host.gem_packages["system"]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_custom_conf_renders_into_the_file(fetch):
    """Overriding a ``fluentd_conf_*`` block changes the installed config."""
    inventory = make_inventory(conf_sources="<source>\n  @type foo\n</source>\n")
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)

    written = host.remote_files[CONFIG_PATH].decode()
    assert "  @type foo\n" in written
    assert written == expected_config(conf_sources="<source>\n  @type foo\n</source>\n")

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the notification channel ---------------------------------------------------


def test_only_the_config_requests_notify():
    """The dependency, key, repository, package, plugin and service names are not listeners."""
    assert NOTIFY_RESTART == frozenset(
        {"Configure Fluentd", "Set Fluentd configuration attributes"}
    )
    for name in (
        "Add required dependencies",
        "Add td-agent repository",
        "Install td-agent",
        PLUGIN_NAME,
        "Ensure td-agent is started and enabled at boot",
    ):
        assert name not in NOTIFY_RESTART


def test_frozen_constants_are_the_role_vars_table():
    """``defaults/main.yml`` + both ``setup-*.yml`` files collapsed to constants."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert DEPENDENCIES == ("apt-transport-https", "gnupg2")
    assert KEY_URL == "https://packages.treasuredata.com/GPG-KEY-td-agent"
    assert TD_KEY_ID == "ab97acbe"
    assert REPO_URL_BASE == "http://packages.treasuredata.com"
    assert APT_REPO_NAME == "td-agent"
    assert YUM_SECTION == "treasuredata"
    assert YUM_DESCRIPTION == "TreasureData"
    assert CONFIG_PATH == "/etc/td-agent/td-agent.conf"
    assert CONFIG_MODE == "0644"
    assert GEM_EXECUTABLE_V3 == "/opt/td-agent/embedded/bin/fluent-gem"
    assert GEM_EXECUTABLE_V4 == "/opt/td-agent/bin/fluent-gem"


# --- the pure helpers, unit-tested directly --------------------------------------


def test_fluent_gem_executable_splits_at_four():
    assert fluent_gem_executable(3) == GEM_EXECUTABLE_V3
    assert fluent_gem_executable(4) == GEM_EXECUTABLE_V4
    assert fluent_gem_executable(2) == GEM_EXECUTABLE_V3


def test_apt_repo_url_lowered_segments():
    assert (
        apt_repo_url(3, "ubuntu", "noble")
        == "http://packages.treasuredata.com/3/ubuntu/noble/"
    )


def test_distribution_parts_lower_and_read_codename():
    assert distribution_parts(UBUNTU_DIST) == ("ubuntu", "noble")


def test_distribution_parts_requires_both():
    with pytest.raises(ValueError, match="LinuxDistribution"):
        distribution_parts({"name": "Ubuntu", "release_meta": {}})
    with pytest.raises(ValueError, match="LinuxDistribution"):
        distribution_parts({"release_meta": {"VERSION_CODENAME": "noble"}})


def test_plugin_specs_pins_and_strips():
    hv = FluentdVars(
        plugins=[
            "plain",
            {"name": "pinned", "version": "1.2.3"},
            {"name": "gone", "state": "absent"},
        ]
    )
    assert plugin_specs(hv) == (
        ("plain", True, "plain"),
        ("pinned=1.2.3", True, "pinned"),
        ("gone", False, "gone"),
    )


def test_render_embeds_all_three_blocks():
    rendered = render_td_agent_conf(FluentdVars())
    assert "####\n## Source descriptions:\n##" in rendered
    assert DEFAULT_CONF_SOURCES in rendered
    assert DEFAULT_CONF_FILTERS in rendered
    assert DEFAULT_CONF_MATCHES in rendered
    assert rendered.endswith("</match>\n\n")
    assert "{{ " not in rendered


def test_render_is_the_template_with_defaults():
    # The template text with the three slots filled is exactly the default render.
    manual = (
        TD_AGENT_CONF_TEMPLATE.replace("{{ fluentd_conf_sources }}", DEFAULT_CONF_SOURCES)
        .replace("{{ fluentd_conf_filters }}", DEFAULT_CONF_FILTERS)
        .replace("{{ fluentd_conf_matches }}", DEFAULT_CONF_MATCHES)
    )
    assert render_td_agent_conf(FluentdVars()) == manual


def test_fluentd_plan_freezes_render_and_plugin_specs():
    plan = fluentd_plan(FluentdVars(version=4, plugins=["a", {"name": "b", "version": "9"}]))
    assert isinstance(plan, FluentdPlan)
    assert plan.package == "td-agent"
    assert plan.gem_bin == GEM_EXECUTABLE_V4
    assert plan.config_content == render_td_agent_conf(
        FluentdVars(version=4, plugins=["a", {"name": "b", "version": "9"}])
    )
    assert plan.plugins == (("a", True, "a"), ("b=9", True, "b"))
    assert hash(plan) == hash(
        FluentdPlan(
            config_content=plan.config_content,
            package=plan.package,
            package_state=plan.package_state,
            service_name=plan.service_name,
            service_state=plan.service_state,
            service_enabled=plan.service_enabled,
            gem_bin=plan.gem_bin,
            plugins=plan.plugins,
        )
    )


def test_model_is_frozen_and_hashable():
    v = FluentdVars()
    assert hash(v) is not None
    with pytest.raises(ValidationError):
        v.version = 5


def test_plugin_model_is_frozen_and_rejects_blank_name():
    p = Plugin(name="x")
    assert hash(p) is not None
    with pytest.raises(ValidationError):
        Plugin(name="   ")
    with pytest.raises(ValidationError):
        Plugin(name="x", state="installed")


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"service_name": ""}, "service_name"),
        ({"package_state": "installed"}, "package_state"),
        ({"service_state": "removed"}, "service_state"),
        ({"plugins": [{"version": "1"}]}, "name"),
        ({"version": "not-a-number"}, "version"),
    ],
)
def test_invalid_role_values_fail_fast(overrides, match):
    """The role's implicit type gates are pydantic rejections now (D12)."""
    inventory = make_inventory(**overrides)
    with pytest.raises(ValidationError, match=match):
        resolve_vars(FluentdVars, "fluentd", inventory)


def test_numeric_string_version_coerces():
    v = resolve_vars(FluentdVars, "fluentd", make_inventory(version="4"))
    assert v["ubuntu"].version == 4


def test_plugins_accept_bare_strings_and_dicts():
    v = resolve_vars(
        FluentdVars, "fluentd", make_inventory(plugins=["one", {"name": "two", "version": "1"}])
    )
    hv = v["ubuntu"]
    assert [p.name for p in hv.plugins] == ["one", "two"]
    assert hv.plugins[1].version == "1"


def test_inventory_role_variables_bind_and_typos_raise():
    inventory = make_inventory(service_name="td-agent-custom", package_state="latest")
    v = resolve_vars(FluentdVars, "fluentd", inventory)
    assert v["ubuntu"].service_name == "td-agent-custom"
    assert v["ubuntu"].package_state == "latest"

    with pytest.raises(RoleVarsError, match="packagez"):
        resolve_vars(FluentdVars, "fluentd", make_inventory(packagez="x"))
