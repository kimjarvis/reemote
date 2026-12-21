# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``solr`` role (design doc section 17.7).

The role is library code, so it is imported (``from reemote.roles import
solr``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, solr(vars_set), host_factory=...)``. The Ansible play's
shape -- user/group, dependency packages, a gated script install, five
``lineinfile`` edits behind one handler, an on-target core loop, a trim stage --
is one pass of one deploy here: the requests, the ``stat``/distribution reads as
``fact`` barriers, the script/probe/create/runs as ``act`` barriers, and the
``notify: restart solr`` fan-in as the ``configure done`` checkpoint.

Five assertions carry this migration's claims:

* **the install branch is a barrier read, not a frozen plan.** The fresh
  Ubuntu stream parks on ``FileExists`` in wave 1 and runs download, extract
  and the script act in wave 2; a second pass against the same persistent host
  reads ``FileExists`` as ``True`` and emits none of them -- no fetch, no
  shell, no change (D2/D3).
* **the five lineinfile tasks converge as one transform.** Pass 1 rewrites the
  stale ``solr.in.sh`` (``SOLR_HEAP`` dropped, four lines set); pass 2 reads
  the fixpoint back and changes nothing, and the mode companion converges on
  the file's stat row (D7).
* **the handler fires exactly when configure changes.** The checkpoint line
  reads ``1 host notified`` on pass 1 and ``0 hosts notified`` on pass 2, and
  ``Restart solr (handler)`` appears only in the first report (D8).
* **the RHEL workaround rides the fresh branch only.** The stop act and the
  ``daemon_reload`` appear in the RedHat fresh stream and are absent whole on
  the rerun, because the D2 gate skips ``run_install_script``.
* **the failures are the body's errors.** A non-zero install script, probe or
  create chain exits the run as ``CommandError`` -- the barrier's ``Result``
  is data, the role raises (D4/D9).

Seeding choices, none of them a bridge:

* ``archive_members`` is keyed on the URL spool path ``files.unarchive``
  stages to, and the listing carries the ``solr-9.11.0/`` directory member and
  ``bin/install_solr_service.sh``: those answer the operation's in-flight
  ``creates`` gate.
* ``shell_results`` is keyed by each act's verbatim ``sudo`` rendering, and the
  files the install script would leave behind -- ``bin/solr``, the stale
  ``solr.in.sh``, the install and data directories -- are planted by
  :class:`SolrHost`, a ``SimulatedHost`` subclass whose ``_run_shell`` records
  them. A simulation limit, not a library bug: the real script writes exactly
  those paths.
* the workspace ``/root`` is seeded as a directory (it exists on a real host),
  the tarball and extracted tree are not: pass 1's operations create them and
  pass 2's ``FileExists`` gate skips the branch whole, which is deviation D2's
  point.
* the control-side tarball fetch is stubbed by the ``canned_fetch`` fixture:
  SimulatedHost does not intercept the control-side fetch.
"""

import posixpath
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import CommandError, resolve_vars, run_waves
from reemote.core import Privilege
from reemote.modules.files import files as files_module
from reemote.modules.files.files import _unarchive_spool_path
from reemote.roles import SolrVars, solr
from reemote.roles.solr import (
    DEPENDENCIES,
    RHEL9_WRAPPER,
    RHEL78_WRAPPER,
    UBUNTU_WRAPPER,
    SolrPlan,
    config_pairs,
    config_transform,
    core_command,
    install_script_command,
    solr_plan,
    wrapper_packages_for,
)
from tests.simulated_host import SimulatedHost

DISTROS = {
    "Ubuntu": {"name": "Ubuntu", "family": "Debian", "major": 24, "minor": 0, "release_meta": {}},
    "RedHat": {"name": "CentOS", "family": "RedHat", "major": 9, "minor": None, "release_meta": {}},
}
HOSTS = {"Ubuntu": "ubuntu", "RedHat": "centos"}

#: A gzip-magic binary body (never valid UTF-8): the canned control-side
#: tarball, opaque to the simulation, which reads only ``archive_members``.
FAKE_TARBALL = b"\x1f\x8b\x08\x00\x00\x00\x00\x00fake-solr-tarball"

#: The config file ``install_solr_service.sh`` leaves behind, in the shape
#: ``configure.yml`` was written against: a ``SOLR_HEAP`` line to drop and a
#: commented ``SOLR_JAVA_MEM`` line for the ``^.?`` regexps to replace.
STALE_CONFIG = b'SOLR_HEAP="512m"\n#SOLR_JAVA_MEM="-Xms1g -Xmx1g"\n'

#: The transform's fixpoint on :data:`STALE_CONFIG` with the role defaults.
EXPECTED_CONFIG = (
    b'SOLR_JAVA_MEM="-Xms256M -Xmx512M"\n'
    b'SOLR_PORT="8983"\n'
    b'SOLR_TIMEZONE="UTC"\n'
    b'SOLR_OPTS="$SOLR_OPTS -Dlog4j2.formatMsgNoLookups=true"\n'
)

# The stable request names, spelled once here so an assertion failure points at
# the role's own vocabulary.
GROUP_NAME = "Ensure Solr group exists"
USER_NAME = "Ensure Solr user exists"
DEPS_NAME = "Ensure dependencies are installed"
WRAPPER_NAME = "Ensure service wrapper is installed"
DOWNLOAD_NAME = "Download Solr"
EXPAND_NAME = "Expand Solr"
SCRIPT_NAME = "Run Solr installation script"
STOP_NAME = "Ensure solr is stopped (RHEL workaround)"
RELOAD_NAME = "Run systemd daemon_reload (RHEL workaround)"
SERVICE_NAME = "Ensure solr is started and enabled on boot"
TRANSFORM_NAME = "Apply Solr configuration changes"
COMPANION_NAME = "Set Solr configuration file attributes"
HANDLER_NAME = "Restart solr (handler)"
PROBE_NAME = "Check current list of Solr cores"
DIR_NAME = "Ensure Solr conf directories exist (collection1)"
CREATE_NAME = "Create Solr core collection1"
RM_NAME = "Remove the downloaded Solr archive"
CRUFT_NAMES = ("Remove Solr docs", "Remove Solr example dir")


# --- fixtures and rig ---------------------------------------------------------


@pytest.fixture(autouse=True)
def canned_fetch(monkeypatch):
    """Replace the control-side tarball fetch with a canned-bytes stub.

    Both ``files.download_url`` and ``files.unarchive`` look ``_fetch_url_bytes``
    up as a module global at call time, so patching the module attribute
    redirects both fetches. Returns the list of URLs the stub was called with,
    so a test can assert the fresh branch fetches twice -- and that a
    converged pass fetches nothing at all, which is the D2 gate.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return FAKE_TARBALL

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def make_inventory(family: str = "Ubuntu", **roles: dict[str, Any]) -> list[dict[str, Any]]:
    """A one-host inventory for *family*, role vars on the ``solr`` mapping.

    The role variables ride on the entry's ``solr`` role mapping, written with
    the model's bare field names. Each keyword argument names a role and
    updates that role's mapping, so a test changes a variable exactly the way
    an operator does.
    """
    entry: dict[str, Any] = {
        "host": HOSTS[family],
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"solr": {}},
    }
    for role, variables in roles.items():
        entry["roles"].setdefault(role, {}).update(variables)
    return [entry]


def plan_for(entry: dict[str, Any]) -> SolrPlan:
    """The role's own :class:`SolrPlan` for one inventory entry.

    Built the way the body builds it -- ``solr_plan`` over the bound model --
    so the seed keys (the spool path, every shell) are the values the real run
    will use rather than a second copy of the path arithmetic.
    """
    return solr_plan(SolrVars.model_validate(entry["roles"]["solr"]))


def probe_shell(plan: SolrPlan) -> str:
    """The seam key the core-list probe act renders to."""
    return f"sudo curl -s http://{plan.connect_host}:{plan.port}/solr/admin/cores"


def rm_shell(plan: SolrPlan) -> str:
    """The seam key the fresh-install workspace cleanup renders to."""
    return f"sudo rm -f {plan.tgz_path} && rm -rf {plan.src_dir}"


class SolrHost(SimulatedHost):
    """A simulated host whose install script really leaves Solr behind.

    The ``Shell`` seam answers from ``shell_results`` and mutates no store, so
    a role that runs a installer and then branches on its products needs those
    products planted. Under ``run_waves`` the *next pass's* ``FileExists``
    fact reads the stores directly, so recording them inside the seam is
    enough: no test code runs between the action and the rerun, which is the
    point of the wave stream. A simulation limit, not a library bug -- the
    upstream ``install_solr_service.sh`` writes ``bin/solr``, the
    ``/etc/default`` file and the data home.

    ``plan`` is set per host by :func:`make_hosts` from that host's own
    resolved plan, so a test that overrides paths still converges.
    """

    plan: Any = None

    async def _run_shell(self, shell: str) -> Any:
        result = await super()._run_shell(shell)
        if result.exit_status == 0 and "install_solr_service.sh" in shell:
            _regular_file(self, f"{self.plan.install_path}/bin/solr", b"#!/bin/sh\n")
            _regular_file(self, self.plan.config_file, STALE_CONFIG)
            self.directory_stats[self.plan.install_path] = {
                "mode": 755,
                "user": "root",
                "group": "root",
            }
            self.existing_files.add(self.plan.install_path)
            self.directory_stats[f"{self.plan.home}/data"] = {
                "mode": 755,
                "user": self.plan.user,
                "group": self.plan.group,
            }
            self.existing_files.add(f"{self.plan.home}/data")
        return result


def _regular_file(host: SimulatedHost, path: str, content: bytes, mode: int = 644) -> None:
    """Seed a regular file across the three stores its facts read."""
    host.remote_files[path] = content
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": mode,
        "size": len(content),
    }


def seed(host: SolrHost, entry: dict[str, Any], *, script_exit: int = 0, probe_exit: int = 0) -> None:
    """Pre-state: a stock machine of the entry's family with no Solr at all.

    Nothing solr-related exists: ``apt_packages``/``packages`` are empty (so
    the dependency requests change), no group or user, and the workspace
    exists but holds no tarball or tree (``/root`` does on a real host).
    """
    host.linux_distribution = dict(DISTROS[entry["family"]])
    host.apt_packages = {}
    host.packages = {}
    host.os_groups = []
    host.os_users = {}
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        entry["roles"]["solr"].get("workspace", "/root"): {"mode": 700, "user": "root", "group": "root"}
    }
    host.existing_files |= set(host.directory_stats)
    host.services = {}
    host.enabled_services = set()
    host.command_paths = {}

    plan = plan_for(entry)
    host.plan = plan
    # The directory member (trailing slash) plus the install script: the
    # extraction registers them, so the branch's own ``creates`` gate is
    # answerable and the seam stays honest about what pass 2 reads.
    base = posixpath.basename(plan.src_dir)
    host.archive_members = {
        _unarchive_spool_path(plan.tarball_url): (
            base + "/",
            f"{base}/bin/install_solr_service.sh",
            f"{base}/bin/solr",
        )
    }
    host.shell_results["sudo " + install_script_command(plan)] = {
        "exit_status": script_exit,
        "stdout": "solr installed" if script_exit == 0 else "",
        "stderr": "" if script_exit == 0 else "install failed",
    }
    if entry["family"] == "RedHat":
        # The workaround tolerates any exit (``failed_when: false``), so the
        # key only has to answer, not succeed.
        host.shell_results[f"sudo service {plan.service_name} stop"] = {
            "exit_status": 0,
            "stdout": "",
            "stderr": "",
        }
    # The canned response deliberately does NOT contain a core name, so the
    # fresh pass runs the directory request and the create chain.
    host.shell_results[probe_shell(plan)] = {
        "exit_status": probe_exit,
        "stdout": '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}',
        "stderr": "",
    }
    for core in plan.cores:
        host.shell_results["sudo " + core_command(plan, core)] = {
            "exit_status": 0,
            "stdout": f"Core {core} created",
            "stderr": "",
        }
    host.shell_results[rm_shell(plan)] = {"exit_status": 0, "stdout": "", "stderr": ""}


def make_hosts(
    inventory: list[dict[str, Any]], *, script_exit: int = 0, probe_exit: int = 0
) -> dict[str, SolrHost]:
    """Materialize the inventory into persistent simulated hosts, seeded.

    Only the target-family entries are seeded, so an off-target host keeps its
    stock empty stores and an accidental request on it shows up as untouched
    state.
    """
    hosts: dict[str, SolrHost] = {}
    for entry in inventory:
        host = SolrHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host, entry, script_exit=script_exit, probe_exit=probe_exit)
        hosts[host.name] = host
    return hosts


async def run_role(inventory: list[dict[str, Any]], hosts: dict[str, SolrHost], *, dry: bool = False) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next, which is the whole point of the second run.
    """
    vars_set = resolve_vars(SolrVars, "solr", inventory)

    def factory(entry: dict[str, Any]) -> SolrHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, solr(vars_set), host_factory=factory, dry=dry
    )
    return report


# --- report readers -----------------------------------------------------------


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def host_records(report: Any, host: str = "ubuntu") -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barrier_names(report: Any, host: str = "ubuntu") -> list[str]:
    """The label of every barrier *host* parked on, in wave order.

    Mirrors what ``report.tree()`` prints: an action barrier is labelled by its
    own ``name``, a fact barrier carries none and is labelled by the fact class;
    the checkpoint keeps its own name.
    """
    labels = []
    for record in host_records(report, host):
        barrier = record.barrier
        if barrier is None:
            continue
        labels.append(getattr(barrier, "name", "") or barrier.fact_cls.__name__)
    return labels


def wave_of(report: Any, name: str, host: str = "ubuntu") -> int:
    """The wave one request name was applied in."""
    return next(
        record.wave
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )


def barrier_waves(report: Any, host: str = "ubuntu") -> dict[str, int]:
    """The wave each barrier was parked in, keyed by its tree label."""
    waves = {}
    for record in host_records(report, host):
        barrier = record.barrier
        if barrier is None:
            continue
        waves[getattr(barrier, "name", "") or barrier.fact_cls.__name__] = record.wave
    return waves


def request_kwargs(report: Any, name: str, host: str = "ubuntu") -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    record = next(
        record
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def request_for(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The planned ``OperationRequest`` called *name* (meta + kwargs live)."""
    record = next(
        record
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request


# --- variables ----------------------------------------------------------------


def test_model_defaults_match_the_role_defaults():
    """``defaults/main.yml``, verbatim: version, workspace, user, port, cores."""
    hv = SolrVars()

    assert hv.version == "9.11.0"
    assert (hv.workspace, hv.user, hv.service_name) == ("/root", "solr", "solr")
    assert hv.install_dir == "/opt"
    assert hv.port == 8983
    assert hv.cores == ("collection1",)
    assert (hv.xms, hv.xmx) == ("256M", "512M")
    assert hv.opts == "$SOLR_OPTS -Dlog4j2.formatMsgNoLookups=true"


def test_plan_arithmetic():
    """The derived paths are the role's own interpolations (D11)."""
    plan = solr_plan(SolrVars())

    assert plan.install_path == "/opt/solr"
    assert plan.installed_check == "/opt/solr/bin/solr"
    assert plan.home == "/var/solr"
    assert plan.group == "solr"
    assert plan.tgz_path == "/root/solr-9.11.0.tgz"
    assert plan.creates_path == "/root/solr-9.11.0/bin/install_solr_service.sh"
    assert plan.config_file == "/etc/default/solr.in.sh"
    assert plan.default_core_path == "/opt/solr/server/solr/configsets/_default/conf/"
    assert plan.tarball_url == (
        "https://archive.apache.org/dist/solr/solr/9.11.0/solr-9.11.0.tgz"
    )


def test_sentinel_defaults_track_the_service_name():
    """``service_name=solr9`` moves install path, home, config and check (D11)."""
    plan = solr_plan(SolrVars(service_name="solr9"))

    assert plan.install_path == "/opt/solr9"
    assert plan.installed_check == "/opt/solr9/bin/solr"
    assert plan.home == "/var/solr9"
    assert plan.config_file == "/etc/default/solr9.in.sh"


@pytest.mark.parametrize("version", ["5", "6.6", "8.11.0", "9.11.0"])
def test_version_shape_accepts_dotted_digits(version: str):
    assert SolrVars(version=version).version == version


@pytest.mark.parametrize("version", ["", "4.18.1", "v9.11.0", "9.11.0-rc1", "9.11.0.1"])
def test_version_shape_rejects_anything_else(version: str):
    """Including majors below 5 -- the role's own include gates make them a no-op (D5)."""
    with pytest.raises(ValidationError):
        SolrVars(version=version)


def test_pre_nine_url_lives_on_the_lucene_mirror():
    """``main.yml``'s ``solr_project_mirror`` set_fact pair (D5)."""
    plan8 = solr_plan(SolrVars(version="8.11.0"))
    assert plan8.tarball_url == (
        "https://archive.apache.org/dist/lucene/solr/8.11.0/solr-8.11.0.tgz"
    )

    plan7 = solr_plan(SolrVars(version="6.6.6"))
    assert plan7.default_core_path == "/opt/solr/example/files/conf/"


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_port_must_be_a_valid_tcp_port(port: int):
    with pytest.raises(ValidationError):
        SolrVars(port=port)


def test_cores_list_freezes_to_a_tuple():
    """A YAML sequence arrives as a list; ``op()`` arguments need tuples."""
    hv = SolrVars.model_validate({"cores": ["a", "b"]})
    assert hv.cores == ("a", "b")


def test_install_script_flags_are_version_gated():
    """The ``-n`` (6.3.0+) and ``-f`` (5.4.0+) gates compare int tuples (D5)."""
    full = install_script_command(solr_plan(SolrVars()))
    assert full == (
        "/root/solr-9.11.0/bin/install_solr_service.sh /root/solr-9.11.0.tgz"
        " -i /opt -d /var/solr -u solr -s solr -p 8983 -n -f"
    )
    assert install_script_command(solr_plan(SolrVars(version="6.2.0"))).endswith("-f")
    assert "-n" not in install_script_command(solr_plan(SolrVars(version="6.2.0")))
    bare5 = install_script_command(solr_plan(SolrVars(version="5.2.0")))
    assert "-n" not in bare5 and "-f" not in bare5


@pytest.mark.parametrize(
    ("family", "major", "expected"),
    [
        ("Ubuntu", 24, UBUNTU_WRAPPER),
        ("RedHat", 9, RHEL9_WRAPPER),
        ("RedHat", 10, RHEL9_WRAPPER),
        ("RedHat", 8, RHEL78_WRAPPER),
        ("RedHat", None, RHEL78_WRAPPER),
    ],
)
def test_wrapper_package_dispatch(family: str, major: Any, expected: tuple[str, ...]):
    """``install.yml``'s three wrapper tasks, read off the distribution fact (D6)."""
    assert wrapper_packages_for(family, {"major": major}) == expected


def test_transform_drops_heap_and_rewrites_lines_in_order():
    """The D7 whole-file semantics on the installer's own file shape."""
    transform = config_transform(config_pairs(SolrVars()))

    assert transform(STALE_CONFIG.decode()) == EXPECTED_CONFIG.decode()
    # Fixpoint: the managed file re-read is already the answer (D7).
    assert transform(EXPECTED_CONFIG.decode()) == EXPECTED_CONFIG.decode()
    # An absent file is a change: the four lines, created (configure.yml).
    assert transform(None) == EXPECTED_CONFIG.decode()


def test_unknown_keys_are_rejected():
    """The model is ``extra="forbid"``: a typoed role-mapping key never binds."""
    with pytest.raises(ValueError):
        resolve_vars(SolrVars, "solr", make_inventory(solr={"solr_version": "8.11.0"}))


# --- the fresh ubuntu pass ------------------------------------------------------


async def test_first_pass_installs_configures_and_starts(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    plan = plan_for(inventory[0])

    # user.yml ran before anything else: group, then user with that group.
    assert "solr" in host.os_groups
    assert host.os_users["solr"]["group"] == "solr"

    # install.yml: the dependencies (curl added, D9) and the Ubuntu wrapper.
    assert set(DEPENDENCIES) <= set(host.apt_packages)
    assert "init-system-helpers" in host.apt_packages

    # D3: the tarball is fetched twice control-side (download + URL unarchive),
    # both inside the D2 branch, and the script ran exactly once.
    assert canned_fetch == [plan.tarball_url, plan.tarball_url]
    assert host.ran_shells == [
        "sudo " + install_script_command(plan),
        probe_shell(plan),
        "sudo " + core_command(plan, "collection1"),
        rm_shell(plan),
    ]

    # The installer's products are on the host and the transform rewrote the
    # stale config to the four managed lines (D7).
    assert f"{plan.install_path}/bin/solr" in host.existing_files
    assert host.remote_files[plan.config_file] == EXPECTED_CONFIG
    assert b"SOLR_HEAP" not in host.remote_files[plan.config_file]
    assert host.file_stats[plan.config_file]["mode"] == 644

    # The service is up and enabled; the handler fired on the notified host.
    assert host.services["solr.service"] == "active"
    assert "solr.service" in host.enabled_services
    assert HANDLER_NAME in {entry.name for entry in changed_entries(report)}


async def test_the_barrier_sequence_is_the_full_stream(canned_fetch):
    """Every in-stream read the Ansible play performed, in task order."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barrier_names(report) == [
        "LinuxDistribution",
        "FileExists",
        SCRIPT_NAME,
        "configure done",
        PROBE_NAME,
        CREATE_NAME,
        RM_NAME,
    ]
    assert barrier_waves(report) == {
        "LinuxDistribution": 0,
        "FileExists": 1,
        SCRIPT_NAME: 2,
        "configure done": 3,
        PROBE_NAME: 4,
        CREATE_NAME: 5,
        RM_NAME: 6,
    }


async def test_configure_precedes_the_checkpoint_which_precedes_the_handler(canned_fetch):
    """D8's ordering claim in wave terms: the restart lands after configure,
    before the core loop addresses the (possibly re-ported) server."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert wave_of(report, TRANSFORM_NAME) == 3
    assert wave_of(report, SERVICE_NAME) == 3
    assert barrier_waves(report)["configure done"] == 3
    assert wave_of(report, HANDLER_NAME) == 4
    assert barrier_waves(report)[PROBE_NAME] == 4
    assert wave_of(report, DIR_NAME) == 5


async def test_requests_forward_the_roles_own_arguments(canned_fetch):
    """The unarchive carries the URL src and ``creates`` marker (D3); the
    transform carries the config path and mode (D7)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    plan = plan_for(inventory[0])

    expand = request_kwargs(report, EXPAND_NAME)
    assert expand["src"] == plan.tarball_url
    assert expand["dest"] == "/root"
    assert expand["creates"] == plan.creates_path
    assert request_kwargs(report, DOWNLOAD_NAME)["dest"] == plan.tgz_path

    transform = request_kwargs(report, TRANSFORM_NAME)
    assert transform["path"] == plan.config_file
    assert transform["mode"] == "0644"
    assert callable(transform["transform"])
    assert request_kwargs(report, SERVICE_NAME)["service"] == "solr"


async def test_every_write_is_privileged(canned_fetch):
    """``op(sudo=True)`` normalizes onto each request as the Privilege enum."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for name in (
        GROUP_NAME,
        USER_NAME,
        DEPS_NAME,
        WRAPPER_NAME,
        DOWNLOAD_NAME,
        EXPAND_NAME,
        SERVICE_NAME,
        TRANSFORM_NAME,
        COMPANION_NAME,
        DIR_NAME,
    ):
        assert request_for(report, name).sudo is Privilege.ON, name


# --- the rerun converges --------------------------------------------------------


async def test_second_pass_changes_nothing_fetches_nothing(canned_fetch):
    """The idempotence claim: the machine, not a frozen plan, quiets the role.

    Pass 2: ``FileExists`` reads the ``bin/solr`` the installer act planted, so
    the whole fetch/script branch is never emitted -- no control-side fetch,
    no install shell, no workspace cleanup -- and the transform reads its own
    fixpoint back.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"
    plan = plan_for(inventory[0])

    second = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert changed_entries(second) == []
    assert canned_fetch == [plan.tarball_url, plan.tarball_url], "D2: pass 2 never fetches"
    # The install script and the workspace cleanup run exactly once; the
    # probe and create chain ride every pass, as the Ansible ``when:`` did.
    assert host.ran_shells == [
        "sudo " + install_script_command(plan),
        probe_shell(plan),
        "sudo " + core_command(plan, "collection1"),
        rm_shell(plan),
        probe_shell(plan),
        "sudo " + core_command(plan, "collection1"),
    ]
    assert barrier_names(second) == [
        "LinuxDistribution",
        "FileExists",
        "configure done",
        PROBE_NAME,
        CREATE_NAME,
    ]
    assert "0 hosts notified" in second.tree(show_commands=True)
    assert HANDLER_NAME not in {entry.name for entry in second.merged().log}


async def test_existing_core_skips_the_directory_and_create_chain(canned_fetch):
    """``when: item not in solr_cores_current.content`` as an in-stream read.

    A probe response that names the core quietens the whole loop: the pass
    still reads the probe, then trims -- and creates nothing.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    plan = plan_for(inventory[0])
    host.shell_results[probe_shell(plan)]["stdout"] = '{"initArgs":{},"collection1":[]}'

    report = await run_role(inventory, hosts)

    assert DIR_NAME not in report.tree(show_commands=True)
    assert CREATE_NAME not in barrier_names(report)
    assert f"{plan.home}/data/collection1" not in host.directory_stats
    assert host.ran_shells[-1] == rm_shell(plan)


# --- the rhel branch ------------------------------------------------------------


async def test_redhat_first_pass_runs_the_wrapper_and_workaround(canned_fetch):
    """dnf packages, the RHEL9 wrapper pair, and the stop/daemon-reload pair."""
    inventory = make_inventory("RedHat")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["centos"]
    plan = plan_for(inventory[0])

    assert set(DEPENDENCIES) <= set(host.packages)
    assert {"initscripts-service", "chkconfig"} <= set(host.packages)
    assert host.ran_shells[:2] == [
        "sudo " + install_script_command(plan),
        f"sudo service {plan.service_name} stop",
    ]
    assert barrier_waves(report, "centos") == {
        "LinuxDistribution": 0,
        "FileExists": 1,
        SCRIPT_NAME: 2,
        STOP_NAME: 3,
        "configure done": 4,
        PROBE_NAME: 5,
        CREATE_NAME: 6,
        RM_NAME: 7,
    }
    assert wave_of(report, RELOAD_NAME, "centos") == 4

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert STOP_NAME not in second.tree(show_commands=True)
    assert RELOAD_NAME not in second.tree(show_commands=True)


async def test_rhel8_takes_the_pre_nine_wrapper_pair(canned_fetch):
    """The distribution fact, not a frozen constant, picks the wrapper (D6)."""
    inventory = make_inventory("RedHat")
    hosts = make_hosts(inventory)
    hosts["centos"].linux_distribution = {
        "name": "CentOS",
        "family": "RedHat",
        "major": 8,
        "minor": None,
        "release_meta": {},
    }

    await run_role(inventory, hosts)
    host = hosts["centos"]

    assert "initscripts" in host.packages
    assert "initscripts-service" not in host.packages


# --- opt-out variables ----------------------------------------------------------


async def test_create_user_false_skips_the_accounts():
    inventory = make_inventory(solr={"create_user": False})
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    assert GROUP_NAME not in report.tree(show_commands=True)
    assert USER_NAME not in report.tree(show_commands=True)
    assert hosts["ubuntu"].os_groups == []


async def test_service_manage_false_skips_the_service_request():
    inventory = make_inventory(solr={"service_manage": False})
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    assert SERVICE_NAME not in report.tree(show_commands=True)
    # The restart handler still *starts* the service on the changed pass, but
    # nothing enables it on boot -- that was the skipped request's job.
    assert hosts["ubuntu"].enabled_services == set()


async def test_restart_handler_enabled_false_never_restarts(canned_fetch):
    """The handler's own ``when:`` gates the deploy, notified hosts or not."""
    inventory = make_inventory(solr={"restart_handler_enabled": False})
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    assert HANDLER_NAME not in report.tree(show_commands=True)


async def test_empty_cores_skip_the_probe_whole():
    """D12: ``when: solr_cores is defined`` becomes the non-empty tuple gate."""
    inventory = make_inventory(solr={"cores": []})
    hosts = make_hosts(inventory)
    plan = plan_for(inventory[0])

    report = await run_role(inventory, hosts)

    assert PROBE_NAME not in barrier_names(report)
    assert probe_shell(plan) not in hosts["ubuntu"].ran_shells


async def test_remove_cruft_adds_the_two_declarative_removals():
    """D10's opt-in branch: ``files.file(present=False, force=True)`` pairs."""
    inventory = make_inventory(solr={"remove_cruft": True})
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)

    for name in CRUFT_NAMES:
        assert name in report.tree(show_commands=True)
    assert request_kwargs(report, CRUFT_NAMES[0])["path"] == "/opt/solr/docs"
    assert request_kwargs(report, CRUFT_NAMES[1])["path"] == "/opt/solr/example"
    assert request_kwargs(report, CRUFT_NAMES[0])["present"] is False

    # They converge: pass 2 reads the absent trees back and changes nothing.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- failures are the body's errors ----------------------------------------------


async def test_install_script_failure_raises_command_error(canned_fetch):
    """D4: the barrier's non-zero exit is data, so the body raises."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, script_exit=1)

    with pytest.raises(CommandError, match="install_solr_service.sh"):
        await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    # The failed script planted nothing: the D2 gate would re-open the branch.
    assert "/opt/solr/bin/solr" not in host.existing_files
    assert host.plan.config_file not in host.remote_files


async def test_probe_failure_raises_command_error(canned_fetch):
    """D9: the ``uri`` task failed the play when Solr was unreachable."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, probe_exit=7)

    with pytest.raises(CommandError, match="curl -s"):
        await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    assert not any(CREATE_NAME in shell for shell in host.ran_shells)


# --- the family guard --------------------------------------------------------------


async def test_off_family_alpine_host_is_never_touched(canned_fetch):
    """The guard is the body's opening ``if``: no records, no mutation."""
    inventory = make_inventory() + [
        {
            "host": "alpine",
            "family": "Alpine",
            "connection": {"address": "192.0.2.20", "username": "root"},
        }
    ]
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["alpine"]
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.ran_shells == []
    assert host_records(report, "alpine") == []
    assert not any(entry.host == "alpine" for entry in report.merged().log)


def test_guard_precedes_the_vars_lookup():
    """An off-target host returns before ``for_host`` and before any barrier:
    driving the body directly raises ``StopIteration`` on the first ``next``."""
    alpine_inventory = [
        {
            "host": "alpine",
            "family": "Alpine",
            "connection": {"address": "192.0.2.20", "username": "root"},
        }
    ]
    vars_set = resolve_vars(SolrVars, "solr", alpine_inventory)
    host = SimulatedHost.from_inventory(alpine_inventory[0])

    gen = solr(vars_set)(host)
    with pytest.raises(StopIteration):
        next(gen)


# --- dry preview ---------------------------------------------------------------------


async def test_dry_preview_parks_on_the_distribution_read():
    """``dry=True`` is one wave deep: accounts planned, nothing applied.

    The preview stops at the ``LinuxDistribution`` barrier, so the install
    branch -- whose shape depends on both the fact and the ``FileExists``
    read -- is never planned, and the fetch stub is never called.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert host.remote_files == {}
    assert host.apt_packages == {}
    assert host.ran_shells == []
    assert barrier_names(report) == ["LinuxDistribution"]
    assert "unknown until run" in report.tree(show_commands=True)


# --- tree snapshots (captured from a real probe run, never hand-written) ------

UBUNTU_FIRST_TREE = """\
(root)
  wave 0
    ubuntu: Ensure Solr group exists [changed: group solr absent, will create]
        $ sudo groupadd solr
    ubuntu: Ensure Solr user exists  [changed: user solr absent, will create; home /home/solr missing, will create]
        $ sudo useradd -d /home/solr -g solr -M solr
        $ sudo mkdir -p /home/solr
        $ sudo chown solr:solr /home/solr
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Ensure dependencies are installed [changed: 4 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install lsof acl sudo curl
    ubuntu: Ensure service wrapper is installed [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install init-system-helpers
    barrier: FileExists → False
  wave 2
    ubuntu: Download Solr            [changed: content /root/solr-9.11.0.tgz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-2e612c6c22afe7f8/content
        $ sudo sh -c 'mkdir -p /root && cp /tmp/reemote-install-2e612c6c22afe7f8/content /root/solr-9.11.0.tgz && chmod 644 /root/solr-9.11.0.tgz && rm -rf /tmp/reemote-install-2e612c6c22afe7f8'
    ubuntu: Expand Solr              [changed: will extract https://archive.apache.org/dist/solr/solr/9.11.0/solr-9.11.0.tgz into /root]
        $ scp <files unarchive> -> /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
        $ sudo tar -xz -f /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz -C /root
        $ sudo rm -rf /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
    barrier: Run Solr installation script → {'exit_status': 0, 'stdout': 'solr installed', 'stderr': ''}
  wave 3
    ubuntu: Ensure solr is started and enabled on boot [changed: solr.service not running (None), will start; solr.service not enabled, will enable]
        $ sudo systemctl start solr.service
        $ sudo systemctl enable solr.service
    ubuntu: Apply Solr configuration changes [changed: content /etc/default/solr.in.sh differs, will install]
        $ scp <files install> -> /tmp/reemote-install-a8369ce88ff5526a/content
        $ sudo sh -c 'mkdir -p /etc/default && cp /tmp/reemote-install-a8369ce88ff5526a/content /etc/default/solr.in.sh && chmod 644 /etc/default/solr.in.sh && rm -rf /tmp/reemote-install-a8369ce88ff5526a'
    ubuntu: Set Solr configuration file attributes [no change: file /etc/default/solr.in.sh already exists]
    barrier: configure done → 1 host notified
  wave 4
    ubuntu: Restart solr (handler)   [changed: solr.service already running; solr.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop solr.service
        $ sudo sleep 5
        $ sudo systemctl start solr.service
    barrier: Check current list of Solr cores → {'exit_status': 0, 'stdout': '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}', 'stderr': ''}
  wave 5
    ubuntu: Ensure Solr conf directories exist (collection1) [changed: /var/solr/data/collection1 missing, will create]
        $ sudo mkdir -p /var/solr/data/collection1
        $ sudo chmod -R 755 /var/solr/data/collection1
        $ sudo chown -R solr:solr /var/solr/data/collection1
    barrier: Create Solr core collection1 → {'exit_status': 0, 'stdout': 'Core collection1 created', 'stderr': ''}
  wave 6
    barrier: Remove the downloaded Solr archive → {'exit_status': 0, 'stdout': '', 'stderr': ''}"""

UBUNTU_SECOND_TREE = """\
(root)
  wave 0
    ubuntu: Ensure Solr group exists [no change: group solr already present]
    ubuntu: Ensure Solr user exists  [no change: user solr already as requested; directory /home/solr already exists]
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Ensure dependencies are installed [no change: all packages present]
    ubuntu: Ensure service wrapper is installed [no change: all packages present]
    barrier: FileExists → True
  wave 2
    ubuntu: Ensure solr is started and enabled on boot [no change: solr.service already running; solr.service already enabled]
    ubuntu: Apply Solr configuration changes [no change: content already up to date (/etc/default/solr.in.sh)]
    ubuntu: Set Solr configuration file attributes [no change: file /etc/default/solr.in.sh already exists]
    barrier: configure done → 0 hosts notified
  wave 3
    barrier: Check current list of Solr cores → {'exit_status': 0, 'stdout': '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}', 'stderr': ''}
  wave 4
    ubuntu: Ensure Solr conf directories exist (collection1) [no change: directory /var/solr/data/collection1 already exists]
    barrier: Create Solr core collection1 → {'exit_status': 0, 'stdout': 'Core collection1 created', 'stderr': ''}"""

UBUNTU_DRY_TREE = """\
(root)
  wave 0
    ubuntu: Ensure Solr group exists [changed: group solr absent, will create]
    ubuntu: Ensure Solr user exists  [changed: user solr absent, will create; home /home/solr missing, will create]
    barrier: LinuxDistribution → unknown until run"""

REDHAT_FIRST_TREE = """\
(root)
  wave 0
    centos: Ensure Solr group exists [changed: group solr absent, will create]
        $ sudo groupadd solr
    centos: Ensure Solr user exists  [changed: user solr absent, will create; home /home/solr missing, will create]
        $ sudo useradd -d /home/solr -g solr -M solr
        $ sudo mkdir -p /home/solr
        $ sudo chown solr:solr /home/solr
    barrier: LinuxDistribution → {'name': 'CentOS', 'family': 'RedHat', 'major': 9, 'minor': None, 'release_meta': {}}
  wave 1
    centos: Ensure dependencies are installed [changed: 4 package(s) to install]
        $ sudo dnf install -y lsof acl sudo curl
    centos: Ensure service wrapper is installed [changed: 2 package(s) to install]
        $ sudo dnf install -y initscripts-service chkconfig
    barrier: FileExists → False
  wave 2
    centos: Download Solr            [changed: content /root/solr-9.11.0.tgz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-2e612c6c22afe7f8/content
        $ sudo sh -c 'mkdir -p /root && cp /tmp/reemote-install-2e612c6c22afe7f8/content /root/solr-9.11.0.tgz && chmod 644 /root/solr-9.11.0.tgz && rm -rf /tmp/reemote-install-2e612c6c22afe7f8'
    centos: Expand Solr              [changed: will extract https://archive.apache.org/dist/solr/solr/9.11.0/solr-9.11.0.tgz into /root]
        $ scp <files unarchive> -> /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
        $ sudo tar -xz -f /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz -C /root
        $ sudo rm -rf /tmp/reemote-unarchive-15ba4e7de91d0143-solr-9.11.0.tgz
    barrier: Run Solr installation script → {'exit_status': 0, 'stdout': 'solr installed', 'stderr': ''}
  wave 3
    barrier: Ensure solr is stopped (RHEL workaround) → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 4
    centos: Run systemd daemon_reload (RHEL workaround) [changed: daemon-reload]
        $ sudo systemctl daemon-reload
    centos: Ensure solr is started and enabled on boot [changed: solr.service not running (None), will start; solr.service not enabled, will enable]
        $ sudo systemctl start solr.service
        $ sudo systemctl enable solr.service
    centos: Apply Solr configuration changes [changed: content /etc/default/solr.in.sh differs, will install]
        $ scp <files install> -> /tmp/reemote-install-a8369ce88ff5526a/content
        $ sudo sh -c 'mkdir -p /etc/default && cp /tmp/reemote-install-a8369ce88ff5526a/content /etc/default/solr.in.sh && chmod 644 /etc/default/solr.in.sh && rm -rf /tmp/reemote-install-a8369ce88ff5526a'
    centos: Set Solr configuration file attributes [no change: file /etc/default/solr.in.sh already exists]
    barrier: configure done → 1 host notified
  wave 5
    centos: Restart solr (handler)   [changed: solr.service already running; solr.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop solr.service
        $ sudo sleep 5
        $ sudo systemctl start solr.service
    barrier: Check current list of Solr cores → {'exit_status': 0, 'stdout': '{"responseHeader":{"status":0},"initArgs":{},"systems":{},"log":"NONE"}', 'stderr': ''}
  wave 6
    centos: Ensure Solr conf directories exist (collection1) [changed: /var/solr/data/collection1 missing, will create]
        $ sudo mkdir -p /var/solr/data/collection1
        $ sudo chmod -R 755 /var/solr/data/collection1
        $ sudo chown -R solr:solr /var/solr/data/collection1
    barrier: Create Solr core collection1 → {'exit_status': 0, 'stdout': 'Core collection1 created', 'stderr': ''}
  wave 7
    barrier: Remove the downloaded Solr archive → {'exit_status': 0, 'stdout': '', 'stderr': ''}"""


async def test_ubuntu_first_tree_snapshot(canned_fetch):
    """The whole seven-wave fresh stream, exactly as ``report.tree()`` prints it.

    The spool paths are content/URL hashes, deterministic for these inputs;
    the install-spool directories differ per payload, the unarchive spool is
    ``_unarchive_spool_path(url)``.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.tree(show_commands=True) == UBUNTU_FIRST_TREE


async def test_ubuntu_converged_tree_snapshot(canned_fetch):
    """The rerun: the install branch is gone whole, configure notifies nobody.

    The ``FileExists → True`` line and the absence of Download/Expand/script
    waves is the D2 gate in the report's own rendering; the create chain still
    runs because the canned probe response never names the core -- the same
    ``when:`` the Ansible loop used.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)

    assert second.tree(show_commands=True) == UBUNTU_SECOND_TREE


async def test_ubuntu_dry_tree_snapshot():
    """The dry preview parks on the distribution read: accounts planned only."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == UBUNTU_DRY_TREE


async def test_redhat_first_tree_snapshot(canned_fetch):
    """The RHEL stream is Ubuntu's plus the stop wave and the reload request."""
    inventory = make_inventory("RedHat")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.tree(show_commands=True) == REDHAT_FIRST_TREE
