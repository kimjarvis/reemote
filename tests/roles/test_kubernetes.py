# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``kubernetes`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, kubernetes(v), host_factory=...)``. The factory is plain
(non-``async``) -- every read is a barrier inside the body -- so it is called,
not awaited. The two control-side fetches are stubbed at their own seams
(autouse fixture): ``apt._fetch_url_bytes`` for the Ubuntu ``signed_by`` URL
inside ``apt.sources_file``, ``files._fetch_url_bytes`` for the RedHat
``control(files.fetch_url)`` barrier (the docker-role precedent: the
namespaces never import each other's fetch helper).

The load-bearing assertion is the migration's shape claim: the stream is
**barrier-rich and host-dependent**. A fresh Ubuntu control plane runs setup,
then the docker-probe ``act``, the ``DefaultIpv4Address`` ``fact``, the
package ``checkpoint("install done")`` (the handler rides its wave), the
``admin.conf`` ``fact``, and the four control-plane ``act``s (init, CNI,
taint, join token) -- eight barriers, five request waves. A converged rerun
collapses to six barriers (no init, no taint, no handler) and a completely
quiet log. RedHat leads with the one ``control`` barrier closing an empty
wave 0 (the repo_epel shape) and adds the checkpoint-gated ``dnf.makecache``
(D14); node mode drops the address fact and the whole control-plane tail,
keeping the ``kubelet.conf`` fact and the join ``act``.

**What the second pass reads is maintained by the simulation itself** (empty
package/repo/file stores, the systemctl arms, the ``kernel_modules`` and
``sysctls`` stores, the spool-install content rows), with two documented
bridges. The ``admin.conf``/``kubelet.conf`` ``FileExists`` gates read paths
no simulated command creates -- ``kubeadm init``/``kubeadm join`` are canned
``act`` shells, not state mutators -- so ``bridge()`` adds them to
``existing_files``, exactly the state the real first pass leaves on disk. On
RedHat the ``rpm --import`` stub also keys its ``rpm_gpg_keys`` entry by
content hash (no OpenPGP parsing), so convergence rewrites it to the pinned
``K8S_KEY_ID`` -- what a real rpmdb records (the elasticsearch D9 precedent).

The action shells themselves are canned ``shell_results`` records keyed by
their exact rendering: the docker probe verbatim, every other act under the
bare ``sudo`` prefix, and the ``kubectl`` ones under ``sudo env
KUBECONFIG=/etc/kubernetes/admin.conf`` (D8) -- the keys are derived from the
role's own command builders so template drift cannot hide. The two retry
loops ride an ``sh -c`` carrier (:func:`env_carrier`): ``env`` takes a simple
command only, and one test syntax-checks every act shell with ``sh -n`` so a
bare compound cannot come back.
"""

import subprocess
from typing import Any

import pytest
from pydantic import ValidationError

import reemote.modules.apt.apt as apt_module
import reemote.modules.files.files as files_module
from reemote import CommandError, run_waves
from reemote.modules.files import FileExists
from reemote.modules.hardware import DefaultIpv4Address
from reemote.roles import (
    KubernetesOutputs,
    KubernetesPackage,
    KubernetesVars,
    kubernetes,
)
from reemote.roles.kubernetes import (
    ADMIN_CONF,
    APT_PREFERENCES_PATH,
    BRIDGE_SYSCTL_KEYS,
    CALICO_MANIFEST,
    DEBIAN_DEPENDENCIES,
    DOCKER_PROBE_COMMAND,
    FLANNEL_MANIFEST,
    JOIN_TOKEN_COMMAND,
    K8S_KEY_ID,
    KUBELET_CONF,
    MODULES_LOAD_PATH,
    REPO_NAME,
    ROOT_KUBE_DIR,
    TAINT_COMMAND,
    TARGET_FAMILIES,
    WEAVE_BASE_URL,
    cni_apply_command,
    env_carrier,
    kubeadm_init_command,
    render_apt_preferences,
    weave_probe_command,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import (
    ActionRequest,
    CheckpointRequest,
    ControlRequest,
    FactRequest,
    scoped,
)
from tests.simulated_host import SimulatedHost

#: The handler request keeps ``service_handler``'s generated label, not a name
#: of the role's own -- the notification is read from the package request
#: names, the handler logs under the library's name.
HANDLER_NAME = "Restart kubelet (handler)"

#: Canned armored-key bytes both fetch seams serve: valid UTF-8 with the
#: ``BEGIN PGP`` marker ``apt.sources_file`` insists on.
FAKE_KEY = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"kubernetes-canned-armored-key\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)

#: The derived repository URLs (from the ``1.37`` default version), and the
#: upstream double slash in the ``{repo}/Release.key`` signed-by URL.
REPO_URL = "https://pkgs.k8s.io/core:/stable:/v1.37/deb/"
APT_KEY_URL = f"{REPO_URL}/Release.key"
SOURCES_PATH = f"/etc/apt/sources.list.d/{REPO_NAME}.sources"
KEYRING_PATH = f"/etc/apt/keyrings/{REPO_NAME}.asc"
YUM_BASE_URL = "https://pkgs.k8s.io/core:/stable:/v1.37/rpm/"
YUM_KEY_URL = f"{YUM_BASE_URL}repodata/repomd.xml.key"
REPO_FILE = f"/etc/yum.repos.d/{REPO_NAME}.repo"

#: ``apt.sources_file``'s deb822 construction for the role's arguments.
EXPECTED_SOURCES = (
    "Types: deb\n"
    f"URIs: {REPO_URL}\n"
    "Suites: /\n"
    f"Signed-By: {KEYRING_PATH}\n"
)

#: ``dnf.repo``'s constructed file for the default version (line order is the
#: operation's fixed construction; ``repo_gpgcheck`` rides because the role
#: defaults it True).
EXPECTED_REPO_TEXT = (
    f"[{REPO_NAME}]\n"
    "name=Kubernetes\n"
    f"baseurl={YUM_BASE_URL}\n"
    "enabled=1\n"
    "gpgcheck=1\n"
    f"gpgkey={YUM_KEY_URL}\n"
    "repo_gpgcheck=1\n"
)

#: The canned ``kubeadm token create --print-join-command`` answer; the
#: outputs test pins that the role strips the newline.
JOIN_OUT = (
    "kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn "
    "--discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\n"
)
#: The node mode's ``join_command`` variable (the same text, no newline).
NODE_JOIN = JOIN_OUT.strip()

#: The shell-string seams of every ``act`` the role runs: the docker probe
#: verbatim, the rest under the bare ``sudo`` prefix, the ``kubectl`` ones
#: also under the ``env KUBECONFIG=`` prefix the role passes (D8). The two
#: retry loops ride :func:`env_carrier`, so the key is the carrier rendering.
KUBE_ENV = f"sudo env KUBECONFIG={ADMIN_CONF} "
INIT_SHELL = f"sudo {kubeadm_init_command(KubernetesVars())}"
FLANNEL_SHELL = f"{KUBE_ENV}{env_carrier(cni_apply_command(FLANNEL_MANIFEST))}"
CALICO_SHELL = f"{KUBE_ENV}{env_carrier(cni_apply_command(CALICO_MANIFEST))}"
WEAVE_PROBE_SHELL = f"{KUBE_ENV}{env_carrier(weave_probe_command())}"
TAINT_SHELL = f"{KUBE_ENV}{TAINT_COMMAND}"
JOIN_SHELL = f"sudo {JOIN_TOKEN_COMMAND}"
NODE_JOIN_SHELL = f"sudo {NODE_JOIN}"

#: The request names in yield order, per stage.
UBUNTU_SETUP_NAMES = (
    "Ensure Kubernetes dependencies are installed",
    "Add Kubernetes repository",
    "Add Kubernetes apt preferences file to pin a version",
)
REDHAT_SETUP_NAMES = (
    "Ensure Kubernetes repository exists",
    "Add Kubernetes GPG keys",
)
MAKECACHE_NAME = "Make cache if Kubernetes GPG key changed"
PACKAGE_NAMES = tuple(f"Install Kubernetes package {name}" for name in (
    "kubelet", "kubectl", "kubeadm", "kubernetes-cni"
))
TUNING_NAMES = (
    "Ensure procps is installed",
    "Persist br_netfilter module load",
    "Ensure module br_netfilter is loaded",
    *(f"Let iptables see bridged traffic ({key})" for key in BRIDGE_SYSCTL_KEYS),
    "Ensure kubelet is started and enabled at boot",
)
INSTALL_NAMES = PACKAGE_NAMES + TUNING_NAMES
CONFIG_NAMES = (
    "Create the directory for the kubernetes_config_file",
    "Deploy the config-file for kubeadm and kubelet",
)
KUBECONFIG_NAMES = (
    "Ensure .kube directory exists",
    "Symlink the kubectl admin.conf to ~/.kube/config",
)


def ok(stdout: str = "") -> dict[str, Any]:
    """A canned ``Result`` shell answer."""
    return {"exit_status": 0, "stdout": stdout, "stderr": ""}


@pytest.fixture
def fetches(monkeypatch):
    """Make both control-side key fetches offline and observable.

    Patches the apt namespace's ``_fetch_url_bytes`` (the ``signed_by`` URL
    inside ``apt.sources_file``) and the files namespace's (the RedHat
    ``control(files.fetch_url)`` barrier); returns the two URL lists.
    """
    apt_urls: list[str] = []
    files_urls: list[str] = []

    def fake_apt(url: str) -> bytes:
        apt_urls.append(url)
        return FAKE_KEY

    def fake_files(url: str) -> bytes:
        files_urls.append(url)
        return FAKE_KEY

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_apt)
    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_files)
    return {"apt": apt_urls, "files": files_urls}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu control plane, one skipped Alpine host.

    The role variables ride in the entry's ``roles`` mapping under
    ``"kubernetes"``, bound by ``resolve_vars``. With no overrides every
    ``defaults/main.yml`` value applies: ``control_plane`` mode, ``1.37``,
    Flannel, pods allowed on the control plane. The Alpine entry is the
    family guard's proof -- the Ansible role ships no Alpine branch.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ubuntu_host", "apt_package_manager"],
        "roles": {
            "kubernetes": {
            },
        },
    }
    entry["roles"]["kubernetes"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host inventory: a single declared-RedHat control plane."""
    entry: dict[str, Any] = {
        "host": "rocky1",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["redhat_host", "dnf_package_manager"],
        "roles": {
            "kubernetes": {
            },
        },
    }
    entry["roles"]["kubernetes"].update(overrides)
    return [entry]


def make_node_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host inventory: an Ubuntu worker node with its join command.

    ``join_command`` is the role var D2 adds in place of the play's
    delegated ``set_fact``; a real deploy captures it from a control plane's
    ``KubernetesOutputs``.
    """
    return make_inventory(
        role="node", join_command=NODE_JOIN, **overrides
    )[:1]


def seed_shells(host: SimulatedHost) -> None:
    """Can every act shell the role (or a branch of it) reaches.

    The docker probe *fails* -- the machine is not a container, so the
    ``br_netfilter`` tuning runs. Unused canned keys (calico, weave probe)
    are harmless: the seam only answers keys the body actually runs.
    """
    host.shell_results[DOCKER_PROBE_COMMAND] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "",
    }
    host.shell_results[INIT_SHELL] = ok("Your Kubernetes control-plane has initialized\n")
    host.shell_results[FLANNEL_SHELL] = ok("namespace/kube-flannel created\n")
    host.shell_results[CALICO_SHELL] = ok("namespace/calico created\n")
    host.shell_results[WEAVE_PROBE_SHELL] = ok("dmVyc2lvbgo")
    host.shell_results[f"{KUBE_ENV}kubectl apply -f '{WEAVE_BASE_URL}?k8s-version=dmVyc2lvbgo'"] = ok(
        "daemonset.apps/weave-net created\n"
    )
    host.shell_results[TAINT_SHELL] = ok("node/ubuntu untainted\n")
    host.shell_results[JOIN_SHELL] = ok(JOIN_OUT)
    host.shell_results[NODE_JOIN_SHELL] = ok("This node has joined the cluster\n")


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock minimal Ubuntu machine with no Kubernetes anywhere.

    No package, no repo, no key, no pin, no config; the kubelet unit is
    neither running nor enabled. ``default_ipv4_addr`` seeds the advertise
    address the control plane reads (D8's fact), and every act shell is
    canned (``seed_shells``). Only ``/tmp`` (the spool parent) pre-exists.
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
    host.links = {}
    host.services = {}
    host.enabled_services = set()
    host.os_groups = ["root", "sudo"]
    host.os_users = {}
    host.kernel_modules = {}
    host.sysctls = {}
    host.default_ipv4_addr = {
        "address": "192.0.2.10",
        "interface": "eth0",
        "gateway": "192.0.2.1",
    }
    seed_shells(host)


def seed_redhat(host: SimulatedHost) -> None:
    """Pre-state: a stock minimal Rocky machine with no Kubernetes anywhere.

    The dnf-side counterpart of :func:`seed`: empty ``packages``/
    ``rpm_packages`` stores, no imported key, same shell seeds and same
    default-route record.
    """
    seed(host)
    host.packages = {}
    host.rpm_packages = {}
    host.rpm_gpg_keys = []
    host.imported_keys = set()


def bridge(host: SimulatedHost, path: str = ADMIN_CONF) -> None:
    """Simulate what the real ``kubeadm`` act leaves on disk.

    The simulation runs the canned shell but creates no ``admin.conf`` (or
    ``kubelet.conf``), so the convergence reruns need this explicit
    ``existing_files`` row.
    """
    host.existing_files.add(path)


def bridge_keyid(host: SimulatedHost) -> None:
    """Rewrite the stub ``rpm --import`` entry to the pinned keyid (D14).

    The simulated import keys its ``gpg-pubkey`` row by content hash (no
    OpenPGP parsing); a real rpmdb records ``K8S_KEY_ID``, which is what
    ``dnf.key``'s ``RpmGpgKeys`` gate reads on the next pass.
    """
    for entry in host.rpm_gpg_keys:
        entry["keyid"] = K8S_KEY_ID


def make_hosts(
    inventory: list[dict[str, Any]], factory_seed: Any = None
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in TARGET_FAMILIES:
            (factory_seed or seed)(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(KubernetesVars, "kubernetes", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = kubernetes(v)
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


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record for the shape assertion.

    All four kinds this role yields are pinned -- ``fact`` reads (named by
    class, so the two ``FileExists`` gates stay distinguishable by position),
    ``act`` shells (named by their ``name=``), the ``checkpoint``
    notification reads and the RedHat ``control`` fetch -- so a
    speculatively-added or swapped barrier breaks the shape test.
    """
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, ActionRequest):
        return ("act", barrier.name)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    if isinstance(barrier, ControlRequest):
        return ("control", barrier.func.__name__)
    return ("other", type(barrier).__name__)


def _barrier_shape(report: Any, host: str = "ubuntu") -> list:
    """*host*'s ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [(r.wave, _kind(r.barrier)) for r in entries if r.barrier is not None]


def _request_waves(report: Any, host: str = "ubuntu") -> set[int]:
    """The set of wave numbers that carried at least one *host* request."""
    return {
        r.wave
        for r in report.records
        if r.host == host and r.log is not None
    }


def _wave_order(report: Any, wave: int, host: str = "ubuntu") -> list[str]:
    """*host*'s request names in one wave, in stream order."""
    return [
        entry.name
        for r in report.records
        if r.host == host and r.wave == wave and r.log is not None
        for entry in ([r.log] if not isinstance(r.log, list) else r.log)
    ]


# --- the stream shape ---------------------------------------------------------


async def test_fresh_control_plane_runs_eight_barriers(fetches):
    """The Ubuntu control-plane stream: acts, facts and one checkpoint.

    Exactly the barrier sequence of the migration's shape claim: the docker
    probe closes the setup wave, the address fact closes an empty wave (no
    request depends on it), the install checkpoint rides before the handler,
    the ``admin.conf`` fact closes the handler wave, and the four
    control-plane acts each close their own.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [
        (0, ("act", "Check whether running inside docker")),
        (1, ("fact", DefaultIpv4Address)),
        (2, ("checkpoint", "install done")),
        (3, ("fact", FileExists)),
        (4, ("act", "Initialize Kubernetes control plane with kubeadm init")),
        (5, ("act", "Configure Flannel networking")),
        (6, ("act", "Allow pods on control plane")),
        (7, ("act", "Get the kubeadm join command from the Kubernetes control plane")),
    ]
    # setup 0, install 2, handler 3, kubeadm config 4, kubeconfig pair 5.
    assert _request_waves(report) == {0, 2, 3, 4, 5}


async def test_converged_control_plane_collapses_to_six_barriers(fetches):
    """The idempotence shape: no init, no taint, no handler wave at all.

    ``admin.conf`` exists (bridged), so ``kubeadm init`` and the taint are
    skipped -- the CNI re-apply and the join-token read stay (upstream re-ran
    both every play too), and the checkpoint notifies nobody.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    bridge(hosts["ubuntu"])

    second = await run_role(inventory, hosts)
    assert _barrier_shape(second) == [
        (0, ("act", "Check whether running inside docker")),
        (1, ("fact", DefaultIpv4Address)),
        (2, ("checkpoint", "install done")),
        (3, ("fact", FileExists)),
        (4, ("act", "Configure Flannel networking")),
        (5, ("act", "Get the kubeadm join command from the Kubernetes control plane")),
    ]
    # No handler wave: the changed set is empty, so waves 1, 3 and 5 are
    # barrier-only.
    assert _request_waves(second) == {0, 2, 4}
    assert HANDLER_NAME not in host_log(second, "ubuntu")
    assert first.tree(show_commands=True).count("wave ") == 8
    assert second.tree(show_commands=True).count("wave ") == 6


async def test_wave_orders_reproduce_the_task_order(fetches):
    """The role's own order, verbatim: setup, packages, tail after the checkpoint."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _wave_order(report, 0) == list(UBUNTU_SETUP_NAMES)
    assert _wave_order(report, 2) == list(INSTALL_NAMES)
    assert _wave_order(report, 3) == [HANDLER_NAME]
    assert _wave_order(report, 4) == list(CONFIG_NAMES)
    assert _wave_order(report, 5) == list(KUBECONFIG_NAMES)
    assert [entry.name for entry in report.merged().log if entry.host == "ubuntu"] == [
        *UBUNTU_SETUP_NAMES,
        *INSTALL_NAMES,
        HANDLER_NAME,
        *CONFIG_NAMES,
        *KUBECONFIG_NAMES,
    ]


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_configures_and_initializes(fetches):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # setup-Debian: the dependency trio, the deb822 file with the fetched
    # keyring (double-slash URL and all, faithfully upstream), and the change
    # -gated refresh that ran exactly once (D13).
    assert fetches["apt"] == [APT_KEY_URL]
    assert set(DEBIAN_DEPENDENCIES) <= set(host.apt_packages)
    assert host.remote_files[SOURCES_PATH] == EXPECTED_SOURCES.encode()
    assert host.remote_files[KEYRING_PATH] == FAKE_KEY
    entry = next(s for s in host.apt_sources if s["filename"] == SOURCES_PATH)
    assert entry["url"] == REPO_URL
    assert entry["distribution"] == "/"
    assert host.apt_update_stamp is not None

    # The apt pin: the three Package blocks of the upstream template.
    assert host.remote_files[APT_PREFERENCES_PATH] == render_apt_preferences("1.37").encode()
    assert host.file_stats[APT_PREFERENCES_PATH]["mode"] == 644

    # The package quartet and procps (D7: always installed), all via apt.
    for name in ("kubelet", "kubectl", "kubeadm", "kubernetes-cni", "procps"):
        assert name in host.apt_packages

    # sysctl-setup.yml: the persistence file (D5), the runtime load, both
    # bridge sysctls, and the started/enabled kubelet.
    assert host.remote_files[MODULES_LOAD_PATH] == b"br_netfilter\n"
    assert "br_netfilter" in host.kernel_modules
    for key in BRIDGE_SYSCTL_KEYS:
        assert host.sysctls[key] == 1
    assert host.services["kubelet.service"] == "active"
    assert "kubelet.service" in host.enabled_services

    # control-plane-setup.yml: the rendered kubeadm config carries the
    # fact-derived advertise address, the pod CIDR and the version; the
    # kubeconfig symlink lands under /root (D8).
    config = host.remote_files["/etc/kubernetes/kubeadm-kubelet-config.yaml"].decode()
    assert "advertiseAddress: 192.0.2.10" in config
    assert "podSubnet: 10.244.0.0/16" in config
    assert "kubernetesVersion: stable-1.37" in config
    assert "cgroupDriver: systemd" in config
    assert host.links[f"{ROOT_KUBE_DIR}/config"] == ADMIN_CONF

    # Every act ran exactly once, through its exact rendering.
    assert host.ran_shells == [
        DOCKER_PROBE_COMMAND,
        INIT_SHELL,
        FLANNEL_SHELL,
        TAINT_SHELL,
        JOIN_SHELL,
    ]
    log = host_log(report, "ubuntu")
    assert log["Install Kubernetes package kubelet"].changed
    assert log[HANDLER_NAME].changed
    assert log["Add Kubernetes repository"].changed


async def test_second_pass_changes_nothing(fetches):
    """The migration's idempotence claim, fully quiet.

    Unlike the elasticsearch role there is no stateless tail request here:
    every log entry of the rerun is a no-op -- repo and keyring content-equal
    (the key refetched to compare), packages present, tuning in place, nobody
    notified, config byte-identical, and no init/taint because the bridged
    ``admin.conf`` answers the gate. The CNI and join-token acts re-run but
    are results, not log entries (D4).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"
    bridge(hosts["ubuntu"])
    stamp = hosts["ubuntu"].apt_update_stamp

    second = await run_role(inventory, hosts)
    assert changed_names(second, "ubuntu") == []
    assert hosts["ubuntu"].apt_update_stamp == stamp
    # ``ran_shells`` is cumulative: the rerun adds the probe, the CNI re-apply
    # and the join-token read only -- no init, no taint (admin.conf exists).
    assert hosts["ubuntu"].ran_shells == [
        DOCKER_PROBE_COMMAND,
        INIT_SHELL,
        FLANNEL_SHELL,
        TAINT_SHELL,
        JOIN_SHELL,
        DOCKER_PROBE_COMMAND,
        FLANNEL_SHELL,
        JOIN_SHELL,
    ]
    assert fetches["apt"] == [APT_KEY_URL, APT_KEY_URL]


async def test_package_drift_restarts_kubelet(fetches):
    """The package loop is the role's only notifier: repair yes, restart yes."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    del host.apt_packages["kubelet"]

    second = await run_role(inventory, hosts)
    log = host_log(second, "ubuntu")
    assert log["Install Kubernetes package kubelet"].changed
    assert "kubelet" in host.apt_packages
    assert log[HANDLER_NAME].changed
    assert changed_names(second, "ubuntu") == [
        "Install Kubernetes package kubelet",
        HANDLER_NAME,
    ]


async def test_off_family_host_is_never_touched(fetches):
    """The role has no Alpine branch (upstream ships none): the guard skips.

    The family guard returns before the first yield, so the off-target host
    is in no wave, emits no log line, runs no shell and its stores never
    move.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]
    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert not any(r.host == "web1" for r in report.records)
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.ran_shells == []


async def test_dry_preview_plans_setup_and_parks_at_the_probe(fetches):
    """``dry=True`` plans wave 0 and stops at the docker probe ``act``.

    The fetch *does* run: dry drives the operation generators (whose fact
    gates read the host) and the control-side fetch precedes any descriptor
    inside ``apt.sources_file`` (the elasticsearch dry precedent). Nothing is
    applied: no log, no store movement, no shell.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert fetches["apt"] == [APT_KEY_URL]
    assert _barrier_shape(report) == [(0, ("act", "Check whether running inside docker"))]
    assert _request_waves(report) == set()
    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.remote_files == {}
    assert host.ran_shells == []
    assert "Add Kubernetes repository" in report.tree(show_commands=True)


# --- the gated branches ---------------------------------------------------------


async def test_container_host_skips_the_kernel_tuning(fetches):
    """The docker gate of sysctl-setup.yml (D6): probe succeeds, tuning stays off.

    ``/.dockerenv`` present makes the act answer 0, so the module pair and
    both sysctls are skipped -- but procps and the package quartet still
    install, exactly like the role.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.shell_results[DOCKER_PROBE_COMMAND] = ok()
    report = await run_role(inventory, hosts)

    assert _wave_order(report, 2) == [
        *PACKAGE_NAMES,
        "Ensure procps is installed",
        "Ensure kubelet is started and enabled at boot",
    ]
    assert MODULES_LOAD_PATH not in host.remote_files
    assert host.kernel_modules == {}
    assert host.sysctls == {}


async def test_advertise_address_variable_skips_the_fact(fetches):
    """``apiserver_advertise_address`` set: no ``DefaultIpv4Address`` barrier."""
    inventory = make_inventory(apiserver_advertise_address="203.0.113.5")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [kind for _, kind in _barrier_shape(report)][1] != ("fact", DefaultIpv4Address)
    config = hosts["ubuntu"].remote_files["/etc/kubernetes/kubeadm-kubelet-config.yaml"]
    assert b"advertiseAddress: 203.0.113.5" in config


async def test_missing_default_route_raises(fetches):
    """No default route, no override: the body's own hard error (before init)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].default_ipv4_addr = {}

    with pytest.raises(ValueError, match="no default IPv4"):
        await run_role(inventory, hosts)


async def test_failed_kubeadm_init_raises_command_error(fetches):
    """A non-zero ``kubeadm init`` fails the play like Ansible's ``command``."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].shell_results[INIT_SHELL] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "preflight check error\n",
    }

    with pytest.raises(CommandError, match="kubeadm init"):
        await run_role(inventory, hosts)


async def test_calico_branch(fetches):
    """``pod_network.cni: calico``: the Calico apply, same retry shell (D4)."""
    inventory = make_inventory(pod_network={"cni": "calico", "cidr": "192.168.0.0/16"})
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert ("act", "Configure Calico networking") in [k for _, k in _barrier_shape(report)]
    assert CALICO_SHELL in hosts["ubuntu"].ran_shells
    assert FLANNEL_SHELL not in hosts["ubuntu"].ran_shells
    config = hosts["ubuntu"].remote_files["/etc/kubernetes/kubeadm-kubelet-config.yaml"]
    assert b"podSubnet: 192.168.0.0/16" in config

    bridge(hosts["ubuntu"])
    second = await run_role(inventory, hosts)
    assert changed_names(second, "ubuntu") == []


async def test_weave_branch_probes_then_applies(fetches):
    """Weave's two-step: the ``kubectl version | base64`` probe feeds the URL.

    The act result is data, so the apply command is built *inside* the wave
    from the probe's first stdout line -- the barrier form of the role's
    ``register`` + URL interpolation.
    """
    inventory = make_inventory(pod_network={"cni": "weave"})
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    kinds = [kind for _, kind in _barrier_shape(report)]
    assert kinds[5:7] == [
        ("act", "Get Kubernetes version for Weave installation"),
        ("act", "Configure Weave networking"),
    ]
    apply_shell = f"{KUBE_ENV}kubectl apply -f '{WEAVE_BASE_URL}?k8s-version=dmVyc2lvbgo'"
    assert hosts["ubuntu"].ran_shells.count(apply_shell) == 1


# --- the node branch ------------------------------------------------------------


async def test_node_stream_joins_with_the_variable(fetches):
    """node-setup.yml's shape: no address fact, one join act behind the gate."""
    inventory = make_node_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [
        (0, ("act", "Check whether running inside docker")),
        (1, ("checkpoint", "install done")),
        (2, ("fact", FileExists)),
        (3, ("act", "Join node to Kubernetes control plane")),
    ]
    assert _request_waves(report) == {0, 1, 2}
    assert host.ran_shells == [DOCKER_PROBE_COMMAND, NODE_JOIN_SHELL]
    assert host.sysctls  # the tuning runs on workers too


async def test_node_second_pass_skips_the_join(fetches):
    """The ``creates=`` gate: with ``kubelet.conf`` bridged, the join stays off."""
    inventory = make_node_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    await run_role(inventory, hosts)
    bridge(host, KUBELET_CONF)

    second = await run_role(inventory, hosts)
    assert changed_names(second, "ubuntu") == []
    assert NODE_JOIN_SHELL not in second.tree(show_commands=True)
    assert [kind for _, kind in _barrier_shape(second)] == [
        ("act", "Check whether running inside docker"),
        ("checkpoint", "install done"),
        ("fact", FileExists),
    ]


async def test_node_without_join_command_raises(fetches):
    """D2's contract: a node with no ``join_command`` fails before joining."""
    inventory = make_inventory(role="node")
    hosts = make_hosts(inventory)

    with pytest.raises(ValueError, match="join_command"):
        await run_role(inventory, hosts)


# --- the RedHat branch ----------------------------------------------------------


async def test_redhat_stream_leads_with_the_control_barrier(fetches):
    """setup-RedHat.yml's shape, plus D14's checkpoint-gated makecache.

    The key fetch closes an empty wave 0 (the repo_epel shape); the
    ``repository setup done`` checkpoint reads the key import's change to
    gate ``dnf.makecache`` -- and that gate is what makes the converged
    rerun one wave shorter here than the fresh stream.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, seed_redhat)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "rocky1") == [
        (0, ("control", "fetch_url")),
        (1, ("checkpoint", "repository setup done")),
        (2, ("act", "Check whether running inside docker")),
        (3, ("fact", DefaultIpv4Address)),
        (4, ("checkpoint", "install done")),
        (5, ("fact", FileExists)),
        (6, ("act", "Initialize Kubernetes control plane with kubeadm init")),
        (7, ("act", "Configure Flannel networking")),
        (8, ("act", "Allow pods on control plane")),
        (9, ("act", "Get the kubeadm join command from the Kubernetes control plane")),
    ]
    assert _request_waves(report, "rocky1") == {1, 2, 4, 5, 6, 7}
    assert _wave_order(report, 1, "rocky1") == list(REDHAT_SETUP_NAMES)
    assert _wave_order(report, 2, "rocky1") == [MAKECACHE_NAME]

    bridge(hosts["rocky1"])
    bridge_keyid(hosts["rocky1"])
    second = await run_role(inventory, hosts)
    # No makecache (the key import converged), no handler, no init, no taint.
    assert [kind for _, kind in _barrier_shape(second, "rocky1")] == [
        ("control", "fetch_url"),
        ("checkpoint", "repository setup done"),
        ("act", "Check whether running inside docker"),
        ("fact", DefaultIpv4Address),
        ("checkpoint", "install done"),
        ("fact", FileExists),
        ("act", "Configure Flannel networking"),
        ("act", "Get the kubeadm join command from the Kubernetes control plane"),
    ]
    assert MAKECACHE_NAME not in host_log(second, "rocky1")
    assert _request_waves(second, "rocky1") == {1, 4, 6}
    assert changed_names(second, "rocky1") == []


async def test_redhat_first_pass_imports_key_writes_repo_installs(fetches):
    """The setup tasks end to end: the fetched key through ``dnf.key`` pinned
    to ``K8S_KEY_ID``, the constructed ``.repo``, dnf-side packages.

    Nothing apt-side moves (the shared ``install`` dispatches on family).
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, seed_redhat)
    host = hosts["rocky1"]
    report = await run_role(inventory, hosts)

    assert fetches["files"] == [YUM_KEY_URL]
    assert host.imported_keys == {FAKE_KEY}
    assert len(host.rpm_gpg_keys) == 1  # stub-keyed; bridged to K8S_KEY_ID above
    assert host.remote_files[REPO_FILE] == EXPECTED_REPO_TEXT.encode()
    assert host.file_stats[REPO_FILE]["mode"] == 644

    for name in ("kubelet", "kubectl", "kubeadm", "kubernetes-cni", "procps-ng"):
        assert name in host.packages
    assert host.apt_packages == {}
    assert host.apt_sources == []

    log = host_log(report, "rocky1")
    assert log["Add Kubernetes GPG keys"].changed
    assert log[MAKECACHE_NAME].changed
    assert log[HANDLER_NAME].changed


async def test_redhat_dry_preview_parks_at_the_control_barrier(fetches):
    """The RedHat dry fetches nothing: the body stops *before* any request.

    The first barrier *is* the fetch and ``dry=True`` never runs a barrier,
    so no URL is requested and no wave is planned (the elasticsearch
    precedent).
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, seed_redhat)
    report = await run_role(inventory, hosts, dry=True)

    assert fetches["files"] == []
    assert _barrier_shape(report, "rocky1") == [(0, ("control", "fetch_url"))]
    assert _request_waves(report, "rocky1") == set()
    assert report.merged().log == []
    assert hosts["rocky1"].packages == {}
    assert hosts["rocky1"].remote_files == {}


# --- the variables ----------------------------------------------------------------


async def test_bare_package_strings_bind(fetches):
    """``- kubelet`` shorthand: the before-validator, and the loop follows it."""
    inventory = make_inventory(packages=["kubelet", {"name": "kubeadm", "state": "latest"}])
    hosts = make_hosts(inventory)
    v = resolve_vars(KubernetesVars, "kubernetes", inventory)
    assert v.for_host(hosts["ubuntu"]).packages == (
        KubernetesPackage(name="kubelet"),
        KubernetesPackage(name="kubeadm", state="latest"),
    )

    report = await run_role(inventory, hosts)
    assert _wave_order(report, 2)[:2] == [
        "Install Kubernetes package kubelet",
        "Install Kubernetes package kubeadm",
    ]
    assert "Install Kubernetes package kubectl" not in host_log(report, "ubuntu")


def test_unknown_variable_rejected():
    """The inventory mapping is ``extra=\"forbid\"``: a typo names itself."""
    with pytest.raises(RoleVarsError, match="not_a_var"):
        resolve_vars(KubernetesVars, "kubernetes", make_inventory(not_a_var=True))


def test_bad_enum_rejected():
    with pytest.raises(ValidationError):
        KubernetesVars(role="master")


def test_bad_cni_rejected():
    with pytest.raises(ValidationError):
        KubernetesVars(pod_network={"cni": "cilium"})


def test_every_act_shell_parses_as_shell():
    """Each rendered act shell is grammatical ``sh``, not just a matching string.

    The canned ``shell_results`` keys pin the rendering byte-for-byte, which
    cannot notice that a command is invalid shell. It did happen: the CNI retry
    loop went out bare under the ``env KUBECONFIG=`` prefix, and ``env`` accepts
    a simple command only, so a live run died on
    ``bash: -c: syntax error near unexpected token `do'`` (exit 2). ``sh -n``
    reads the text and executes nothing, so the check stays offline.
    """
    shells = {
        "kubeadm init": INIT_SHELL,
        "flannel apply": FLANNEL_SHELL,
        "calico apply": CALICO_SHELL,
        "weave probe": WEAVE_PROBE_SHELL,
        "control plane taint": TAINT_SHELL,
        "join token read": JOIN_SHELL,
        "node join": NODE_JOIN_SHELL,
    }
    for label, shell in shells.items():
        checked = subprocess.run(
            ["sh", "-n"], input=shell, capture_output=True, text=True, check=False
        )
        assert checked.returncode == 0, f"{label} is not valid shell: {checked.stderr}"


# --- composition -----------------------------------------------------------------


async def test_composing_program_captures_the_outputs(fetches):
    """``yield from scoped(...)`` returns the join command to the parent.

    Both paths matter: the control plane publishes the freshly read join
    command (newline stripped, extra opts appended), the skipped host still
    publishes empty ``KubernetesOutputs`` -- a composing role reads a return
    value, not a log.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(KubernetesVars, "kubernetes", inventory)
    captured: dict[str, KubernetesOutputs] = {}

    def parent(host):
        outputs = yield from scoped("kubernetes", kubernetes(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured["ubuntu"] == KubernetesOutputs(
        join_command=JOIN_OUT.strip(), initialized=False
    )
    assert captured["web1"] == KubernetesOutputs()
    assert "kubernetes" in report.tree(show_commands=True)


# --- tree snapshots ------------------------------------------------------------
#
# Pinned from real simulated runs (the probe-first rule): every line below is
# byte-for-byte what ``report.tree()`` printed, including the deterministic
# content-addressed spool hashes, the two-space padding after the padded log
# names (``Add Kubernetes GPG keys  ``), the upstream double slash in the
# fetched signed-by URL, and the raw multi-line key text the RedHat ``control``
# barrier prints (which leaves a blank line before the next wave).

UBUNTU_DRY_TREE = """(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [changed: 3 package(s) to install]
    ubuntu: Add Kubernetes repository [changed: signing key from https://pkgs.k8s.io/core:/stable:/v1.37/deb//Release.key will be installed at "/etc/apt/keyrings/kubernetes.asc"; apt sources file "/etc/apt/sources.list.d/kubernetes.sources" missing or outdated, will be written; apt update]
    ubuntu: Add Kubernetes apt preferences file to pin a version [changed: content /etc/apt/preferences.d/kubernetes is absent, will install]
    barrier: Check whether running inside docker → unknown until run"""

UBUNTU_FIRST_TREE = """(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install apt-transport-https ca-certificates python3-debian
    ubuntu: Add Kubernetes repository [changed: signing key from https://pkgs.k8s.io/core:/stable:/v1.37/deb//Release.key will be installed at "/etc/apt/keyrings/kubernetes.asc"; apt sources file "/etc/apt/sources.list.d/kubernetes.sources" missing or outdated, will be written; apt update]
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-ef7ba3acce27f19d/sources
        $ sudo sh -c 'mkdir -p /etc/apt/keyrings && cp /tmp/reemote-apt-sources-file-ef7ba3acce27f19d/sources /etc/apt/keyrings/kubernetes.asc && chmod 0644 /etc/apt/keyrings/kubernetes.asc && rm -rf /tmp/reemote-apt-sources-file-ef7ba3acce27f19d'
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-06f9a23b841f5e8e/sources
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-sources-file-06f9a23b841f5e8e/sources /etc/apt/sources.list.d/kubernetes.sources && chmod 0644 /etc/apt/sources.list.d/kubernetes.sources && rm -rf /tmp/reemote-apt-sources-file-06f9a23b841f5e8e'
        $ sudo apt-get update
    ubuntu: Add Kubernetes apt preferences file to pin a version [changed: content /etc/apt/preferences.d/kubernetes is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-0abc953b9b939fb2/content
        $ sudo sh -c 'mkdir -p /etc/apt/preferences.d && cp /tmp/reemote-install-0abc953b9b939fb2/content /etc/apt/preferences.d/kubernetes && chown root:root /etc/apt/preferences.d/kubernetes && chmod 644 /etc/apt/preferences.d/kubernetes && rm -rf /tmp/reemote-install-0abc953b9b939fb2'
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 1
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 2
    ubuntu: Install Kubernetes package kubelet [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubelet
    ubuntu: Install Kubernetes package kubectl [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubectl
    ubuntu: Install Kubernetes package kubeadm [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubeadm
    ubuntu: Install Kubernetes package kubernetes-cni [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubernetes-cni
    ubuntu: Ensure procps is installed [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install procps
    ubuntu: Persist br_netfilter module load [changed: content /etc/modules-load.d/br_netfilter.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e11df68ed09f3183/content
        $ sudo sh -c 'mkdir -p /etc/modules-load.d && cp /tmp/reemote-install-e11df68ed09f3183/content /etc/modules-load.d/br_netfilter.conf && chown root:root /etc/modules-load.d/br_netfilter.conf && chmod 644 /etc/modules-load.d/br_netfilter.conf && rm -rf /tmp/reemote-install-e11df68ed09f3183'
    ubuntu: Ensure module br_netfilter is loaded [changed: module br_netfilter not loaded, will load]
        $ sudo modprobe -a br_netfilter
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [changed: net.bridge.bridge-nf-call-iptables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-iptables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-iptables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [changed: net.bridge.bridge-nf-call-ip6tables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-ip6tables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-ip6tables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    ubuntu: Ensure kubelet is started and enabled at boot [changed: kubelet.service not running (None), will start; kubelet.service not enabled, will enable]
        $ sudo systemctl start kubelet.service
        $ sudo systemctl enable kubelet.service
    barrier: install done → 1 host notified
  wave 3
    ubuntu: Restart kubelet (handler) [changed: kubelet.service already running; kubelet.service will restart]
        $ sudo systemctl restart kubelet.service
    barrier: FileExists → False
  wave 4
    ubuntu: Create the directory for the kubernetes_config_file [changed: /etc/kubernetes missing, will create]
        $ sudo mkdir -p /etc/kubernetes
    ubuntu: Deploy the config-file for kubeadm and kubelet [changed: content /etc/kubernetes/kubeadm-kubelet-config.yaml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-720bb888a9505b49/content
        $ sudo sh -c 'mkdir -p /etc/kubernetes && cp /tmp/reemote-install-720bb888a9505b49/content /etc/kubernetes/kubeadm-kubelet-config.yaml && chown root:root /etc/kubernetes/kubeadm-kubelet-config.yaml && chmod 644 /etc/kubernetes/kubeadm-kubelet-config.yaml && rm -rf /tmp/reemote-install-720bb888a9505b49'
    barrier: Initialize Kubernetes control plane with kubeadm init → {'exit_status': 0, 'stdout': 'Your Kubernetes control-plane has initialized\\n', 'stderr': ''}
  wave 5
    ubuntu: Ensure .kube directory exists [changed: /root/.kube missing, will create]
        $ sudo mkdir -p /root/.kube
        $ sudo chmod 755 /root/.kube
    ubuntu: Symlink the kubectl admin.conf to ~/.kube/config [changed: /root/.kube/config missing, will create]
        $ sudo ln -s /etc/kubernetes/admin.conf /root/.kube/config
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\\n', 'stderr': ''}
  wave 6
    barrier: Allow pods on control plane → {'exit_status': 0, 'stdout': 'node/ubuntu untainted\\n', 'stderr': ''}
  wave 7
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\\n', 'stderr': ''}"""

UBUNTU_SECOND_TREE = """(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [no change: all packages present]
    ubuntu: Add Kubernetes repository [no change: apt sources file "/etc/apt/sources.list.d/kubernetes.sources" is already configured]
    ubuntu: Add Kubernetes apt preferences file to pin a version [no change: content already up to date (/etc/apt/preferences.d/kubernetes)]
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 1
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 2
    ubuntu: Install Kubernetes package kubelet [no change: all packages present]
    ubuntu: Install Kubernetes package kubectl [no change: all packages present]
    ubuntu: Install Kubernetes package kubeadm [no change: all packages present]
    ubuntu: Install Kubernetes package kubernetes-cni [no change: all packages present]
    ubuntu: Ensure procps is installed [no change: all packages present]
    ubuntu: Persist br_netfilter module load [no change: content already up to date (/etc/modules-load.d/br_netfilter.conf)]
    ubuntu: Ensure module br_netfilter is loaded [no change: module br_netfilter is loaded]
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [no change: net.bridge.bridge-nf-call-iptables already set to 1 at runtime; /etc/sysctl.conf already up to date for net.bridge.bridge-nf-call-iptables]
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [no change: net.bridge.bridge-nf-call-ip6tables already set to 1 at runtime; /etc/sysctl.conf already up to date for net.bridge.bridge-nf-call-ip6tables]
    ubuntu: Ensure kubelet is started and enabled at boot [no change: kubelet.service already running; kubelet.service already enabled]
    barrier: install done → 0 hosts notified
  wave 3
    barrier: FileExists → True
  wave 4
    ubuntu: Create the directory for the kubernetes_config_file [no change: directory /etc/kubernetes already exists]
    ubuntu: Deploy the config-file for kubeadm and kubelet [no change: content already up to date (/etc/kubernetes/kubeadm-kubelet-config.yaml)]
    ubuntu: Ensure .kube directory exists [no change: directory /root/.kube already exists]
    ubuntu: Symlink the kubectl admin.conf to ~/.kube/config [no change: link /root/.kube/config already exists]
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\\n', 'stderr': ''}
  wave 5
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\\n', 'stderr': ''}"""

REDHAT_DRY_TREE = """(root)
  wave 0
    barrier: fetch_url → unknown until run"""

REDHAT_FIRST_TREE = """(root)
  wave 0
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
kubernetes-canned-armored-key
-----END PGP PUBLIC KEY BLOCK-----

  wave 1
    rocky1: Ensure Kubernetes repository exists [changed: repo file /etc/yum.repos.d/kubernetes.repo missing or differs from the desired content]
        $ scp <repo file> -> /tmp/reemote-dnf-repo-cd453f1330fc2eea/repo
        $ sudo sh -c 'mkdir -p /etc/yum.repos.d && cp /tmp/reemote-dnf-repo-cd453f1330fc2eea/repo /etc/yum.repos.d/kubernetes.repo && chmod 0644 /etc/yum.repos.d/kubernetes.repo && rm -rf /tmp/reemote-dnf-repo-cd453f1330fc2eea'
    rocky1: Add Kubernetes GPG keys  [changed: import GPG key from <stream>]
        $ scp <stream> -> /tmp/reemote-dnf-key-1ded2fb6ffd2b7f2/key.gpg
        $ sudo sh -c 'rpm --import /tmp/reemote-dnf-key-1ded2fb6ffd2b7f2/key.gpg && rm -rf /tmp/reemote-dnf-key-1ded2fb6ffd2b7f2'
    barrier: repository setup done → 1 host notified
  wave 2
    rocky1: Make cache if Kubernetes GPG key changed [changed: dnf makecache (kubernetes)]
        $ sudo dnf -y makecache '--disablerepo=*' --enablerepo=kubernetes
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 3
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 4
    rocky1: Install Kubernetes package kubelet [changed: 1 package(s) to install]
        $ sudo dnf install -y kubelet
    rocky1: Install Kubernetes package kubectl [changed: 1 package(s) to install]
        $ sudo dnf install -y kubectl
    rocky1: Install Kubernetes package kubeadm [changed: 1 package(s) to install]
        $ sudo dnf install -y kubeadm
    rocky1: Install Kubernetes package kubernetes-cni [changed: 1 package(s) to install]
        $ sudo dnf install -y kubernetes-cni
    rocky1: Ensure procps is installed [changed: 1 package(s) to install]
        $ sudo dnf install -y procps-ng
    rocky1: Persist br_netfilter module load [changed: content /etc/modules-load.d/br_netfilter.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e11df68ed09f3183/content
        $ sudo sh -c 'mkdir -p /etc/modules-load.d && cp /tmp/reemote-install-e11df68ed09f3183/content /etc/modules-load.d/br_netfilter.conf && chown root:root /etc/modules-load.d/br_netfilter.conf && chmod 644 /etc/modules-load.d/br_netfilter.conf && rm -rf /tmp/reemote-install-e11df68ed09f3183'
    rocky1: Ensure module br_netfilter is loaded [changed: module br_netfilter not loaded, will load]
        $ sudo modprobe -a br_netfilter
    rocky1: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [changed: net.bridge.bridge-nf-call-iptables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-iptables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-iptables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    rocky1: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [changed: net.bridge.bridge-nf-call-ip6tables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-ip6tables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-ip6tables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    rocky1: Ensure kubelet is started and enabled at boot [changed: kubelet.service not running (None), will start; kubelet.service not enabled, will enable]
        $ sudo systemctl start kubelet.service
        $ sudo systemctl enable kubelet.service
    barrier: install done → 1 host notified
  wave 5
    rocky1: Restart kubelet (handler) [changed: kubelet.service already running; kubelet.service will restart]
        $ sudo systemctl restart kubelet.service
    barrier: FileExists → False
  wave 6
    rocky1: Create the directory for the kubernetes_config_file [changed: /etc/kubernetes missing, will create]
        $ sudo mkdir -p /etc/kubernetes
    rocky1: Deploy the config-file for kubeadm and kubelet [changed: content /etc/kubernetes/kubeadm-kubelet-config.yaml is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-720bb888a9505b49/content
        $ sudo sh -c 'mkdir -p /etc/kubernetes && cp /tmp/reemote-install-720bb888a9505b49/content /etc/kubernetes/kubeadm-kubelet-config.yaml && chown root:root /etc/kubernetes/kubeadm-kubelet-config.yaml && chmod 644 /etc/kubernetes/kubeadm-kubelet-config.yaml && rm -rf /tmp/reemote-install-720bb888a9505b49'
    barrier: Initialize Kubernetes control plane with kubeadm init → {'exit_status': 0, 'stdout': 'Your Kubernetes control-plane has initialized\\n', 'stderr': ''}
  wave 7
    rocky1: Ensure .kube directory exists [changed: /root/.kube missing, will create]
        $ sudo mkdir -p /root/.kube
        $ sudo chmod 755 /root/.kube
    rocky1: Symlink the kubectl admin.conf to ~/.kube/config [changed: /root/.kube/config missing, will create]
        $ sudo ln -s /etc/kubernetes/admin.conf /root/.kube/config
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\\n', 'stderr': ''}
  wave 8
    barrier: Allow pods on control plane → {'exit_status': 0, 'stdout': 'node/ubuntu untainted\\n', 'stderr': ''}
  wave 9
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\\n', 'stderr': ''}"""

REDHAT_SECOND_TREE = """(root)
  wave 0
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
kubernetes-canned-armored-key
-----END PGP PUBLIC KEY BLOCK-----

  wave 1
    rocky1: Ensure Kubernetes repository exists [no change: repo file already up to date (/etc/yum.repos.d/kubernetes.repo)]
    rocky1: Add Kubernetes GPG keys  [no change: GPG key 9a296436 already in the rpm keyring]
    barrier: repository setup done → 0 hosts notified
  wave 2
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 3
    barrier: DefaultIpv4Address → {'address': '192.0.2.10', 'interface': 'eth0', 'gateway': '192.0.2.1'}
  wave 4
    rocky1: Install Kubernetes package kubelet [no change: all packages present]
    rocky1: Install Kubernetes package kubectl [no change: all packages present]
    rocky1: Install Kubernetes package kubeadm [no change: all packages present]
    rocky1: Install Kubernetes package kubernetes-cni [no change: all packages present]
    rocky1: Ensure procps is installed [no change: all packages present]
    rocky1: Persist br_netfilter module load [no change: content already up to date (/etc/modules-load.d/br_netfilter.conf)]
    rocky1: Ensure module br_netfilter is loaded [no change: module br_netfilter is loaded]
    rocky1: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [no change: net.bridge.bridge-nf-call-iptables already set to 1 at runtime; /etc/sysctl.conf already up to date for net.bridge.bridge-nf-call-iptables]
    rocky1: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [no change: net.bridge.bridge-nf-call-ip6tables already set to 1 at runtime; /etc/sysctl.conf already up to date for net.bridge.bridge-nf-call-ip6tables]
    rocky1: Ensure kubelet is started and enabled at boot [no change: kubelet.service already running; kubelet.service already enabled]
    barrier: install done → 0 hosts notified
  wave 5
    barrier: FileExists → True
  wave 6
    rocky1: Create the directory for the kubernetes_config_file [no change: directory /etc/kubernetes already exists]
    rocky1: Deploy the config-file for kubeadm and kubelet [no change: content already up to date (/etc/kubernetes/kubeadm-kubelet-config.yaml)]
    rocky1: Ensure .kube directory exists [no change: directory /root/.kube already exists]
    rocky1: Symlink the kubectl admin.conf to ~/.kube/config [no change: link /root/.kube/config already exists]
    barrier: Configure Flannel networking → {'exit_status': 0, 'stdout': 'namespace/kube-flannel created\\n', 'stderr': ''}
  wave 7
    barrier: Get the kubeadm join command from the Kubernetes control plane → {'exit_status': 0, 'stdout': 'kubeadm join 192.0.2.10:6443 --token 1qz2w3.abcdefghijklmn --discovery-token-ca-cert-hash sha256:0f0f0f0f0f0f0f0f\\n', 'stderr': ''}"""

NODE_FIRST_TREE = """(root)
  wave 0
    ubuntu: Ensure Kubernetes dependencies are installed [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install apt-transport-https ca-certificates python3-debian
    ubuntu: Add Kubernetes repository [changed: signing key from https://pkgs.k8s.io/core:/stable:/v1.37/deb//Release.key will be installed at "/etc/apt/keyrings/kubernetes.asc"; apt sources file "/etc/apt/sources.list.d/kubernetes.sources" missing or outdated, will be written; apt update]
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-ef7ba3acce27f19d/sources
        $ sudo sh -c 'mkdir -p /etc/apt/keyrings && cp /tmp/reemote-apt-sources-file-ef7ba3acce27f19d/sources /etc/apt/keyrings/kubernetes.asc && chmod 0644 /etc/apt/keyrings/kubernetes.asc && rm -rf /tmp/reemote-apt-sources-file-ef7ba3acce27f19d'
        $ scp <deb822 sources> -> /tmp/reemote-apt-sources-file-06f9a23b841f5e8e/sources
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp /tmp/reemote-apt-sources-file-06f9a23b841f5e8e/sources /etc/apt/sources.list.d/kubernetes.sources && chmod 0644 /etc/apt/sources.list.d/kubernetes.sources && rm -rf /tmp/reemote-apt-sources-file-06f9a23b841f5e8e'
        $ sudo apt-get update
    ubuntu: Add Kubernetes apt preferences file to pin a version [changed: content /etc/apt/preferences.d/kubernetes is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-0abc953b9b939fb2/content
        $ sudo sh -c 'mkdir -p /etc/apt/preferences.d && cp /tmp/reemote-install-0abc953b9b939fb2/content /etc/apt/preferences.d/kubernetes && chown root:root /etc/apt/preferences.d/kubernetes && chmod 644 /etc/apt/preferences.d/kubernetes && rm -rf /tmp/reemote-install-0abc953b9b939fb2'
    barrier: Check whether running inside docker → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 1
    ubuntu: Install Kubernetes package kubelet [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubelet
    ubuntu: Install Kubernetes package kubectl [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubectl
    ubuntu: Install Kubernetes package kubeadm [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubeadm
    ubuntu: Install Kubernetes package kubernetes-cni [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install kubernetes-cni
    ubuntu: Ensure procps is installed [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install procps
    ubuntu: Persist br_netfilter module load [changed: content /etc/modules-load.d/br_netfilter.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e11df68ed09f3183/content
        $ sudo sh -c 'mkdir -p /etc/modules-load.d && cp /tmp/reemote-install-e11df68ed09f3183/content /etc/modules-load.d/br_netfilter.conf && chown root:root /etc/modules-load.d/br_netfilter.conf && chmod 644 /etc/modules-load.d/br_netfilter.conf && rm -rf /tmp/reemote-install-e11df68ed09f3183'
    ubuntu: Ensure module br_netfilter is loaded [changed: module br_netfilter not loaded, will load]
        $ sudo modprobe -a br_netfilter
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-iptables) [changed: net.bridge.bridge-nf-call-iptables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-iptables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-iptables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    ubuntu: Let iptables see bridged traffic (net.bridge.bridge-nf-call-ip6tables) [changed: net.bridge.bridge-nf-call-ip6tables not set to 1 at runtime, will apply; /etc/sysctl.conf missing or differs for net.bridge.bridge-nf-call-ip6tables, will write]
        $ sudo sysctl -w net.bridge.bridge-nf-call-ip6tables=1
        $ scp <sysctl conf> -> /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-sysctl-4bac2aa6ea0d0640/sysctl.conf /etc/sysctl.conf && chown root:root /etc/sysctl.conf && chmod 0644 /etc/sysctl.conf && (! command -v restorecon >/dev/null 2>&1 || restorecon /etc/sysctl.conf) && rm -rf /tmp/reemote-sysctl-4bac2aa6ea0d0640'
        $ sudo sysctl -p /etc/sysctl.conf
    ubuntu: Ensure kubelet is started and enabled at boot [changed: kubelet.service not running (None), will start; kubelet.service not enabled, will enable]
        $ sudo systemctl start kubelet.service
        $ sudo systemctl enable kubelet.service
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart kubelet (handler) [changed: kubelet.service already running; kubelet.service will restart]
        $ sudo systemctl restart kubelet.service
    barrier: FileExists → False
  wave 3
    barrier: Join node to Kubernetes control plane → {'exit_status': 0, 'stdout': 'This node has joined the cluster\\n', 'stderr': ''}"""


async def test_ubuntu_tree_snapshot(fetches):
    """The whole Ubuntu control plane as three trees: dry plan, fresh run, rerun.

    The dry tree plans wave 0 and parks at the docker probe; the fresh tree
    rides the handler wave and the ``kubeadm init``; the rerun has collapsed
    to six waves -- no init, no taint, no handler -- with every entry quiet.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)

    dry = await run_role(inventory, hosts, dry=True)
    assert dry.tree(show_commands=True) == UBUNTU_DRY_TREE

    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == UBUNTU_FIRST_TREE

    bridge(hosts["ubuntu"])
    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_SECOND_TREE


async def test_redhat_tree_snapshot(fetches):
    """The RedHat stream as three trees, control barrier first.

    Wave 0 is the raw fetched key text (empty of requests, the repo_epel
    shape); the fresh run adds the makecache wave 2; the rerun drops it --
    and the init, taint and handler waves -- to eight quiet waves.
    """
    inventory = make_redhat_inventory()
    hosts = make_hosts(inventory, seed_redhat)

    dry = await run_role(inventory, hosts, dry=True)
    assert dry.tree(show_commands=True) == REDHAT_DRY_TREE

    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == REDHAT_FIRST_TREE

    bridge(hosts["rocky1"])
    bridge_keyid(hosts["rocky1"])
    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == REDHAT_SECOND_TREE


async def test_node_tree_snapshot(fetches):
    """The node branch as one tree: no address fact, the join act last."""
    inventory = make_node_inventory()
    hosts = make_hosts(inventory)

    report = await run_role(inventory, hosts)
    assert report.tree(show_commands=True) == NODE_FIRST_TREE
