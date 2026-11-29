# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``packer`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, packer(v), host_factory=...)``. The factory is plain
(non-``async``) and the role yields no barrier at all, so the whole deliverable
is one request wave -- the shape assertion below is the load-bearing one, and a
speculatively-added ``fact``/``act``/``checkpoint``/``control`` read breaks it
rather than hiding.

The zip download lives *inside* :func:`~reemote.modules.files.unarchive`, which
resolves ``files._fetch_url_bytes`` as a module global at call time; the
``canned_fetch`` fixture patches that seam (the helm/mailhog/kubectl precedent),
so the suite stays offline while proving the fetch fires exactly once per host
that needs it -- and not at all for a converged host, whose ``creates`` gate
short-circuits the operation before the fetch.

Idempotence is that ``creates`` gate, so no simulation bridge is needed:
``extract_archive`` writes the member path into ``existing_files`` (the
``FileExists`` seam), ``install_apt_packages`` records ``unzip`` and the chained
``AptUpdateCommand`` refreshes ``apt_update_stamp``, and the second pass reads all
three back. The mode the upstream task asked for is *not* asserted offline:
``extract_archive`` creates members through ``create_file`` (a 644 row, since the
simulation models no stored archive permissions), while the real ``unzip -o``
restores the ``0755`` Packer's zip carries (deviation D5).
"""

from typing import Any

import pytest

from reemote import run_waves
from reemote.core import Privilege
from reemote.modules.files import files as files_module
from reemote.roles import PackerVars, packer
from reemote.roles.packer import (
    APT_CACHE_VALID_TIME,
    BINARY,
    DEFAULT_ARCH,
    DEFAULT_BIN_PATH,
    DEFAULT_VERSION,
    TARGET_FAMILIES,
    UNZIP_PACKAGE,
    binary_path,
    packer_url,
)
from reemote.rolevars import resolve_vars
from reemote.stages import CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

ARCH = DEFAULT_ARCH
BIN_PATH = DEFAULT_BIN_PATH
BIN = binary_path(BIN_PATH)
URL = packer_url(DEFAULT_VERSION, ARCH)
UNZIP_NAME = "Ensure unzip is installed."
UNARCH_NAME = "Download and unarchive Packer."

# The URL spool ``files.unarchive`` stages the fetched zip into, computed with
# the module's own helper so the ``archive_members`` seed cannot drift.
SPOOL = files_module._unarchive_spool_path(URL)

# Non-UTF-8 bytes stand in for a real ``.zip`` body (the operation treats ``src``
# as binary and never decodes it).
FAKE_ZIP = b"PK\x03\x04 packer-canned-zip-bytes \x00\xff"


@pytest.fixture
def canned_fetch(monkeypatch):
    """Replace the control-side download with a canned-bytes stub.

    Returns the list of URLs the stub was called with, so a test can assert the
    fetch happened once -- and that a converged host, a ``creates``-gated host and
    an off-family host fetch nothing.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return FAKE_ZIP

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock x86_64 Ubuntu machine with no unzip and no Packer.

    ``apt_packages`` is empty and the update stamp unset, so the first pass
    installs and refreshes for real; ``/usr/local/bin`` exists (the extraction
    target the role assumes) and ``/tmp`` holds the fetch spool; the member
    listing reproduces Packer's zip -- one flat ``packer`` entry.
    """
    host.apt_packages = {}
    host.apt_update_stamp = None
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        "/tmp": {"mode": 1777, "user": "root", "group": "root"},
        BIN_PATH: {"mode": 755, "user": "root", "group": "root"},
    }
    host.existing_files |= set(host.directory_stats)
    host.archive_members = {SPOOL: (BINARY,)}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: one Ubuntu target, RedHat and Alpine hosts to skip.

    The role variables ride in the entries' ``roles`` mapping under
    ``"packer"``, bound by :func:`~reemote.rolevars.resolve_vars`. Only the
    Ubuntu entry is a target (deviation D1), but the off-target entries carry the
    mapping too, so a test proves the guard -- not a missing variable -- is what
    keeps them silent.
    """
    packer_vars: dict[str, Any] = dict(overrides)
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
            "roles": {"packer": packer_vars},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "group": "centos",
            "roles": {"packer": packer_vars},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
            "group": "alpine",
        },
    ]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeding the target."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(PackerVars, "packer", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the run.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = packer(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> set[str]:
    """Every log entry name of one pass on *host*."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The single *host* log entry called *name*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record for the shape assertion.

    This role yields no barrier at all, so the shape list must be empty; the
    classifier exists so a speculatively-added ``fact``/``checkpoint``/``act``/
    ``control`` barrier shows up as a distinct label and breaks the shape test
    rather than hiding (§18.12).
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def barrier_shape(report: Any, host: str = "ubuntu") -> list[tuple]:
    """The ordered ``(wave, kind)`` barrier list *host* parked on."""
    return [
        (record.wave, _kind(record.barrier))
        for record in host_records(report, host)
        if record.barrier is not None
    ]


def request_waves(report: Any, host: str = "ubuntu") -> set[int]:
    """The wave numbers that carried at least one applied *host* request."""
    return {
        record.wave for record in host_records(report, host) if record.log is not None
    }


def planned_waves(report: Any, host: str = "ubuntu") -> set[int]:
    """The wave numbers that carried at least one planned *host* request.

    Dry mode plans but never applies, so ``log`` is ``None`` while ``planned``
    is set -- the dry-run analogue of :func:`request_waves`.
    """
    return {
        record.wave
        for record in host_records(report, host)
        if record.planned is not None
    }


def request_for(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The planned ``OperationRequest`` called *name* (meta + kwargs live)."""
    record = next(
        record
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request


# --- the stream shape (the barrier-free falsifier) ----------------------------


async def test_stream_is_barrier_free_and_one_request_wave(canned_fetch):
    """The shape claim: no barrier at all, the whole role in wave 0.

    Nothing between the two tasks reads remote state, so there is no
    ``fact``/``act``/``checkpoint``/``control`` record; a converged host re-runs
    the identical single wave rather than dropping out of it, because the
    ``creates`` read lives inside the operation.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barrier_shape(report) == []
    assert request_waves(report) == {0}
    assert entry_names(report) == {UNZIP_NAME, UNARCH_NAME}

    second = await run_role(inventory, hosts)
    assert barrier_shape(second) == []
    assert request_waves(second) == {0}
    assert entry_names(second) == {UNZIP_NAME, UNARCH_NAME}


async def test_only_the_ubuntu_family_is_a_target():
    """Deviation D1's declaration: Ubuntu, and nothing upstream never claimed."""
    assert TARGET_FAMILIES == ("Ubuntu",)


# --- the first pass really installs packer ------------------------------------


async def test_first_pass_installs_unzip_and_packer(canned_fetch):
    """Both tasks ran: the apt prerequisite, then the extraction into the bin dir."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The zip was fetched control-side exactly once (deviation D4).
    assert canned_fetch == [URL]

    # ``unzip`` is installed unpinned, and the index refresh the molecule pre_task
    # did ran with it (deviation D2).
    assert host.apt_packages[UNZIP_PACKAGE] == [""]
    assert host.apt_update_stamp is not None

    # The archive member landed in the role's ``dest``, named by ``creates``.
    assert BIN in host.existing_files
    assert BIN in host.file_stats

    assert [e.name for e in changed_entries(report)] == [UNZIP_NAME, UNARCH_NAME]


async def test_spool_is_removed_after_the_extraction(canned_fetch):
    """The control-side spool is cleaned up, leaving only the extracted binary."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert SPOOL not in host.remote_files
    assert SPOOL not in host.existing_files
    assert BIN in host.existing_files


async def test_requests_are_privileged_and_carry_the_roles_arguments(canned_fetch):
    """Deviations D5/D6: both requests elevate; no ``mode`` rides the unarchive."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for name in (UNZIP_NAME, UNARCH_NAME):
        # ``op(sudo=True)`` normalizes onto the request as the Privilege enum.
        assert request_for(report, name).sudo is Privilege.ON, name

    packages = request_for(report, UNZIP_NAME).kwargs
    assert packages["packages"] == (UNZIP_PACKAGE,)
    assert packages["update"] is True
    assert packages["cache_valid_time"] == APT_CACHE_VALID_TIME

    unarchive = request_for(report, UNARCH_NAME).kwargs
    assert unarchive["src"] == URL
    assert unarchive["dest"] == BIN_PATH
    assert unarchive["creates"] == BIN
    # Deviation D5: the task's ``mode: 0755`` is deliberately not passed --
    # ``files.unarchive`` would render it as ``chmod -R 755 /usr/local/bin``.
    assert "mode" not in unarchive


# --- the second pass is a no-op ------------------------------------------------


async def test_second_pass_changes_nothing(canned_fetch):
    """The migration's idempotence claim: the ``creates`` gate stops everything."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The zip is not fetched a second time: ``creates`` short-circuits the
    # operation before its control-side read, so a converged host costs two
    # no-op log lines and zero commands.
    assert canned_fetch == [URL]
    assert entry_named(second, UNARCH_NAME).changed is False


async def test_an_installed_binary_skips_the_download(canned_fetch):
    """A host that already has ``<bin_path>/packer`` fetches nothing at all."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.existing_files.add(BIN)
    host.file_stats[BIN] = {"mode": 755, "user": "root", "group": "root"}

    report = await run_role(inventory, hosts)
    assert canned_fetch == []
    assert entry_named(report, UNARCH_NAME).changed is False
    assert "archive already extracted" in entry_named(report, UNARCH_NAME).reason
    # The apt half is independent of the gate, and still converges.
    assert host.apt_packages[UNZIP_PACKAGE] == [""]


async def test_raising_the_version_does_not_upgrade(canned_fetch):
    """Deviation D7, asserted: the role's own ``creates`` semantics, kept.

    The binary is present from the first pass, so the second pass -- asking for
    a newer release -- neither fetches the new zip nor extracts it. Removing
    ``<bin_path>/packer`` is what re-runs the install, exactly as the upstream
    role behaved.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    assert canned_fetch == [URL]

    newer = packer_url("1.16.3", ARCH)
    inventory[0]["roles"]["packer"]["version"] = "1.16.3"
    hosts["ubuntu"].archive_members[files_module._unarchive_spool_path(newer)] = (BINARY,)

    report = await run_role(inventory, hosts)
    assert canned_fetch == [URL]  # the newer URL was never fetched
    assert entry_named(report, UNARCH_NAME).changed is False

    # And the documented remedy works: drop the binary, re-run, get the release.
    hosts["ubuntu"].existing_files.discard(BIN)
    hosts["ubuntu"].file_stats.pop(BIN)
    second = await run_role(inventory, hosts)
    assert canned_fetch == [URL, newer]
    assert entry_named(second, UNARCH_NAME).changed


# --- the variables -------------------------------------------------------------


async def test_arch_override_changes_the_url(canned_fetch):
    """``packer_arch`` feeds the URL's architecture half, HashiCorp's spelling."""
    inventory = make_inventory(arch="arm64")
    hosts = make_hosts(inventory)
    url = packer_url(DEFAULT_VERSION, "arm64")
    spool = files_module._unarchive_spool_path(url)
    hosts["ubuntu"].archive_members = {spool: (BINARY,)}

    report = await run_role(inventory, hosts)
    assert canned_fetch == [url]
    assert request_for(report, UNARCH_NAME).kwargs["src"] == url
    assert BIN in hosts["ubuntu"].existing_files

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_bin_path_override_moves_the_target(canned_fetch):
    """``packer_bin_path`` moves both the extraction ``dest`` and ``creates``."""
    inventory = make_inventory(bin_path="/opt/packer/bin/")
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.directory_stats["/opt/packer"] = {"mode": 755, "user": "root", "group": "root"}
    host.existing_files.add("/opt/packer")

    report = await run_role(inventory, hosts)
    unarchive = request_for(report, UNARCH_NAME).kwargs
    assert unarchive["dest"] == "/opt/packer/bin"
    assert unarchive["creates"] == "/opt/packer/bin/packer"
    # The trailing slash is normalized away, and the missing final directory is
    # created by the operation's own ``mkdir -p``.
    assert "/opt/packer/bin/packer" in host.existing_files
    assert host.directory_stats["/opt/packer/bin"]["mode"] == 755
    assert BIN_PATH + "/" not in host.directory_stats
    assert BIN not in host.existing_files

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_missing_bin_directory_is_created(canned_fetch):
    """``files.unarchive`` creates an absent ``dest`` rather than refusing it."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.directory_stats.pop(BIN_PATH)
    host.existing_files.discard(BIN_PATH)

    await run_role(inventory, hosts)
    assert host.directory_stats[BIN_PATH]["mode"] == 755
    assert BIN in host.existing_files


async def test_bin_directory_held_by_a_file_refuses(canned_fetch):
    """A ``dest`` that is not a directory raises, in every phase."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    # ``directory_stats[dest] = False`` is the seam that makes the ``Directory``
    # fact answer "a non-directory holds this path".
    host.directory_stats[BIN_PATH] = False

    with pytest.raises(ValueError, match="is not a directory"):
        await run_role(inventory, hosts)
    assert canned_fetch == [URL]  # the fetch precedes the dest read; nothing wrote
    assert BIN not in host.existing_files


# --- the off-target hosts -------------------------------------------------------


async def test_redhat_host_is_never_touched(canned_fetch):
    """Deviation D1's parity call: upstream removed RHEL, so web1 stays silent.

    The declared RedHat host carries the same role mapping as the target, so this
    proves the guard: no request, no record, no log line, no fetch.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    assert host_records(report, "web1") == []
    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert canned_fetch == [URL]
    assert skipped.remote_files == {}
    assert skipped.directory_stats == {}
    assert UNZIP_PACKAGE not in skipped.apt_packages


async def test_alpine_host_is_never_touched(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["db1"]

    assert host_records(report, "db1") == []
    assert not any(entry.host == "db1" for entry in report.merged().log)
    assert skipped.remote_files == {}
    assert skipped.directory_stats == {}


# --- the dry preview ------------------------------------------------------------


async def test_dry_preview_plans_the_whole_wave(canned_fetch):
    """No barrier to park on, so ``dry=True`` plans both requests and writes nothing.

    The control-side fetch fires in the preview -- the operation needs the bytes
    to plan the spool -- while no command is applied, so the host keeps its
    pre-state exactly (the nodejs/helm precedent).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    before_dirs = dict(host.directory_stats)

    report = await run_role(inventory, hosts, dry=True)
    assert barrier_shape(report) == []
    assert planned_waves(report) == {0}
    assert request_waves(report) == set()
    assert changed_entries(report) == []
    assert canned_fetch == [URL]

    assert host.apt_packages == {}
    assert host.apt_update_stamp is None
    assert host.remote_files == {}
    assert host.directory_stats == before_dirs
    assert BIN not in host.existing_files


# --- the pure helpers -----------------------------------------------------------


def test_packer_url_is_the_roles_formula():
    assert packer_url("1.0.0", "amd64") == (
        "https://releases.hashicorp.com/packer/1.0.0/packer_1.0.0_linux_amd64.zip"
    )
    assert packer_url("1.16.3", "arm64") == (
        "https://releases.hashicorp.com/packer/1.16.3/packer_1.16.3_linux_arm64.zip"
    )


def test_binary_path_joins_the_member_name():
    assert binary_path("/usr/local/bin") == "/usr/local/bin/packer"
    assert binary_path("/opt/packer") == "/opt/packer/packer"


# --- variable validation --------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"version": ""}, "non-empty"),
        ({"version": "  "}, "non-empty"),
        ({"version": "1.0/2"}, "plain"),
        ({"version": "../etc"}, "plain"),
        ({"arch": ""}, "non-empty"),
        ({"arch": "amd64/"}, "plain"),
        ({"bin_path": "usr/local/bin"}, "absolute"),
        ({"bin_path": ""}, "non-empty"),
        ({"unknown_knob": True}, "unknown_knob"),
    ],
)
def test_vars_reject_invalid_values(kwargs: dict[str, Any], match: str):
    # pydantic's ValidationError is a ValueError; so is every validator raise.
    with pytest.raises(ValueError, match=match):
        PackerVars(**kwargs)


def test_vars_defaults_and_normalization():
    hv = PackerVars()
    assert (hv.version, hv.arch, hv.bin_path) == ("1.0.0", "amd64", "/usr/local/bin")
    assert PackerVars(version=" 1.16.3 ").version == "1.16.3"
    assert PackerVars(bin_path="/opt/bin/").bin_path == "/opt/bin"
