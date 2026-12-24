# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``containerd`` role (§17.5, §18.11).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, containerd(v), host_factory=...)``. The factory is plain
(non-``async``) -- every read is a barrier inside the body -- so it is called,
not awaited.

The load-bearing assertion is the stream shape, read straight out of
``report.records``: ``fact(LinuxDistribution)``, then RedHat's two
``control(files.fetch_url)`` reads, then the setup and install requests closed by
the ``act(Shell)`` probe barrier, then the one ``files.install`` closed by
``checkpoint("configure done")``, then the restart handler -- four waves of
requests on a fresh Ubuntu host, five on RedHat, one fewer once converged. The
checkpoint has exactly one notifying name to read (:data:`NOTIFYING`), so the
cleanest proof of the ``notify`` wiring is the drifted run: break only
``config.toml`` and the handler is the only thing that fires.

Four simulation bridges are needed, and all are simulation limits, not library
bugs. The Ubuntu signing key is fetched over HTTPS by ``apt.sources_file``'s own
control-side step, so ``key_fetch`` patches **``apt._fetch_url_bytes``** with
canned bytes and records the URLs. The RedHat pair is read through
**``files._fetch_url_bytes``** -- the seam both ``files.fetch_url`` and
``files.download_url`` look up at call time -- which is also how the URL *order* and
a converged host's silence are observed. The probe command rides the action
seam: ``shell_results`` keyed by the exact elevated shell. And the simulated
``rpm --import`` records a keyid derived from the stream's hash rather than the
Docker CE key's, so :func:`bridge_rpm_key` restates the real short id between
passes -- the same trick the docker tests use for the ``docker`` group a real
postinst would have created.

The service runtime state (``services``/``enabled_services``) and the package
stores need no bridge: the simulation's systemctl and dnf/apt arms maintain them
across passes, which is what makes the second pass a no-op.
"""

from datetime import UTC, datetime

import pytest

import reemote.modules.apt.apt as apt_module
import reemote.modules.files.files as files_module
from reemote import CommandError, run_waves
from reemote.modules.server import LinuxDistribution
from reemote.roles import ContainerdVars, containerd
from reemote.roles.containerd import (
    CGROUP_OFF,
    CGROUP_ON,
    SELINUX_PACKAGE,
    TARGET_FAMILIES,
    YUM_REPOFILE,
    apply_cgroup_systemd,
    apply_nightly_enabled,
    containerd_plan,
    distribution_codename,
    distribution_segment,
    yum_segment,
)
from reemote.rolevars import resolve_vars
from reemote.stages import (
    ActionRequest,
    CheckpointRequest,
    ControlRequest,
    FactRequest,
)
from tests.simulated_host import SimulatedHost

# --- the artifacts the role manages ------------------------------------------

SOURCES_PATH = "/etc/apt/sources.list.d/docker.sources"
KEYRING_PATH = "/etc/apt/keyrings/docker.asc"
CONFIG_PATH = "/etc/containerd/config.toml"
PROBE_SHELL = "sudo containerd config default"

APT_KEY_URL = "https://download.docker.com/linux/ubuntu/gpg"
YUM_KEY_URL = "https://download.docker.com/linux/centos/gpg"
YUM_REPO_URL = "https://download.docker.com/linux/centos/docker-ce.repo"

KEY_BYTES = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nfake\n-----END PGP PUBLIC KEY BLOCK-----\n"

#: The short rpm key id of the Docker CE signing key, lower-cased the way rpm
#: stores it -- the entry :data:`reemote.roles.containerd.DOCKER_KEY_ID` gates
#: the import on, and what :func:`bridge_rpm_key` plants.
DOCKER_KEY = {
    "keyid": "621e9f35",
    "release": "20f74f95",
    "summary": "gpg(Docker Release (CE rpm))",
}

#: The deb822 body ``apt.sources_file`` writes for the role's task: ``Types:
#: deb``, the distribution-derived URI, the codename suite, the release channel
#: component and the keyring the URL ``signed_by`` installed.
EXPECTED_SOURCES = (
    "Types: deb\n"
    "URIs: https://download.docker.com/linux/ubuntu\n"
    "Suites: noble\n"
    "Components: stable\n"
    "Signed-By: /etc/apt/keyrings/docker.asc\n"
)

#: A Debian host mapped onto the ``"Ubuntu"`` selector keeps the *gathered*
#: distribution's lower-cased name in the URL (D1), exactly as upstream's
#: ``{{ ansible_facts.distribution | lower }}`` template did.
EXPECTED_SOURCES_DEBIAN = (
    "Types: deb\n"
    "URIs: https://download.docker.com/linux/debian\n"
    "Suites: trixie\n"
    "Components: stable\n"
    "Signed-By: /etc/apt/keyrings/docker.asc\n"
)

#: ``containerd config default`` on a 1.7 host, trimmed to the sections the role
#: touches. The nested ``[…runc.options]`` header and the 12-space
#: ``SystemdCgroup`` line are what the cgroup pair works on.
CONFIG_DEFAULT = """version = 2

root = '/var/lib/containerd'
state = '/run/containerd'

[plugins]

  [plugins."io.containerd.grpc.v1.cri"]
    sandbox_image = 'registry.k8s.io/pause:3.8'

    [plugins."io.containerd.grpc.v1.cri".containerd]
      default_runtime_name = 'runc'

      [plugins."io.containerd.grpc.v1.cri".containerd.runtimes]
        [plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runc]
          runtime_type = 'io.containerd.runc.v2'

          [plugins."io.containerd.grpc.v1.cri".containerd.runtimes.runc.options]
            Binary = ''
            CriuPath = 'criu'
            SystemdCgroup = false
"""

#: The file as the role leaves it with the default (closed) cgroup gate: the
#: probe's stdout verbatim, since no edit is requested.
CONFIG_WRITTEN = CONFIG_DEFAULT

#: ... and with ``containerd_config_cgroup_driver_systemd: true``: the true line
#: directly under the header (Ansible's ``insertafter``), the false line gone.
CONFIG_CGROUP = CONFIG_DEFAULT.replace(
    """            Binary = ''
            CriuPath = 'criu'
            SystemdCgroup = false
""",
    """            SystemdCgroup = true
            Binary = ''
            CriuPath = 'criu'
""",
)

#: The same probe on a containerd 2.x daemon -- captured verbatim (trimmed) from
#: the live demo host running containerd.io 2.4.2. The CRI plugin was renamed to
#: ``io.containerd.cri.v1.runtime`` and the dump now quotes plugin paths with
#: single quotes, so upstream's ``insertafter`` regex -- the 1.x
#: ``"io.containerd.grpc.v1.cri"`` header, double-quoted -- matches nothing.
#: ``lineinfile`` therefore appends, and this is the shape the role really writes
#: on a current host.
CONFIG_DEFAULT_V2 = """version = 4

root = '/var/lib/containerd'
state = '/run/containerd'
disabled_plugins = []

[plugins]
  [plugins.'io.containerd.cri.v1.runtime']
    enable_selinux = false

    [plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runc]
      runtime_type = 'io.containerd.runc.v2'

          [plugins.'io.containerd.cri.v1.runtime'.containerd.runtimes.runc.options]
            BinaryName = ''
            ShimCgroup = ''
            SystemdCgroup = false

[stream_processors]
  [stream_processors.'io.containerd.ocicrypt.decoder.v1.tar.gzip']
    path = 'ctd-decoder'
    env = ['OCICRYPT_KEYPROVIDER_CONFIG=/etc/containerd/ocicrypt/ocicrypt_keyprovider.conf']
"""

#: What the cgroup pair leaves on that file: the 12-space false line is removed
#: (its indentation is unchanged in 2.x), and the true line is appended at EOF.
CONFIG_CGROUP_V2 = CONFIG_DEFAULT_V2.replace(
    "            SystemdCgroup = false\n", ""
) + "            SystemdCgroup = true\n"

#: The ``docker-ce.repo`` text ``get_url`` fetches: nightly shipped enabled.
YUM_REPO_TEXT = """[docker-ce]
name=Docker CE Stable - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/stable
enabled=1
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg

[docker-ce-test]
name=Docker CE Test - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/test
enabled=0
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg

[docker-ce-nightly]
name=Docker CE Nightly - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/nightly
enabled=1
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg
"""

#: The repo file as the role leaves it: only the nightly section's line is
#: rewritten, in ``ini_file``'s spacing, every other line untouched (D5/D6).
REPO_MANAGED = """[docker-ce]
name=Docker CE Stable - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/stable
enabled=1
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg

[docker-ce-test]
name=Docker CE Test - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/test
enabled=0
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg

[docker-ce-nightly]
name=Docker CE Nightly - $basearch
baseurl=https://download.docker.com/linux/centos/9/$basearch/nightly
enabled = 0
gpgcheck=1
gpgkey=https://download.docker.com/linux/centos/gpg
"""

# --- the request names (the notification channel) ----------------------------

DEPS = "Ensure dependencies are installed."
REPO = "Add Docker repository."
PKG = "Ensure containerd is installed."
UNIT = "Ensure containerd is started and enabled at boot."
DIR = "Ensure containerd config directory exists."
PROBE = "Get defaults from containerd."
COPY = "Copy config.toml to /etc/containerd"
HANDLER = "Restart containerd (handler)"
KEY = "Add Docker GPG key."
SELINUX = "Ensure container-selinux is installed."

# --- the distributions the two arms are pinned on ----------------------------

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

DEBIAN_13 = {
    "name": "Debian",
    "family": "Debian",
    "major": "13",
    "minor": None,
    "release_meta": {
        "ID": "debian",
        "VERSION_ID": "13",
        "VERSION_CODENAME": "trixie",
    },
}

ROCKY_9 = {
    "name": "Rocky",
    "family": "RedHat",
    "major": 9,
    "minor": None,
    "release_meta": {},
}

FEDORA_42 = {
    "name": "Fedora",
    "family": "RedHat",
    "major": 42,
    "minor": None,
    "release_meta": {},
}


# --- fixtures ----------------------------------------------------------------

@pytest.fixture
def key_fetch(monkeypatch):
    """Make the Ubuntu ``signed_by`` URL fetch offline and observable.

    ``apt.sources_file`` fetches the ASCII-armored key control-side through the
    apt namespace's own ``_fetch_url_bytes`` seam (not ``files``'); this stands
    in for the network and records every URL asked for.
    """
    fetched: list[str] = []

    def fake(url: str) -> bytes:
        fetched.append(url)
        return KEY_BYTES

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake)
    return fetched


@pytest.fixture
def url_fetch(monkeypatch):
    """Make the RedHat control-side reads offline and observable.

    Both ``control(files.fetch_url)`` barriers look ``_fetch_url_bytes`` up on
    the files namespace at call time (the seam the repo_epel and docker tests
    patch), so one stub serves the armored key and the ``.repo`` text and
    records every URL -- the order is which read ran, the emptiness is silence.
    """
    fetched: list[str] = []

    def fake(url: str) -> bytes:
        fetched.append(url)
        if url == YUM_KEY_URL:
            return KEY_BYTES
        if url.endswith("/docker-ce.repo"):
            return YUM_REPO_TEXT.encode("utf-8")
        raise AssertionError(f"unexpected fetch URL: {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake)
    return fetched


# --- inventories and seeds --------------------------------------------------


def make_inventory(**overrides) -> list[dict]:
    """A two-host inventory: one Ubuntu target, one Alpine host that must be skipped.

    The role variables ride in the entry's ``roles`` mapping under
    ``"containerd"``, bound by ``resolve_vars``. The base entry leaves every
    default alone -- so the default path runs the apt arm, the unconditional
    probe and the write that is the only notifier -- and the overrides drive the
    branches.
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
        "roles": {"containerd": dict(overrides)},
    }
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_redhat_inventory(**overrides) -> list[dict]:
    """A two-host inventory: one Rocky target, one Alpine host the guard skips."""
    entry = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["redhat_host", "dnf_package_manager"],
        "roles": {"containerd": dict(overrides)},
    }
    return [entry, dict(make_inventory()[1])]


def seed(host: SimulatedHost, *, managed: bool = False, name: str = "Ubuntu") -> None:
    """Pre-state: a stock Debian-family machine, optionally already managed.

    ``managed=True`` plants the whole role output -- keyring, sources, both
    packages, the directory, the written config, the running/enabled unit -- so
    a run against it must be silent. The probe answer is seeded either way: the
    barrier reads it on every pass, converged or not, exactly as the role's
    unguarded ``command`` task does.
    """
    host.linux_distribution = dict(UBUNTU_2404 if name == "Ubuntu" else DEBIAN_13)
    host.apt_packages = (
        {"python3-debian": [""], "containerd.io": [""]} if managed else {}
    )
    host.apt_update_stamp = (
        datetime.now(UTC).replace(tzinfo=None) if managed else None
    )
    host.services = {"containerd.service": "active"} if managed else {}
    host.enabled_services = {"containerd.service"} if managed else set()
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.shell_results = {PROBE_SHELL: {"exit_status": 0, "stdout": CONFIG_DEFAULT, "stderr": ""}}
    if managed:
        host.remote_files[SOURCES_PATH] = EXPECTED_SOURCES.encode("utf-8")
        host.remote_files[KEYRING_PATH] = KEY_BYTES
        host.remote_files[CONFIG_PATH] = CONFIG_WRITTEN.encode("utf-8")
        host.existing_files = {SOURCES_PATH, KEYRING_PATH, CONFIG_PATH}
        host.file_stats = {
            path: {"user": "root", "group": "root", "mode": 644, "size": 1}
            for path in host.existing_files
        }
        host.directory_stats = {
            "/etc/containerd": {"mode": 755, "user": "root", "group": "root"}
        }


def seed_redhat(
    host: SimulatedHost, *, managed: bool = False, name: str = "Rocky"
) -> None:
    """Pre-state: a stock EL machine, optionally already managed.

    The dnf store ``packages`` carries the two installed names when managed;
    ``rpm_gpg_keys`` carries the real Docker CE short id, which is what makes
    the ``dnf.key`` import skip (the simulated ``rpm --import`` of a fresh host
    records a content-hash id instead, hence :func:`bridge_rpm_key`).
    """
    major = FEDORA_42["major"] if name == "Fedora" else ROCKY_9["major"]
    host.linux_distribution = {
        "name": name,
        "family": "RedHat",
        "major": major,
        "minor": None,
        "release_meta": {},
    }
    host.packages = (
        {SELINUX_PACKAGE: [""], "containerd.io": [""]} if managed else {}
    )
    host.rpm_gpg_keys = [dict(DOCKER_KEY)] if managed else []
    host.services = {"containerd.service": "active"} if managed else {}
    host.enabled_services = {"containerd.service"} if managed else set()
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.shell_results = {PROBE_SHELL: {"exit_status": 0, "stdout": CONFIG_DEFAULT, "stderr": ""}}
    if managed:
        host.remote_files[YUM_REPOFILE] = REPO_MANAGED.encode("utf-8")
        host.remote_files[CONFIG_PATH] = CONFIG_WRITTEN.encode("utf-8")
        host.existing_files = {YUM_REPOFILE, CONFIG_PATH}
        host.file_stats = {
            path: {"user": "root", "group": "root", "mode": 644, "size": 1}
            for path in host.existing_files
        }
        host.directory_stats = {
            "/etc/containerd": {"mode": 755, "user": "root", "group": "root"}
        }


def bridge_rpm_key(host: SimulatedHost) -> None:
    """Restate the imported key with Docker's real short id (simulation bridge).

    The simulated ``rpm --import`` derives its stub keyid from the stream's
    hash, so a fresh pass leaves ``621e9f35`` unrecorded and the second pass
    would re-import forever. Re-seeding the entry the *real* rpm database would
    hold is the same mid-run bridge the docker tests use for the group a real
    postinst creates -- a simulation limit, not a library bug.
    """
    host.rpm_gpg_keys[:] = [dict(DOCKER_KEY)]


def make_hosts(inventory: list[dict], **seed_kwargs) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host, **seed_kwargs)
        hosts[host.name] = host
    return hosts


def make_redhat_hosts(
    inventory: list[dict], **seed_kwargs
) -> dict[str, SimulatedHost]:
    """Materialize a RedHat inventory into persistent simulated hosts."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "RedHat":
            seed_redhat(host, **seed_kwargs)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    preview_barriers: bool = False,
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(ContainerdVars, "containerd", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = containerd(v)
    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=factory,
        dry=dry,
        preview_barriers=preview_barriers,
    )
    return report


async def run_twice(inventory: list[dict], hosts: dict[str, SimulatedHost]):
    """Pass one, bridge the rpm keyid, then pass two -- the idempotence pair."""
    first = await run_role(inventory, hosts)
    if "rocky" in hosts:
        bridge_rpm_key(hosts["rocky"])
    second = await run_role(inventory, hosts)
    return first, second


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def ubuntu_names(report) -> set[str]:
    """Every Ubuntu log entry name of one pass."""
    return {entry.name for entry in report.merged().log if entry.host == "ubuntu"}


def ubuntu_log(report) -> dict[str, object]:
    """The Ubuntu host's log entries of one pass, keyed by name."""
    return {
        entry.name: entry for entry in report.merged().log if entry.host == "ubuntu"
    }


def rocky_names(report) -> set[str]:
    """Every Rocky log entry name of one pass."""
    return {entry.name for entry in report.merged().log if entry.host == "rocky"}


def rocky_log(report) -> dict[str, object]:
    """The Rocky host's log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == "rocky"}


def _kind(barrier) -> tuple:
    """Classify one barrier record for the shape assertion.

    A ``fact`` names the fact class it reads, an ``act``/checkpoint the label it
    carries and a ``control`` the fetched function -- the barriers are built
    without a ``name=``, so ``fetch_url`` is what the report tree prints too.
    Anything unrecognised falls through to its type name, so a speculatively-added
    barrier breaks the shape test rather than hiding.
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, ActionRequest):
        return ("act", barrier.name)
    if isinstance(barrier, ControlRequest):
        return ("control", barrier.func.__name__)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def _barrier_shape(report, host: str = "ubuntu"):
    """One host's ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [(r.wave, _kind(r.barrier)) for r in entries if r.barrier is not None]


def _request_waves(report, host: str = "ubuntu") -> set[int]:
    """The set of wave numbers that carried at least one request for ``host``."""
    return {
        r.wave
        for r in report.records
        if r.host == host and r.log is not None
    }


# --- the family verdict ------------------------------------------------------


def test_target_families_are_the_two_setup_files():
    """Ubuntu and RedHat only: no ``setup-Alpine.yml``, no Alpine meta, no CI.

    The parity claim of the migration: exactly the families upstream ships a
    setup file for, and nothing else.
    """
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")


# --- the stream shape (§18.11's falsifier) -----------------------------------


async def test_ubuntu_stream_is_a_probe_barrier_and_one_checkpoint(key_fetch):
    """fact -> setup+install+probe -> write+checkpoint -> handler.

    Exactly one checkpoint (this role has one handler and one
    ``meta: flush_handlers``), one ``act`` barrier feeding the write it gates,
    and no ``control`` barrier -- the Ubuntu key is fetched inside
    ``apt.sources_file``.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [
        (0, ("fact", LinuxDistribution)),
        (1, ("act", PROBE)),
        (2, ("checkpoint", "configure done")),
    ]
    # Requests land in three waves: setup+install (1), the config write (2), the
    # restart handler (3).
    assert _request_waves(report) == {1, 2, 3}

    # The rerun re-derives every barrier, so the shape is stable across passes.
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second) == _barrier_shape(report)


async def test_redhat_stream_adds_the_two_control_barriers(url_fetch):
    """The EL arm reads both upstream URLs control-side, one barrier each.

    ``rpm_key``'s key and ``get_url``'s repo text arrive as ``control`` results
    before a single request runs (D4, D5/D6), so the stream is two waves deeper
    than Ubuntu's -- and the shape is *not* one wave shallower on a converged
    host: the reads are unconditional, as upstream's unguarded tasks are.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "rocky") == [
        (0, ("fact", LinuxDistribution)),
        (1, ("control", "fetch_url")),
        (2, ("control", "fetch_url")),
        (3, ("act", PROBE)),
        (4, ("checkpoint", "configure done")),
    ]
    assert _request_waves(report, "rocky") == {3, 4, 5}
    assert url_fetch == [YUM_KEY_URL, YUM_REPO_URL]

    bridge_rpm_key(hosts["rocky"])
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "rocky") == _barrier_shape(report, "rocky")
    assert url_fetch == [YUM_KEY_URL, YUM_REPO_URL] * 2


async def test_full_preview_uses_empty_text_stand_ins_on_redhat(url_fetch):
    """Audit group 1: the empty key/repo stand-ins pass through cleanly.

    ``preview=""`` feeds ``key_text.encode("utf-8")`` and
    ``apply_nightly_enabled("")``; both are preview-only stand-ins, so the
    whole RedHat stream plans downstream requests with ``estimated=True`` and
    no host state changes.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]

    report = await run_role(inventory, hosts, dry=True, preview_barriers=True)

    # Neither control fetch ran; both resume with the empty stand-in.
    assert url_fetch == []
    assert not any(r.truncated for r in report.records)
    assert not any(r.unknown for r in report.records)
    assert report.merged().log == []
    assert host.remote_files == {}
    assert host.packages == {}
    assert host.ran_shells == []

    controls = [
        r for r in report.records if isinstance(r.barrier, ControlRequest)
    ]
    assert [(r.host, r.assumed, r.estimated, r.outcome) for r in controls] == [
        ("rocky", True, False, ""),
        ("rocky", True, True, ""),
    ]
    assert [r.barrier.preview for r in controls] == ["", ""]
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert [
        (r.barrier.name, r.assumed, r.estimated, r.outcome) for r in actions
    ] == [
        (
            "Get defaults from containerd.",
            True,
            True,
            {"exit_status": 0, "stdout": "", "stderr": ""},
        )
    ]
    planned = [
        (r.planned.request.name, r.estimated)
        for r in report.records
        if r.planned is not None and r.host == "rocky"
    ]
    assert planned == [
        ("Add Docker GPG key.", True),
        ("Add Docker repository.", True),
        ("Ensure container-selinux is installed.", True),
        ("Ensure containerd is installed.", True),
        ("Ensure containerd is started and enabled at boot.", True),
        ("Ensure containerd config directory exists.", True),
        ("Copy config.toml to /etc/containerd", True),
        ("Restart containerd (handler)", True),
    ]
    checkpoint = next(
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    )
    assert checkpoint.assumed and checkpoint.estimated
    facts = [r for r in report.records if isinstance(r.barrier, FactRequest)]
    assert facts and all(not r.assumed and not r.estimated for r in facts)
    assert not any(r.host == "web1" for r in report.records)


async def test_off_target_host_is_never_touched(key_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    # An Alpine host is outside :data:`TARGET_FAMILIES`: it returns before the
    # first yield, so it is in no wave, emits no log line, stores nothing.
    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert not any(r.host == "web1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.services == {}
    assert skipped.enabled_services == set()


async def test_dry_preview_stops_at_the_distribution_barrier(key_fetch):
    """``dry=True`` never runs a barrier, so it parks on the first item."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert host.apt_packages == {}
    assert SOURCES_PATH not in host.remote_files
    assert CONFIG_PATH not in host.remote_files
    assert host.services == {}
    assert changed_entries(report) == []
    assert _barrier_shape(report) == [(0, ("fact", LinuxDistribution))]
    assert _request_waves(report) == set()
    assert key_fetch == []


async def test_config_default_write_false_skips_probe_and_write(key_fetch):
    """Upstream's ``when: containerd_config_default_write`` gates both reads.

    No ``act`` barrier, no write, and therefore nothing that could notify: the
    checkpoint closes the setup wave and the handler wave disappears.
    """
    inventory = make_inventory(config_default_write=False)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [
        (0, ("fact", LinuxDistribution)),
        (1, ("checkpoint", "configure done")),
    ]
    assert _request_waves(report) == {1}
    assert CONFIG_PATH not in host.remote_files
    assert host.directory_stats  # the directory task is not gated
    assert COPY not in ubuntu_names(report)
    assert HANDLER not in ubuntu_names(report)


# --- the first pass really deploys the role ----------------------------------


async def test_first_pass_installs_and_configures_containerd(key_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    log = ubuntu_log(report)

    # The dependency and the vendor package, both through apt with sudo.
    assert "python3-debian" in host.apt_packages
    assert "containerd.io" in host.apt_packages
    assert log[DEPS].changed
    assert log[PKG].changed

    # The deb822 sources landed exactly as the role's deb822_repository task
    # wrote it, with the keyring under the repo's own filename (issue #17) and
    # the key fetched from the distribution-derived URL.
    assert host.remote_files[SOURCES_PATH].decode() == EXPECTED_SOURCES
    assert host.remote_files[KEYRING_PATH] == KEY_BYTES
    assert key_fetch == [APT_KEY_URL]

    # The unit is running and enabled at boot, the directory exists root-owned.
    assert host.services["containerd.service"] == "active"
    assert "containerd.service" in host.enabled_services
    assert host.directory_stats["/etc/containerd"] == {
        "mode": 755,
        "user": "root",
        "group": "root",
    }

    # With the cgroup gate closed (the role's default) the file is the probe's
    # stdout verbatim, root-owned at 0644 -- no staging file anywhere.
    assert host.remote_files[CONFIG_PATH].decode() == CONFIG_WRITTEN
    assert host.file_stats[CONFIG_PATH]["mode"] == 644
    assert not any(path.startswith("/tmp/") for path in host.remote_files)

    # The write is the only notifier, so the handler ran once, after it.
    assert log[COPY].changed
    assert log[HANDLER].changed


async def test_second_pass_is_a_noop(key_fetch):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    # The migration's idempotence claim: repo, packages, unit, directory and a
    # byte-identical config file, so the checkpoint notified nobody.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert HANDLER not in ubuntu_names(second)
    # What converges is the *write*; ``apt.sources_file`` fetches its URL
    # ``signed_by`` key on every pass, exactly as upstream's unguarded
    # ``get_url`` did, so the record grows one entry per pass.
    assert key_fetch == [APT_KEY_URL] * 2


async def test_only_the_config_write_notifies_the_handler(key_fetch):
    """The ``notify`` wiring, isolated: drift one file, fire one handler.

    From a converged pass one, delete ``config.toml`` only. Nothing else can
    change, so the write is the single changed entry and the restart handler
    fires on the strength of :data:`NOTIFYING` alone -- a checkpoint reading a
    whole-wave name union, or a handler wired to the package request, breaks it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    host.remote_files.pop(CONFIG_PATH)
    host.existing_files.discard(CONFIG_PATH)
    host.file_stats.pop(CONFIG_PATH, None)

    second = await run_role(inventory, hosts)
    assert [entry.name for entry in changed_entries(second)] == [COPY, HANDLER]
    assert ubuntu_log(second)[HANDLER].changed


async def test_cgroup_driver_switches_the_line_and_converges(key_fetch):
    inventory = make_inventory(config_cgroup_driver_systemd=True)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)

    written = host.remote_files[CONFIG_PATH].decode()
    assert written == CONFIG_CGROUP
    # The false line is gone wherever it sat, the true line sits under the header.
    assert "            SystemdCgroup = false" not in written
    lines = written.splitlines()
    header = next(
        index
        for index, line in enumerate(lines)
        if line.endswith('.containerd.runtimes.runc.options]')
    )
    assert lines[header + 1] == "            SystemdCgroup = true"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_cgroup_driver_on_a_v2_dump_appends_at_eof(key_fetch):
    """The live host's shape, end to end: EOF append, then convergence.

    The demo host's containerd 2.4.2 dump carries no header upstream's
    ``insertafter`` regex knows, so the last line of the written file is the
    true line -- the byte-for-byte result the migration reproduces from
    ``lineinfile``, anchor absent and all.
    """
    inventory = make_inventory(config_cgroup_driver_systemd=True)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[PROBE_SHELL] = {
        "exit_status": 0,
        "stdout": CONFIG_DEFAULT_V2,
        "stderr": "",
    }
    await run_role(inventory, hosts)

    written = host.remote_files[CONFIG_PATH].decode()
    assert written == CONFIG_CGROUP_V2
    assert written.splitlines()[-1] == CGROUP_ON
    assert CGROUP_OFF not in written

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_probe_failure_fails_the_run(key_fetch):
    """D7: the unguarded ``command`` task fails the play on a non-zero exit.

    The barrier's ``Result`` is data, so the body checks it and raises. The
    setup wave already applied -- the raise lands after the probe barrier and
    before the write it gated.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[PROBE_SHELL] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "containerd: command not found",
    }

    with pytest.raises(CommandError):
        await run_role(inventory, hosts)

    assert "containerd.io" in host.apt_packages
    assert CONFIG_PATH not in host.remote_files


# --- the variables the role branches on --------------------------------------


async def test_apt_urls_follow_the_gathered_distribution(key_fetch):
    """A Debian host under the ``"Ubuntu"`` selector gets the debian URLs (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, name="Debian")
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)

    assert host.remote_files[SOURCES_PATH].decode() == EXPECTED_SOURCES_DEBIAN
    assert key_fetch == ["https://download.docker.com/linux/debian/gpg"]


async def test_explicit_repo_urls_win_over_the_derivation(key_fetch):
    inventory = make_inventory(
        repo_url="https://mirror.example.com/docker",
        apt_release_channel="nightly",
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)

    assert (
        "URIs: https://mirror.example.com/docker/ubuntu"
        in host.remote_files[SOURCES_PATH].decode()
    )
    assert "Components: nightly" in host.remote_files[SOURCES_PATH].decode()
    assert key_fetch == ["https://mirror.example.com/docker/ubuntu/gpg"]


async def test_missing_codename_raises_before_any_request(key_fetch):
    """The role's ``Suites`` cannot be empty, so the body refuses the host."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.linux_distribution = {
        "name": "Ubuntu",
        "family": "Debian",
        "major": "24",
        "minor": "04",
        "release_meta": {"ID": "ubuntu", "VERSION_ID": "24.04"},
    }

    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        await run_role(inventory, hosts)

    assert key_fetch == []
    assert host.apt_packages == {}


async def test_package_state_absent_removes_the_package(key_fetch):
    """``containerd_package_state: absent`` maps to a removal, not a typo."""
    inventory = make_inventory(package_state="absent")
    hosts = make_hosts(inventory, managed=True)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert ubuntu_log(report)[PKG].changed
    assert "containerd.io" not in host.apt_packages
    # The dependency is not removed -- upstream's two tasks are separate.
    assert "python3-debian" in host.apt_packages


async def test_package_state_latest_upgrades(key_fetch):
    inventory = make_inventory(package_state="latest")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert ubuntu_log(report)[PKG].changed
    assert "containerd.io" in hosts["ubuntu"].apt_packages


@pytest.mark.parametrize(
    ("state", "active"),
    [("started", True), ("stopped", False), ("restarted", True), ("reloaded", True)],
)
async def test_service_state_selects_the_unit_keywords(key_fetch, state, active):
    """The role's four legal ``containerd_service_state`` values, per family.

    ``started``/``stopped`` are fact-gated, ``restarted``/``reloaded`` are
    stateless -- always changed, faithful to Ansible's ``service`` module.
    """
    inventory = make_inventory(service_state=state)
    hosts = make_hosts(inventory, managed=True)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)
    log = ubuntu_log(report)

    assert log[UNIT].changed is (state != "started")
    if active:
        assert host.services["containerd.service"] == "active"
    else:
        assert host.services["containerd.service"] != "active"


async def test_service_enabled_false_disables_the_unit(key_fetch):
    inventory = make_inventory(service_enabled=False)
    hosts = make_hosts(inventory, managed=True)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert ubuntu_log(report)[UNIT].changed
    assert "containerd.service" not in host.enabled_services


# --- the RedHat arm: setup-RedHat.yml ---------------------------------------


async def test_redhat_first_pass_installs_key_repo_and_selinux(url_fetch):
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]
    report = await run_role(inventory, hosts)
    log = rocky_log(report)

    # The key: fetched control-side, imported through the rpm-database gate.
    assert url_fetch == [YUM_KEY_URL, YUM_REPO_URL]
    assert log[KEY].changed
    assert host.imported_keys  # the simulated ``rpm --import`` ran
    assert log[SELINUX].changed
    assert SELINUX_PACKAGE in host.packages

    # The repo pair is one write whose content is the fetched text with the
    # nightly section toggled (D5/D6); the folded ``ini_file`` name is gone.
    assert log[REPO].changed
    assert "Configure Docker Nightly repo." not in rocky_names(report)
    assert host.remote_files[YUM_REPOFILE].decode() == REPO_MANAGED

    # The shared tail lands exactly as on Ubuntu.
    assert "containerd.io" in host.packages
    assert host.remote_files[CONFIG_PATH].decode() == CONFIG_WRITTEN
    assert host.services["containerd.service"] == "active"
    assert log[HANDLER].changed
    assert not any(path.startswith("/tmp/") for path in host.remote_files)


async def test_redhat_second_pass_is_a_noop(url_fetch):
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first, second = await run_twice(inventory, hosts)
    assert changed_entries(first)
    assert url_fetch == [YUM_KEY_URL, YUM_REPO_URL] * 2

    # Keyed (through the bridge), repo'd with the toggle applied, selinux and
    # the package installed, unit up, config byte-identical -- nothing moved.
    assert changed_entries(second) == []
    assert HANDLER not in rocky_names(second)


async def test_converged_redhat_host_still_reads_both_urls(url_fetch):
    """The control reads are unconditional -- the *writes* are what converge.

    Upstream re-runs ``rpm_key`` and ``get_url`` on every play, and so does this
    migration; unlike the docker role there is no ``FileExists`` guard to skip
    them (D5/D6). A fully planted managed host therefore touches the network
    twice and changes nothing on disk.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, managed=True)
    host = hosts["rocky"]
    report = await run_role(inventory, hosts)

    assert url_fetch == [YUM_KEY_URL, YUM_REPO_URL]
    assert changed_entries(report) == []
    assert host.imported_keys == set()


async def test_fedora_host_uses_the_fedora_repo_url(url_fetch):
    """The role's two-valued ternary: Fedora gets ``/fedora``, everything else ``/centos``.

    The key URL is not part of the ternary upstream -- ``docker_yum_gpg_key``
    names the centos path literally -- so a Fedora host fetches the centos key
    and the fedora repo file.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, name="Fedora")
    await run_role(inventory, hosts)

    assert url_fetch == [
        YUM_KEY_URL,
        "https://download.docker.com/linux/fedora/docker-ce.repo",
    ]


async def test_declared_redhat_family_mismatch_raises(url_fetch):
    """The distribution re-check is the only proof the family matches the machine."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]
    host.linux_distribution = dict(UBUNTU_2404)

    with pytest.raises(ValueError, match="declared RedHat family"):
        await run_role(inventory, hosts)

    assert url_fetch == []
    assert host.packages == {}


async def test_nightly_toggle_value_follows_the_variable(url_fetch):
    """``docker_yum_repo_enable_nightly`` is the ``ini_file`` value, verbatim."""
    inventory = make_redhat_inventory(yum_repo_enable_nightly="1")
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]
    await run_role(inventory, hosts)

    # ``enabled=1`` becomes ``enabled = 1``: the line is rewritten in
    # ini_file's spacing even though the value is unchanged.
    assert host.remote_files[YUM_REPOFILE].decode() == REPO_MANAGED.replace(
        "enabled = 0", "enabled = 1"
    )


# --- the pure half ----------------------------------------------------------


def test_distribution_helpers_reproduce_the_templates():
    assert distribution_codename(UBUNTU_2404) == "noble"
    assert distribution_codename(DEBIAN_13) == "trixie"
    assert distribution_segment(UBUNTU_2404) == "ubuntu"
    assert distribution_segment(DEBIAN_13) == "debian"
    assert yum_segment(ROCKY_9) == "centos"
    assert yum_segment(FEDORA_42) == "fedora"
    # CentOS/Alma are the non-Fedora arm too -- the ternary is two-valued.
    assert yum_segment({"name": "CentOS", "family": "RedHat"}) == "centos"


def test_codename_is_required_text():
    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        distribution_codename({"release_meta": {}})
    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        distribution_codename({})


def test_nightly_toggle_touches_only_its_section():
    text = apply_nightly_enabled(YUM_REPO_TEXT, "0")

    assert "enabled = 0" in text
    # The other two sections keep the downloaded ``enabled=1``/``enabled=0``.
    stable, rest = text.split("[docker-ce-test]")[0], text.split("[docker-ce-test]")[1]
    assert "enabled=1" in stable
    assert "enabled=0\n" in rest.split("[docker-ce-nightly]")[0]
    assert rest.split("[docker-ce-nightly]")[1].startswith(
        "\nname=Docker CE Nightly - $basearch\nbaseurl="
    )
    assert "enabled = 0" in rest.split("[docker-ce-nightly]")[1]


def test_nightly_toggle_is_a_fixpoint():
    once = apply_nightly_enabled(YUM_REPO_TEXT, "0")
    assert apply_nightly_enabled(once, "0") == once


def test_nightly_toggle_inserts_a_missing_option_and_appends_a_section():
    without_option = "[docker-ce-nightly]\nname=Docker CE Nightly\n\n[docker-ce-test]\nenabled=1\n"
    assert apply_nightly_enabled(without_option, "0") == (
        "[docker-ce-nightly]\nname=Docker CE Nightly\nenabled = 0\n\n"
        "[docker-ce-test]\nenabled=1\n"
    )
    without_section = "[docker-ce]\nenabled=1\n"
    assert apply_nightly_enabled(without_section, "0") == (
        "[docker-ce]\nenabled=1\n\n[docker-ce-nightly]\nenabled = 0\n"
    )
    assert apply_nightly_enabled("", "0") == "[docker-ce-nightly]\nenabled = 0\n"


def test_cgroup_edit_moves_the_line_once():
    text = apply_cgroup_systemd(CONFIG_DEFAULT)

    assert text == CONFIG_CGROUP
    assert "SystemdCgroup = false" not in text
    assert text.count("SystemdCgroup = true") == 1


def test_cgroup_edit_is_a_fixpoint():
    once = apply_cgroup_systemd(CONFIG_DEFAULT)
    assert apply_cgroup_systemd(once) == once
    # A line equal to the requested one anywhere in the file is the match
    # ``lineinfile`` looks for, so it seeds no second copy...
    already = "[a]\n" + CGROUP_ON + "\n"
    assert apply_cgroup_systemd(already) == already
    # ...because the comparison is whole-line: a shallower-indented line is not
    # "the same line", so the 12-space one gets appended beside it.
    shallow = "[a]\n  SystemdCgroup = true\n"
    assert apply_cgroup_systemd(shallow) == shallow + CGROUP_ON + "\n"


def test_cgroup_edit_without_the_header_appends_at_eof():
    """containerd 2.x renamed the section, so ``insertafter`` matches nothing.

    Ansible's ``lineinfile`` then appends the line at the end of the file, and the
    transform reproduces that: the deviation is upstream's, not the migration's.
    Pinned on the live demo host's own 2.4.2 dump, whose ``false`` line still
    carries the twelve spaces the role's ``line`` does -- so the removal half of
    the pair keeps firing and only the placement changes.
    """
    text = apply_cgroup_systemd(CONFIG_DEFAULT_V2)

    assert text == CONFIG_CGROUP_V2
    assert text.endswith(CGROUP_ON + "\n")
    assert CGROUP_OFF not in text
    # The 2.x header is not the 1.x one, so the true line is appended, not nested.
    assert text.count("SystemdCgroup") == 1
    # And the result is a fixpoint, which is what makes the rerun a no-op.
    assert apply_cgroup_systemd(text) == text

    # The 1.x spelling of the false line is removed wherever it sits.
    drifted = apply_cgroup_systemd(f"[a]\n{CGROUP_OFF}\n\n[b]\n")
    assert CGROUP_OFF not in drifted.splitlines()


def test_cgroup_edit_preserves_a_missing_trailing_newline():
    text = apply_cgroup_systemd(CONFIG_DEFAULT.rstrip("\n"))

    assert not text.endswith("\n")
    # The line still lands directly under the header, so the file keeps ending
    # with its own last section line rather than with the inserted one.
    assert text == CONFIG_CGROUP.rstrip("\n")


def test_plan_freezes_both_arms():
    plan = containerd_plan(ContainerdVars(), UBUNTU_2404, "Ubuntu")

    assert plan.family == "Ubuntu"
    assert plan.codename == "noble"
    assert plan.apt_uri == "https://download.docker.com/linux/ubuntu"
    assert plan.apt_gpg_key == APT_KEY_URL
    assert plan.release_channel == "stable"
    assert plan.package == ("containerd.io",)
    assert (plan.package_present, plan.package_latest) == (True, False)
    assert (plan.service_running, plan.service_restarted, plan.service_reloaded) == (
        True,
        False,
        False,
    )
    assert plan.service_enabled is True
    assert (plan.write_config, plan.cgroup_systemd) == (True, False)

    el = containerd_plan(ContainerdVars(package_state="latest"), ROCKY_9, "RedHat")
    assert el.codename == ""  # the EL arm never needs a suite
    assert el.yum_repo_url == YUM_REPO_URL
    assert el.yum_gpg_key == YUM_KEY_URL
    assert el.nightly_enabled == "0"
    assert (el.package_present, el.package_latest) == (True, True)

    gone = containerd_plan(
        ContainerdVars(package_state="absent", service_state="reloaded"),
        ROCKY_9,
        "RedHat",
    )
    assert gone.package_present is False
    assert (gone.service_running, gone.service_reloaded) == (True, True)

    stopped = containerd_plan(
        ContainerdVars(service_state="stopped", service_enabled=False),
        UBUNTU_2404,
        "Ubuntu",
    )
    assert (stopped.service_running, stopped.service_enabled) == (False, False)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"package": ""},
        {"apt_release_channel": ""},
        {"yum_repo_enable_nightly": ""},
        {"repo_url": "https://download.docker.com/linux/"},
        {"apt_repo_url": "ftp://example.com/ubuntu"},
        {"apt_gpg_key": "file:///tmp/gpg"},
        {"yum_repo_url": "ubuntu"},
        {"yum_gpg_key": "http:/x"},
        {"package_state": "installed"},
        {"service_state": "running"},
        {"config_default_write": "maybe"},
        {"unknown_variable": True},
    ],
)
def test_vars_reject_bad_values(kwargs):
    """D12: every gate upstream checked at runtime is a model check upfront."""
    with pytest.raises(ValueError):
        ContainerdVars(**kwargs)


def test_vars_accept_ansible_truthiness():
    """The two boolean gates also read Ansible's own truthiness strings.

    ``containerd_config_default_write: "no"`` is what an inventory written for
    the role says, and pydantic's lax bool parsing accepts exactly the literals
    Ansible's templating did -- so such an inventory resolves unchanged.
    """
    assert ContainerdVars(config_default_write="yes").config_default_write is True
    assert ContainerdVars(service_enabled="no").service_enabled is False


def test_vars_accept_the_role_defaults():
    v = ContainerdVars()

    assert v.package == "containerd.io"
    assert v.package_state == "present"
    assert v.service_state == "started"
    assert v.service_enabled is True
    assert v.config_default_write is True
    assert v.config_cgroup_driver_systemd is False
    assert v.yum_repo_enable_nightly == "0"
