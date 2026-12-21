# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``go`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
go``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, go(v), host_factory=...)``. The factory is plain
(non-``async``) and the whole stream answers offline: the only control-side
fetch is the tarball inside ``files.download_url``, so the ``canned_fetch``
seam -- patching ``files._fetch_url_bytes`` -- is the one stub the role needs.

Two simulation seams are bridged explicitly, both through the ``settle``
precedent of re-deriving an answer from the simulated filesystem before every
pass:

* the ``go version`` probe (the role's ``act(Shell)`` gate) is (re)seeded from
  whether ``/usr/local/go/bin/go`` exists, so the *first* pass sees the
  missing-binary answer (exit 127, empty stdout -- the ``ignore_errors``
  reading) and a *second* pass sees the version the role just installed and
  skips the download half;
* the tarball's member listing rides ``archive_members``, keyed by the
  *staged remote path* rather than a ``/tmp`` spool, because the archive stays
  where ``files.download_url`` put it and ``files.unarchive`` extracts that path
  (deviation D4).

The load-bearing assertion is the migration's idempotence claim, which this
role carries in the probe rather than in an operation gate (deviation D6):
after a first pass that stages the tarball, extracts the tree and installs the
profile file, the second pass reports no change anywhere and fetches nothing
more -- and a host that reports a *different* version really is removed and
reinstalled, which no ``creates`` gate would have allowed.

The tree snapshots at the bottom are captured from a real ``SimulatedHost``
run, never hand-written; the two ``/tmp`` install spools are masked to
placeholders because ``files.install`` derives their names from the
destination, which :func:`_install_spool_path` recomputes here.
"""

import hashlib
import posixpath
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules.files import files as files_module
from reemote.modules.files.files import _install_spool_path
from reemote.roles import GoVars, go
from reemote.roles.go import (
    DEFAULT_CHECKSUM,
    DOWNLOAD_BASE,
    EXTRACT_DEST,
    GO_BINARY,
    GO_ROOT,
    PROBE_COMMAND,
    PROFILE_CONTENT,
    PROFILE_PATH,
    TARGET_FAMILIES,
    GoPlan,
    archive_name,
    go_tarball,
    resolve_download_url,
    resolve_go,
)
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

VERSION = "1.17.3"
BUMP = "1.18.0"
STALE = "1.16.5"
ARCH = "amd64"
TARBALL = go_tarball(VERSION, "linux", ARCH)
URL = f"{DOWNLOAD_BASE}/{TARBALL}"
STAGED = f"/usr/local/src/{TARBALL}"

#: A gzip-magic body that is never valid UTF-8: ``files.download_url`` therefore
#: installs it through ``files.install``'s binary path, as it does the real
#: tarball, and the simulation only ever reads ``archive_members``.
FAKE_TARBALL = b"\x1f\x8b GOFAKE tarball bytes \x00" * 4

#: The digest the canned bytes really carry, so the role's default-shaped
#: ``sha256:`` pin verifies against the stub (each test overrides it).
CHECKSUM = hashlib.sha256(FAKE_TARBALL).hexdigest()

#: The archive's member listing: Google's tarball is rooted at ``go/``, which is
#: what makes ``/usr/local/go`` the tree the probe runs and the removal targets.
MEMBERS = (
    "go/",
    "go/VERSION",
    "go/bin/",
    "go/bin/go",
    "go/bin/gofmt",
    "go/pkg/",
    "go/src/",
)

#: The record a host with no toolchain answers: exit 127 and an empty banner,
#: which is data for the body, never an exception (deviation D2).
PROBE_ABSENT = {
    "exit_status": 127,
    "stdout": "",
    "stderr": "bash: line 1: /usr/local/go/bin/go: No such file or directory",
}

#: The request names, verbatim from ``tasks/main.yml`` (including upstream's
#: doubled ``to to``), so a renamed request fails here rather than in a diff.
PROBE_NAME = "Check if Go is already installed."
REMOVE_NAME = "Remove current installation."
DOWNLOAD_NAME = "Download Go."
EXTRACT_NAME = "Extract Go."
PROFILE_NAME = "Add Go to to system-wide $PATH."


# --- fixtures and rig --------------------------------------------------------


@pytest.fixture
def canned_fetch(monkeypatch):
    """Replace the control-side tarball fetch with a canned-bytes stub.

    ``files.download_url`` resolves ``_fetch_url_bytes`` as a module global through
    ``_fetch_url_verified``, so patching the module attribute redirects the
    fetch and keeps the deploy network-free. The returned list records the URLs
    fetched, in order, which is how the probe gate is asserted: a converged
    pass must add nothing to it.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return FAKE_TARBALL

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def entry(name: str, family: str, address: str, **role_vars: Any) -> dict[str, Any]:
    """One inventory entry, carrying the canned tarball's digest by default.

    The role variables ride the entry's ``go`` mapping under the model's bare
    field names, so :func:`resolve_vars` binds them the way an operator's
    inventory would; each keyword overrides one of them.
    """
    variables: dict[str, Any] = {"checksum": CHECKSUM}
    variables.update(role_vars)
    return {
        "host": name,
        "family": family,
        "connection": {
            "address": address,
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"go": variables},
    }


def make_inventory(
    *,
    name: str = "ubuntu",
    family: str = "Ubuntu",
    address: str = "192.0.2.10",
    **role_vars: Any,
) -> list[dict[str, Any]]:
    """A target host plus an Alpine host the role must never touch.

    ``meta/main.yml`` declares Fedora, Amazon, Debian and Ubuntu and no Alpine
    at all, so the second entry is the family guard's witness (deviation D1):
    it is present in every inventory and must produce no request, no barrier and
    no log line, which also keeps the pinned trees single-host.
    """
    return [
        entry(name, family, address, **role_vars),
        entry("alpine1", "Alpine", "192.0.2.90"),
    ]


def plan_for(inv_entry: dict[str, Any]) -> GoPlan:
    """The role's own plan for one entry, built the way the body builds it.

    Seeding the archive listing from ``resolve_go`` rather than a literal path
    keeps the test honest when the staged path is a derived default: an
    override of ``download_dest`` or ``download_url`` reseeds the right key.
    """
    return resolve_go(GoVars.model_validate(inv_entry["roles"]["go"]))


def set_probe(host: SimulatedHost, version: str | None) -> None:
    """Seed the ``go version`` answer for one host.

    ``None`` is the no-toolchain record (exit 127, empty stdout), which the
    role reads as "install it"; a version renders Go's own banner.
    """
    if version is None:
        host.shell_results[PROBE_COMMAND] = dict(PROBE_ABSENT)
    else:
        host.shell_results[PROBE_COMMAND] = {
            "exit_status": 0,
            "stdout": f"go version go{version} linux/{ARCH}\n",
            "stderr": "",
        }


def sync_probe(host: SimulatedHost, version: str) -> None:
    """Re-derive the probe answer from the simulated tree before a pass.

    The bridge the ``settle`` convention performs for ``find``: while the binary is
    absent the probe reports the missing command, and once the extraction has
    landed it reports ``version`` -- the release the role installed, never a
    remembered fact (which is why a rerun converges and a bump does not).
    """
    set_probe(host, version if GO_BINARY in host.existing_files else None)


def seed(host: SimulatedHost, plan: GoPlan) -> None:
    """Pre-state: a stock machine with no toolchain, no staged tarball.

    ``/usr/local`` and the staging parent ``/usr/local/src`` exist (both are
    distro directories, and the extraction targets the first), as does
    ``/etc/profile.d`` -- the file's own ``mkdir -p`` is not what is being
    tested. ``/usr/local/go`` deliberately does not exist yet.
    """
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {
        EXTRACT_DEST: {"mode": 755, "user": "root", "group": "root"},
        "/usr/local/src": {"mode": 755, "user": "root", "group": "root"},
        "/etc/profile.d": {"mode": 755, "user": "root", "group": "root"},
    }
    host.existing_files |= set(host.directory_stats)
    host.archive_members = {plan.staged: MEMBERS}
    set_probe(host, None)


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, targets seeded.

    Only an in-family entry is seeded, so the Alpine host keeps its stock empty
    stores and an accidental request on it shows up as untouched state.
    """
    hosts: dict[str, SimulatedHost] = {}
    for inv_entry in inventory:
        host = SimulatedHost.from_inventory(inv_entry)
        if inv_entry["family"] in TARGET_FAMILIES:
            seed(host, plan_for(inv_entry))
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    installed: str | None = None,
) -> Any:
    """Resolve variables, re-bridge the probe seam, and run one wave pass.

    ``installed`` pins the banner a *present* Go reports, for the scenarios
    where the host holds a release other than the one the role wants (a stale
    install, a version bump); left as ``None``, the banner is re-derived from
    the tree plus the resolved version, which is what makes a rerun converge.
    """
    v = resolve_vars(GoVars, "go", inventory)

    def factory(inv_entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[inv_entry["host"]]

    for host in hosts.values():
        if host.family in TARGET_FAMILIES:
            version = installed if installed is not None else v.for_host(host).version
            sync_probe(host, version)

    deploy = go(v)  # a plain factory: called, not awaited
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> set[str]:
    """Every log entry name for one host."""
    return {e.name for e in report.merged().log if e.host == host}


def changed_names(report: Any) -> list[str]:
    """The changed request names, in stream order."""
    return [entry.name for entry in changed_entries(report)]


# --- the first pass really installs the toolchain -------------------------------


async def test_first_pass_downloads_extracts_and_configures(canned_fetch):
    """The whole stream: probe barrier, staged tarball, extraction, profile file."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The tarball is fetched control-side exactly once, at the derived URL.
    assert canned_fetch == [URL]

    # The three requests, in the role's own order, all changed.
    assert changed_names(report) == [DOWNLOAD_NAME, EXTRACT_NAME, PROFILE_NAME]

    # The tree landed where the tarball says it must: /usr/local/go/bin/go.
    assert GO_ROOT in host.directory_stats
    assert GO_BINARY in host.existing_files
    assert f"{GO_ROOT}/bin/gofmt" in host.existing_files

    # The profile file holds upstream's line and nothing else (deviation D7).
    assert host.remote_files[PROFILE_PATH] == PROFILE_CONTENT.encode()
    assert host.file_stats[PROFILE_PATH]["mode"] == 644
    assert host.file_stats[PROFILE_PATH]["user"] == "root"


async def test_tarball_stays_under_download_dest(canned_fetch):
    """Deviation D4: the two requests keep the role's own staging semantics.

    A collapsed URL-sourced ``files.unarchive`` would clean its ``/tmp`` spool
    away; ``go_download_dest`` exists to name where the archive is kept, and the
    archive really is still there afterwards, exactly as on a role-run host.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert STAGED in host.existing_files
    assert host.remote_files[STAGED] == FAKE_TARBALL
    assert sorted(host.remote_files) == [PROFILE_PATH, STAGED]


async def test_probe_runs_once_per_pass_and_never_elevates(canned_fetch):
    """The action shell is the verbatim ``command`` text, run as the login user."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.ran_shells == [PROBE_COMMAND, PROBE_COMMAND]


# --- the second pass is a no-op --------------------------------------------------


async def test_second_pass_changes_nothing_and_fetches_nothing(canned_fetch):
    """Deviation D6's other half: the probe, not a ``creates`` gate, idempotents.

    The converged stream is one barrier plus the profile request -- the role's
    only unconditional task -- and that request's own content comparison is what
    reports no change.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually install something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert canned_fetch == [URL], "a converged host downloads nothing"
    assert entry_names(second) == {PROFILE_NAME}


# --- a stale or bumped version really is reinstalled ------------------------------


def plant_go(host: SimulatedHost, version: str) -> None:
    """Pretend a release is already installed: the tree, and its banner.

    ``version`` is recorded only in the probe answer, since the simulation
    parses no real binary -- the tree says "a Go exists", the banner says which.
    """
    host.directory_stats[GO_ROOT] = {"mode": 755, "user": "root", "group": "root"}
    host.existing_files.add(GO_ROOT)
    host.create_file(GO_BINARY)
    set_probe(host, version)


async def test_stale_version_is_removed_then_replaced(canned_fetch):
    """Task 2's ``when``: a *different* installed Go is removed, not overwritten."""
    inventory = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    hosts = make_hosts(inventory)
    plant_go(hosts["rocky"], STALE)

    report = await run_role(inventory, hosts, installed=STALE)
    assert changed_names(report) == [
        REMOVE_NAME,
        DOWNLOAD_NAME,
        EXTRACT_NAME,
        PROFILE_NAME,
    ]


async def test_stale_host_converges_on_the_next_pass(canned_fetch):
    """The removal is not a permanent change: the pass after it is a no-op."""
    inventory = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    hosts = make_hosts(inventory)
    plant_go(hosts["rocky"], STALE)

    await run_role(inventory, hosts, installed=STALE)
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert canned_fetch == [URL]


async def test_version_bump_reinstalls_the_toolchain(canned_fetch):
    """Deviation D6, asserted directly: no ``creates``, so a bump does install."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    assert GO_BINARY in host.existing_files

    bumped = make_inventory(version=BUMP)
    plan = resolve_go(GoVars(version=BUMP, checksum=CHECKSUM))
    assert plan.staged != STAGED, "the bump must name a different archive"
    host.archive_members[plan.staged] = MEMBERS

    report = await run_role(bumped, hosts, installed=VERSION)
    assert changed_names(report) == [REMOVE_NAME, DOWNLOAD_NAME, EXTRACT_NAME]
    assert canned_fetch == [URL, plan.url]

    # And the bumped host is now itself converged.
    again = await run_role(bumped, hosts)
    assert changed_entries(again) == []


# --- the probe gate's exact reading -----------------------------------------------


async def test_substring_match_skips_the_install(canned_fetch):
    """Upstream's own ``version not in go_version.stdout`` test, kept verbatim.

    ``1.17`` is a substring of the ``go1.17.3`` banner, so a point release
    satisfies a minor-version request -- Ansible's behaviour, reproduced rather
    than tightened into an exact comparison.
    """
    inventory = make_inventory(version="1.17")
    hosts = make_hosts(inventory)
    plant_go(hosts["ubuntu"], VERSION)
    report = await run_role(inventory, hosts, installed=VERSION)

    assert canned_fetch == []
    assert entry_names(report) == {PROFILE_NAME}


async def test_preinstalled_matching_version_downloads_nothing(canned_fetch):
    """A host that already has the wanted release: only the profile file changes."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    plant_go(hosts["ubuntu"], VERSION)

    report = await run_role(inventory, hosts)
    assert canned_fetch == []
    assert changed_names(report) == [PROFILE_NAME]


async def test_staged_tarball_skips_the_write_but_not_the_extract(canned_fetch):
    """The two requests stay independent: a matching archive still extracts.

    ``files.download_url`` converges on the remote sha1, so the spool-and-install
    pair is skipped, while ``files.unarchive`` has no gate of its own (D6) and
    runs ``tar`` again -- exactly the pair of tasks the role sequences.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.remote_files[STAGED] = FAKE_TARBALL
    host.create_file(STAGED)
    host.file_stats[STAGED] = {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(FAKE_TARBALL),
    }

    report = await run_role(inventory, hosts)
    assert DOWNLOAD_NAME not in changed_names(report)
    assert EXTRACT_NAME in changed_names(report)


# --- the variables an operator can set ---------------------------------------------


async def test_download_dest_override_relocates_the_archive(canned_fetch):
    """``go_download_dest`` keeps its meaning because the pair stays split (D4)."""
    inventory = make_inventory(download_dest="/opt/gocache")
    hosts = make_hosts(inventory)
    plan = plan_for(inventory[0])
    assert plan.staged == "/opt/gocache/" + TARBALL

    report = await run_role(inventory, hosts)
    assert hosts["ubuntu"].remote_files["/opt/gocache/" + TARBALL] == FAKE_TARBALL
    assert plan.staged in report.tree(show_commands=True)


async def test_download_url_override_replaces_the_formula(canned_fetch):
    """The mirrored-archives knob: the URL wins, and the archive name follows it."""
    mirrored = "https://mirror.example.com/go/go1.17.3.linux-amd64.tar.gz"
    inventory = make_inventory(download_url=mirrored)
    hosts = make_hosts(inventory)

    await run_role(inventory, hosts)
    assert canned_fetch == [mirrored]
    assert hosts["ubuntu"].remote_files[f"/usr/local/src/{TARBALL}"] == FAKE_TARBALL
    assert GO_BINARY in hosts["ubuntu"].existing_files


async def test_null_checksum_drops_the_pin(canned_fetch):
    """``checksum: null`` fetches unverified -- the only way to name a new build."""
    inventory = make_inventory(checksum=None)
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)
    assert changed_names(report) == [DOWNLOAD_NAME, EXTRACT_NAME, PROFILE_NAME]
    assert "sha256" not in report.tree(show_commands=True)


async def test_checksum_mismatch_aborts_before_writing_anything(canned_fetch):
    """The pinned digest is enforced control-side: no partial state lands."""
    inventory = make_inventory(checksum="0" * 64)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    with pytest.raises(ValueError, match="checksum mismatch"):
        await run_role(inventory, hosts)

    assert host.remote_files == {}
    assert GO_BINARY not in host.existing_files
    assert PROFILE_PATH not in host.existing_files


# --- the family guard (deviation D1) -------------------------------------------------


async def test_alpine_host_is_never_touched(canned_fetch):
    """Off-target hosts return before the first yield: no request, no barrier."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["alpine1"]
    assert skipped.remote_files == {}
    assert skipped.existing_files == set()
    assert skipped.ran_shells == []
    assert not any(entry.host == "alpine1" for entry in report.merged().log)
    # Not even the tarball was fetched for it: one fetch, one target.
    assert canned_fetch == [URL]


async def test_redhat_stream_is_identical_to_ubuntus(canned_fetch):
    """No ``vars/<OS>.yml``, no ``ansible_os_family``, no package manager (D1)."""
    ubuntu_inv = make_inventory()
    ubuntu_hosts = make_hosts(ubuntu_inv)
    ubuntu_report = await run_role(ubuntu_inv, ubuntu_hosts)

    rocky_inv = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    rocky_hosts = make_hosts(rocky_inv)
    rocky_report = await run_role(rocky_inv, rocky_hosts)

    def neutralize(report: Any, name: str) -> list[str]:
        return [line.replace(f"{name}:", "target:") for line in report.tree(show_commands=True).splitlines()]

    assert neutralize(ubuntu_report, "ubuntu") == neutralize(rocky_report, "rocky")


async def test_no_package_manager_command_runs(canned_fetch):
    """The toolchain *is* the tarball: the role installs no package (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    tree = report.tree(show_commands=True)
    for verb in ("apt", "dnf", "yum", "apk"):
        assert verb not in tree


# --- tree snapshots (captured from a real run, never hand-written) -------------------

# ``files.install`` derives its spool directory from the destination's sha1, so both
# spool paths are stable per dest; they are recomputed here rather than frozen as
# literal hashes that would silently drift with the operation.
_TB_SPOOL = _install_spool_path(STAGED)
_TB_DIR = posixpath.dirname(_TB_SPOOL)
_PF_SPOOL = _install_spool_path(PROFILE_PATH)
_PF_DIR = posixpath.dirname(_PF_SPOOL)


def _spools(tree: str) -> str:
    """Substitute the two deterministic install-spool paths into a captured tree."""
    return (
        tree.replace("@@TB_SPOOL@@", _TB_SPOOL)
        .replace("@@TB_DIR@@", _TB_DIR)
        .replace("@@PF_SPOOL@@", _PF_SPOOL)
        .replace("@@PF_DIR@@", _PF_DIR)
    )


_UBUNTU_DRY_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → unknown until run"""

_UBUNTU_FRESH_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 127, 'stdout': '', 'stderr': 'bash: line 1: /usr/local/go/bin/go: No such file or directory'}
  wave 1
    ubuntu: Download Go.             [changed: content /usr/local/src/go1.17.3.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> @@TB_SPOOL@@
        $ sudo sh -c 'mkdir -p /usr/local/src && cp @@TB_SPOOL@@ /usr/local/src/go1.17.3.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.17.3.linux-amd64.tar.gz && rm -rf @@TB_DIR@@'
    ubuntu: Extract Go.              [changed: will extract /usr/local/src/go1.17.3.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.17.3.linux-amd64.tar.gz -C /usr/local
    ubuntu: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> @@PF_SPOOL@@
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp @@PF_SPOOL@@ /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf @@PF_DIR@@'"""

_UBUNTU_RERUN_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 0, 'stdout': 'go version go1.17.3 linux/amd64\\n', 'stderr': ''}
  wave 1
    ubuntu: Add Go to to system-wide $PATH. [no change: content already up to date (/etc/profile.d/go-path.sh)]"""

_ROCKY_FRESH_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 127, 'stdout': '', 'stderr': 'bash: line 1: /usr/local/go/bin/go: No such file or directory'}
  wave 1
    rocky: Download Go.             [changed: content /usr/local/src/go1.17.3.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> @@TB_SPOOL@@
        $ sudo sh -c 'mkdir -p /usr/local/src && cp @@TB_SPOOL@@ /usr/local/src/go1.17.3.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.17.3.linux-amd64.tar.gz && rm -rf @@TB_DIR@@'
    rocky: Extract Go.              [changed: will extract /usr/local/src/go1.17.3.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.17.3.linux-amd64.tar.gz -C /usr/local
    rocky: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> @@PF_SPOOL@@
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp @@PF_SPOOL@@ /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf @@PF_DIR@@'"""

_STALE_FRESH_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 0, 'stdout': 'go version go1.16.5 linux/amd64\\n', 'stderr': ''}
  wave 1
    rocky: Remove current installation. [changed: /usr/local/go present, will remove]
        $ sudo rm -rf /usr/local/go
    rocky: Download Go.             [changed: content /usr/local/src/go1.17.3.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> @@TB_SPOOL@@
        $ sudo sh -c 'mkdir -p /usr/local/src && cp @@TB_SPOOL@@ /usr/local/src/go1.17.3.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.17.3.linux-amd64.tar.gz && rm -rf @@TB_DIR@@'
    rocky: Extract Go.              [changed: will extract /usr/local/src/go1.17.3.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.17.3.linux-amd64.tar.gz -C /usr/local
    rocky: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> @@PF_SPOOL@@
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp @@PF_SPOOL@@ /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf @@PF_DIR@@'"""

_STALE_RERUN_RAW = """\
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 0, 'stdout': 'go version go1.17.3 linux/amd64\\n', 'stderr': ''}
  wave 1
    rocky: Add Go to to system-wide $PATH. [no change: content already up to date (/etc/profile.d/go-path.sh)]"""

DRY_TREE = _spools(_UBUNTU_DRY_RAW)
FRESH_TREE = _spools(_UBUNTU_FRESH_RAW)
RERUN_TREE = _spools(_UBUNTU_RERUN_RAW)
REDHAT_FRESH_TREE = _spools(_ROCKY_FRESH_RAW)
STALE_FRESH_TREE = _spools(_STALE_FRESH_RAW)
STALE_RERUN_TREE = _spools(_STALE_RERUN_RAW)


async def test_dry_tree_snapshot(canned_fetch):
    """The one-wave preview parks on the probe: nothing after it is knowable.

    The dry pass also fetches the tarball once -- ``files.download_url`` materializes
    control-side to plan -- but writes nothing, which the state assertions of
    :func:`test_dry_pass_writes_nothing` pin.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == DRY_TREE


async def test_dry_pass_writes_nothing(canned_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts, dry=True)
    host = hosts["ubuntu"]

    assert host.remote_files == {}
    assert GO_ROOT not in host.directory_stats
    assert host.ran_shells == []


async def test_fresh_tree_snapshot(canned_fetch):
    """The whole two-wave Ubuntu stream, exactly as ``report.tree()`` prints it."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.tree(show_commands=True) == FRESH_TREE


async def test_converged_tree_snapshot(canned_fetch):
    """The rerun: the probe answers the wanted version, only the profile remains.

    The download and extract lines are *absent* -- that is the idempotence claim
    in the report's own rendering, and there is no handler wave to skip because
    the role ships no handlers at all.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)

    assert second.tree(show_commands=True) == RERUN_TREE


async def test_redhat_fresh_tree_snapshot(canned_fetch):
    """The RedHat arm, captured separately and pinned to prove it needs no branch."""
    inventory = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.tree(show_commands=True) == REDHAT_FRESH_TREE


async def test_stale_fresh_tree_snapshot(canned_fetch):
    """The removal leads wave 1, then the download pair follows in the same wave."""
    inventory = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    hosts = make_hosts(inventory)
    plant_go(hosts["rocky"], STALE)
    report = await run_role(inventory, hosts, installed=STALE)

    assert report.tree(show_commands=True) == STALE_FRESH_TREE


async def test_stale_rerun_tree_snapshot(canned_fetch):
    """After the reinstall the host converges on the same one-line stream."""
    inventory = make_inventory(name="rocky", family="RedHat", address="192.0.2.20")
    hosts = make_hosts(inventory)
    plant_go(hosts["rocky"], STALE)
    await run_role(inventory, hosts, installed=STALE)
    second = await run_role(inventory, hosts)

    assert second.tree(show_commands=True) == STALE_RERUN_TREE


# --- pure helpers ----------------------------------------------------------------


def test_tarball_formula_is_upstreams():
    assert go_tarball("1.17.3", "linux", "amd64") == "go1.17.3.linux-amd64.tar.gz"
    assert go_tarball("1.22.1", "linux", "arm64") == "go1.22.1.linux-arm64.tar.gz"


def test_archive_name_is_the_url_basename():
    assert archive_name(URL) == TARBALL
    assert archive_name("https://x.example.com/a/b/go.tar.gz?v=2") == "go.tar.gz"


def test_defaults_are_upstreams_verbatim():
    """Every ``defaults/main.yml`` value, and the URL its formula builds."""
    hv = GoVars()
    assert hv.version == "1.17.3"
    assert hv.platform == "linux"
    assert hv.arch == "amd64"
    assert hv.checksum == DEFAULT_CHECKSUM
    assert hv.download_dest == "/usr/local/src"
    assert hv.download_url is None
    assert resolve_download_url(hv) == URL


def test_resolve_download_url_prefers_the_override():
    mirrored = "https://mirror.example.com/go/go.tar.gz"
    hv = GoVars(version=BUMP, download_url=mirrored)
    assert resolve_download_url(hv) == mirrored
    # The override names the archive; the formula's name is not appended.
    assert resolve_go(hv).tarball == "go.tar.gz"
    assert resolve_go(hv).staged == "/usr/local/src/go.tar.gz"


def test_resolve_go_freezes_the_derived_paths():
    plan = resolve_go(GoVars(version=BUMP, platform="linux", arch="arm64"))
    assert plan.version == BUMP
    assert plan.url == f"{DOWNLOAD_BASE}/go{BUMP}.linux-arm64.tar.gz"
    assert plan.tarball == f"go{BUMP}.linux-arm64.tar.gz"
    assert plan.staged == f"/usr/local/src/go{BUMP}.linux-arm64.tar.gz"


def test_profile_content_is_one_unterminated_line():
    """Deviation D7: ``content: |-`` strips the newline, and so do we."""
    assert PROFILE_CONTENT == "export PATH=$PATH:/usr/local/go/bin"
    assert not PROFILE_CONTENT.endswith("\n")
    assert len(PROFILE_CONTENT.encode()) == 35


# --- variable validation ----------------------------------------------------------


def test_prefixed_checksum_normalizes():
    hv = GoVars(checksum=f"SHA256:{CHECKSUM.upper()}")
    assert hv.checksum == CHECKSUM


def test_download_dest_is_normalized():
    assert GoVars(download_dest="/opt/cache//").download_dest == "/opt/cache"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", ""),
        ("version", "1.17/3"),
        ("version", ".17.3"),
        ("platform", "  "),
        ("arch", "linux/amd64"),
        ("checksum", "not-a-digest"),
        ("checksum", "0" * 63),
        ("checksum", "z" * 64),
        ("download_dest", "usr/local/src"),
        ("download_url", "ftp://example.com/go.tar.gz"),
        ("download_url", "https://example.com/go.zip"),
    ],
)
def test_vars_reject_invalid_values(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        GoVars(**{field: value})


def test_vars_forbid_unknown_fields():
    """An Ansible-spelled variable is a typo, not a silently ignored key."""
    with pytest.raises(ValidationError):
        GoVars(go_version="1.17.3")
