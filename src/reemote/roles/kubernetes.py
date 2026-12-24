# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Kubernetes role (migrated from ``geerlingguy.kubernetes``).
#
# Installs and bootstraps a single Kubernetes cluster node on Ubuntu and RedHat
# hosts: the pkgs.k8s.io repository (a deb822 source with the Release.key and an
# apt version pin, or a dnf repo with the repomd GPG key and a change-gated
# makecache), the ``kubernetes_packages`` quartet, the kernel tuning
# ``sysctl-setup.yml`` performs (procps, the ``br_netfilter`` module and its
# persistence, the two bridge sysctls), the ``kubelet`` service, then either
# the control plane (the rendered kubeadm/kubelet config file, ``kubeadm
# init``, the ``~/.kube`` symlink, the CNI manifest apply and the join token)
# or the worker join. :func:`kubernetes` is the whole task list, and
# :class:`KubernetesVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``kubernetes`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- exactly the
# families the Ansible role supports (``setup-Debian.yml``/``setup-RedHat.yml``,
# ``vars/Debian.yml``/``vars/RedHat.yml`` and the CI matrix); the role ships no
# Alpine support, so an Alpine (or plain Debian-family) host is outside the
# chosen scope and stays silent (D1).
#
# The control-plane stream on Ubuntu is (the node stream drops everything from
# the ``kubeadm init`` act on, and the wave count is host-dependent because
# barriers are gated):
#
# 0. :func:`setup_repositories` -- the dependency packages, the repository and
#    (Ubuntu) the apt pin, or (RedHat) the key fetch that leads the stage as a
#    ``control`` barrier -- closed by the ``checkpoint("repository setup
#    done")`` (RedHat only) or the docker probe.
# 1. (RedHat) the conditional ``dnf.makecache``, closed by the docker-probe
#    ``act`` barrier (D14).
# 2. :func:`install` -- the package loop, the kernel tuning and the kubelet
#    service -- closed by ``checkpoint("install done")``.
# 3. :func:`handler` -- ``restart kubelet``, only on the notified hosts.
# 4. the control-plane files (config directory + rendered kubeadm config),
#    closed by the ``kubeadm init`` act; the kubeconfig pair, closed by the CNI
#    act(s); the taint and join-token acts, one barrier each.
#
# The reads the Ansible play took between tasks -- the ``stat`` of
# ``admin.conf``, the virtualization probe, the join-token ``command``, the
# weave ``kubectl version`` probe and the default-IPv4 fact -- are barriers
# now, so every gated command is built inside the body from what the barrier
# returned.
#
# :func:`kubernetes` returns :class:`KubernetesOutputs` on every path,
# including the family guard's early return, because a composing role captures
# it with ``out = yield from scoped("kubernetes", kubernetes(v))(host)`` to
# feed the join command to its node hosts (design doc sections 9 and 10.5).
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the host-family guard is the body's opening ``if``; hosts outside
#   ``"Ubuntu"``/``"RedHat"`` emit no requests, no barriers and no log lines.
#   The inventory family ``"Ubuntu"`` covers the role's ``Debian`` *OS family*
#   path; a Debian (non-Ubuntu) host is out of the agreed scope.
# * **D2** the play's cross-host ``set_fact``/``delegate_to`` fan of the join
#   command (the control plane reads ``kubeadm token create --print-join-
#   command`` and delegates it to every host) has no analogue in a per-host
#   library deploy. The node mode reads the command from the new
#   :attr:`KubernetesVars.join_command` field, and the control plane publishes
#   it as :attr:`KubernetesOutputs.join_command` for a composing program to
#   bind -- the composition pattern of design doc section 10.4.
# * **D3** the ``restart kubelet`` handler runs right after the install wave,
#   not at play end: a checkpoint must immediately follow the stage it reports
#   on, so the notification is read before the control-plane stage begins.
#   Restarting kubelet before ``kubeadm init`` is harmless -- init starts it
#   again.
# * **D4** the CNI ``until``/``retries: 12``/``delay: 5`` loop becomes one
#   shell-internal retry loop per ``act`` barrier (twelve attempts, five
#   seconds apart), and the ``changed_when: "'created' in stdout"`` is lost --
#   an act result is data, not a request, so it never enters an apply report.
#   The loop is a compound command, so it rides an ``sh -c`` carrier: the
#   ``env`` prefix of D8 accepts one simple command only.
# * **D5** ``modprobe persistent: present`` (which writes
#   ``/etc/modules-load.d/ansible.conf``) becomes a ``files.install`` of the
#   same content to ``/etc/modules-load.d/br_netfilter.conf`` plus
#   :func:`~reemote.modules.server.modprobe` -- reemote's modprobe owns only
#   the runtime load.
# * **D6** ``ansible_virtualization_type == "docker"`` becomes an ``act`` of
#   ``test -f /.dockerenv``: reemote ships no virtualization fact, and the
#   docker file is the gate's only practical trigger on the target families.
# * **D7** the procps/sysctl gate ``distribution != 'Debian' or major < 10`` is
#   statically true on both target families (their ``ansible_facts.distribution``
#   is ``Ubuntu``/``RedHat``, never ``Debian``), so procps installs
#   unconditionally and no ``LinuxDistribution`` barrier is needed.
# * **D8** ``~/.kube`` anchors to ``/root/.kube`` and every ``kubectl`` act
#   carries ``KUBECONFIG=/etc/kubernetes/admin.conf``: reemote's elevation
#   never changes ``HOME``, so the role's ``~`` and the root kubeconfig
#   default both become explicit.
# * **D9** the ``debug`` task that prints ``kubeadm init`` stdout at verbosity
#   2 is dropped: the act result is in the report, and reemote has no
#   verbosity-gated control-side print.
# * **D10** the ``mode: 0644`` on the ``~/.kube/config`` *symlink* is dropped
#   -- :func:`~reemote.modules.files.link` owns no mode (a symlink's mode is
#   always ``0777`` and meaningless).
# * **D11** ``state: latest`` always reports a change on RedHat: dnf has no
#   upgradable fact yet; ``apt.packages(latest=True)`` is fact-gated. The
#   default ``present`` converges on both families.
# * **D12** the two ``kubeadm init`` tasks (with and without
#   ``--ignore-preflight-errors``) collapse into one command builder: an empty
#   :attr:`KubernetesVars.ignore_preflight_errors` omits the flag (Ansible's
#   ``is defined`` gate becomes a truthiness gate, since a typed field is
#   always defined).
# * **D13** the separate ``apt: update_cache`` task (gated on the repo change)
#   becomes ``apt.sources_file(update_cache=True)``, whose refresh is yielded
#   only on a real sources change -- the same gate, one request.
# * **D14** RedHat's ``makecache`` is gated on a dedicated checkpoint reading
#   the ``"Add Kubernetes GPG keys"`` request's change, because a
#   :func:`~reemote.modules.dnf.key` import with a pinned keyid is the only
#   stateful part of the repo stage (the repo file write is content-gated).
# * ``kubernetes_kubelet_extra_args`` (its ``kubelet-setup.yml`` branch is
#   deprecated upstream) and ``kubernetes_version_rhel_package`` (unused by any
#   task upstream) are carried as inert fields, documented rather than dropped.
# * ``kubenetes_config_kubelet_apiversion`` -- the upstream default's typo -- is
#   the correctly spelled field
#   :attr:`KubernetesVars.config_kubelet_apiversion`.
# """

import io
import shlex
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts, service_handler
from ..hosts import CommandError, Host
from ..modules import apt, dnf, files, server, sysctl, systemd
from ..modules.files import FileExists
from ..modules.hardware import DefaultIpv4Address
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, control, fact

# --- role constants (defaults/main.yml + vars/<OS>.yml, both target families) ---

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: The repository id both ``setup-*.yml`` files name it (the deb822 file base
#: name and the ``[kubernetes]`` dnf section).
REPO_NAME = "kubernetes"

#: The stat target of main.yml's init check, the ``kubectl`` kubeconfig (D8),
#: and the node ``creates=`` gate.
ADMIN_CONF = "/etc/kubernetes/admin.conf"
KUBELET_CONF = "/etc/kubernetes/kubelet.conf"

#: ``setup-Debian.yml``'s two fixed paths: the deb822 pin lands here, the
#: dependency quartet is the role's own list.
APT_PREFERENCES_PATH = "/etc/apt/preferences.d/kubernetes"
DEBIAN_DEPENDENCIES = ("apt-transport-https", "ca-certificates", "python3-debian")

#: ``sysctl-setup.yml``'s module and its persistence file (D5), and the two
#: bridge sysctls, in the role's loop order.
MODULES_LOAD_PATH = "/etc/modules-load.d/br_netfilter.conf"
BR_NETFILTER_MODULE = "br_netfilter"
BRIDGE_SYSCTL_KEYS = (
    "net.bridge.bridge-nf-call-iptables",
    "net.bridge.bridge-nf-call-ip6tables",
)

#: ``vars/Debian.yml`` / ``vars/RedHat.yml`` ``procps_package``.
PROCPS_DEBIAN = "procps"
PROCPS_REDHAT = "procps-ng"

#: The pinned short id of the pkgs.k8s.io signing key (fingerprint
#: ``DE15B14486CD377B9E876E1A234654DA9A296436``, verified identical across the
#: v1.29--v1.37 channels), making the rpm import idempotent.
K8S_KEY_ID = "9a296436"

#: ``control-plane-setup.yml``'s ``~/.kube`` directory, anchored to root (D8).
ROOT_KUBE_DIR = "/root/.kube"

#: The CNI manifest URLs the role defaults name.
FLANNEL_MANIFEST = "https://github.com/flannel-io/flannel/releases/latest/download/kube-flannel.yml"
CALICO_MANIFEST = "https://projectcalico.docs.tigera.io/manifests/calico.yaml"
WEAVE_BASE_URL = "https://cloud.weave.works/k8s/net"

#: ``until``/``retries``/``delay`` of the CNI tasks, rendered into the retry
#: loop shell (D4).
CNI_RETRIES = 12
CNI_RETRY_DELAY = 5

#: The docker gate of ``sysctl-setup.yml`` (D6).
DOCKER_PROBE_COMMAND = "test -f /.dockerenv"

#: The ungated control-plane reads.
JOIN_TOKEN_COMMAND = "kubeadm token create --print-join-command"
TAINT_COMMAND = "kubectl taint nodes --all node-role.kubernetes.io/control-plane-"

#: ``templates/kubeadm-kubelet-config.j2``, verbatim (the upstream typo in
#: ``kubenetes_config_kubelet_apiversion`` is part of the template's context
#: names, reproduced by :func:`render_kubeadm_config`).
KUBEADM_TEMPLATE = """---
apiVersion: kubeadm.k8s.io/{{ kubernetes_config_kubeadm_apiversion }}
kind: InitConfiguration
{{ kubernetes_config_init_configuration | to_nice_yaml }}
---
apiVersion: kubeadm.k8s.io/{{ kubernetes_config_kubeadm_apiversion }}
kind: ClusterConfiguration
{{ kubernetes_config_cluster_configuration | to_nice_yaml }}
{% if kubernetes_config_kubelet_configuration|length > 0 %}
---
apiVersion: kubelet.config.k8s.io/{{ kubenetes_config_kubelet_apiversion }}
kind: KubeletConfiguration
{{ kubernetes_config_kubelet_configuration | to_nice_yaml }}
{% endif %}
{% if kubernetes_config_kube_proxy_configuration|length > 0 %}
---
apiVersion: kubeproxy.config.k8s.io/{{ kubernetes_config_kubeproxy_apiversion }}
kind: KubeProxyConfiguration
{{ kubernetes_config_kube_proxy_configuration | to_nice_yaml }}
{% endif %}
"""


# --- variables ---------------------------------------------------------------


class KubernetesPackage(BaseModel):
    """One ``kubernetes_packages`` item: a name and a package state.

    A bare string item (Ansible allows ``- kubelet`` as shorthand for
    ``- name: kubelet``) is coerced by the before-validator, matching the
    task's ``item.name | default(item)``. The model is frozen so it stays
    hashable inside :class:`KubernetesVars`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    state: Literal["present", "latest", "absent"] = "present"

    @model_validator(mode="before")
    @classmethod
    def _from_bare_name(cls, data: Any) -> Any:
        """Accept ``"kubelet"`` wherever the role accepts a bare string."""
        if isinstance(data, str):
            return {"name": data}
        return data


class KubernetesPodNetwork(BaseModel):
    """``kubernetes_pod_network``: the CNI choice and the pod CIDR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cni: Literal["flannel", "calico", "weave"] = "flannel"
    cidr: str = "10.244.0.0/16"


class KubernetesVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``kubernetes`` role mapping, so ``version`` there sets
    :attr:`version`. Every Ansible default is carried over, including the two
    inert ones (:attr:`kubelet_extra_args`, :attr:`version_rhel_package`).
    The free-form config blocks stay plain dicts because they only ever reach
    the control-side renderer, never an :func:`~reemote.core.op` argument.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``kubernetes_packages``: one request per item, each notifying the
    #: ``restart kubelet`` handler (D3).
    packages: tuple[KubernetesPackage, ...] = (
        KubernetesPackage(name="kubelet"),
        KubernetesPackage(name="kubectl"),
        KubernetesPackage(name="kubeadm"),
        KubernetesPackage(name="kubernetes-cni"),
    )
    #: ``kubernetes_version``: the minor version the repo URLs and the apt pin
    #: are built from.
    version: str = "1.37"
    #: ``kubernetes_version_rhel_package``: inert -- no task reads it upstream.
    version_rhel_package: str = "1.37"
    #: ``kubernetes_role``: this host's part in the cluster. A ``node`` host
    #: joins with :attr:`join_command` (D2).
    role: Literal["control_plane", "node"] = "control_plane"
    #: ``kubernetes_kubelet_extra_args``: inert -- its ``kubelet-setup.yml``
    #: branch is deprecated upstream and out of the migrated scope.
    kubelet_extra_args: str = ""
    #: ``kubernetes_kubeadm_init_extra_opts``: appended to the init command.
    kubeadm_init_extra_opts: str = ""
    #: ``kubernetes_join_command_extra_opts``: appended to the control plane's
    #: published join command and to the node's :attr:`join_command`.
    join_command_extra_opts: str = ""
    #: NEW (D2): the full ``kubeadm token create --print-join-command`` output
    #: a ``node`` host runs; empty on a node is a hard error. Capture it from
    #: a control plane's :attr:`KubernetesOutputs.join_command`.
    join_command: str = ""
    #: ``kubernetes_allow_pods_on_control_plane``.
    allow_pods_on_control_plane: bool = True
    #: ``kubernetes_pod_network``.
    pod_network: KubernetesPodNetwork = KubernetesPodNetwork()
    #: ``kubernetes_kubeadm_kubelet_config_file_path``.
    kubeadm_kubelet_config_file_path: str = "/etc/kubernetes/kubeadm-kubelet-config.yaml"
    #: ``kubernetes_config_kubeadm_apiversion``.
    config_kubeadm_apiversion: str = "v1beta4"
    #: ``kubenetes_config_kubelet_apiversion`` (the upstream default is
    #: misspelled; the field is not -- see the module docstring).
    config_kubelet_apiversion: str = "v1beta1"
    #: ``kubernetes_config_kubeproxy_apiversion``.
    config_kubeproxy_apiversion: str = "v1alpha1"
    #: ``kubernetes_config_kubelet_configuration``.
    config_kubelet_configuration: dict[str, Any] = {"cgroupDriver": "systemd"}
    #: ``kubernetes_config_init_configuration``; empty builds the default
    #: ``localAPIEndpoint.advertiseAddress`` block from the fact or override.
    config_init_configuration: dict[str, Any] = {}
    #: ``kubernetes_config_cluster_configuration``; empty builds the default
    #: ``networking.podSubnet``/``kubernetesVersion`` block.
    config_cluster_configuration: dict[str, Any] = {}
    #: ``kubernetes_config_kube_proxy_configuration``.
    config_kube_proxy_configuration: dict[str, Any] = {}
    #: ``kubernetes_apiserver_advertise_address``; empty reads the
    #: ``DefaultIpv4Address`` fact (control-plane hosts only).
    apiserver_advertise_address: str = ""
    #: ``kubernetes_version_kubeadm``; empty derives ``stable-{version}``
    #: (Jinja can interpolate a variable, a typed default cannot).
    version_kubeadm: str = ""
    #: ``kubernetes_ignore_preflight_errors``; empty omits the flag (D12).
    ignore_preflight_errors: str = "all"
    #: ``kubernetes_apt_release_channel``.
    apt_release_channel: str = "stable"
    #: ``kubernetes_apt_repository``; empty derives the pkgs.k8s.io URL.
    apt_repository: str = ""
    #: ``kubernetes_yum_base_url``; empty derives the pkgs.k8s.io URL.
    yum_base_url: str = ""
    #: ``kubernetes_yum_gpg_key``; empty derives it from the *version* (not
    #: from :attr:`yum_base_url`, exactly as the upstream default does).
    yum_gpg_key: str = ""
    #: ``kubernetes_yum_gpg_check`` / ``kubernetes_yum_repo_gpg_check``.
    yum_gpg_check: bool = True
    yum_repo_gpg_check: bool = True
    #: ``kubernetes_flannel_manifest_file`` / ``kubernetes_calico_manifest_file``.
    flannel_manifest_file: str = FLANNEL_MANIFEST
    calico_manifest_file: str = CALICO_MANIFEST


@dataclass(frozen=True)
class KubernetesOutputs:
    """What :func:`kubernetes` publishes to a composing role.

    ``join_command`` is the control plane's freshly minted ``kubeadm`` join
    command (empty on a node host or a host the role skipped); ``initialized``
    is whether ``admin.conf`` already existed before this run. A return value,
    not a registry: :attr:`KubernetesVars.join_command` is bound from it by
    the *program*, not by the driver (D2).
    """

    join_command: str = ""
    initialized: bool = False


# --- pure helpers ------------------------------------------------------------


def to_nice_yaml(data: Any, *, indent: int = 4, sort_keys: bool = True, width: int = 80) -> str:
    """Ansible's ``to_nice_yaml`` filter, as the kubeadm template uses it.

    The same block-style dump :``reemote.roles.datadog```` defines; the PyYAML
    import goes through the roles' single render seam, inside the function so
    importing the role stays clean without ``reemote[templates]``.
    """
    from ._render import yaml

    return yaml.safe_dump(
        data,
        default_flow_style=False,
        allow_unicode=True,
        indent=indent,
        sort_keys=sort_keys,
        width=width,
    )


def debian_repository_url(v: KubernetesVars) -> str:
    """``kubernetes_apt_repository``'s derivation from the channel and version."""
    return v.apt_repository or f"https://pkgs.k8s.io/core:/{v.apt_release_channel}:/v{v.version}/deb/"


def redhat_base_url(v: KubernetesVars) -> str:
    """``kubernetes_yum_base_url``'s derivation from the version."""
    return v.yum_base_url or f"https://pkgs.k8s.io/core:/stable:/v{v.version}/rpm/"


def redhat_gpg_key_url(v: KubernetesVars) -> str:
    """``kubernetes_yum_gpg_key``'s derivation (from the version, not the base URL)."""
    return v.yum_gpg_key or f"https://pkgs.k8s.io/core:/stable:/v{v.version}/rpm/repodata/repomd.xml.key"


def version_kubeadm(v: KubernetesVars) -> str:
    """``stable-{{ kubernetes_version }}``, unless the variable overrides it."""
    return v.version_kubeadm or f"stable-{v.version}"


def render_kubeadm_config(v: KubernetesVars, advertise_address: str) -> str:
    """``templates/kubeadm-kubelet-config.j2``, pre-rendered control-side.

    The default init/cluster blocks reproduce the role's own defaults (an
    override of either block replaces the whole dict there, exactly as an
    Ansible ``kubernetes_config_*_configuration`` override does). The filter
    is registered on the shared :func:`~reemote.roles._render.jinja2_environment`
    because that seam deliberately ships no Ansible filters.
    """
    from ._render import jinja2_environment

    init_configuration = v.config_init_configuration or {
        "localAPIEndpoint": {"advertiseAddress": advertise_address}
    }
    cluster_configuration = v.config_cluster_configuration or {
        "networking": {"podSubnet": v.pod_network.cidr},
        "kubernetesVersion": version_kubeadm(v),
    }
    environment = jinja2_environment()
    environment.filters["to_nice_yaml"] = to_nice_yaml
    return environment.from_string(KUBEADM_TEMPLATE).render(
        kubernetes_config_kubeadm_apiversion=v.config_kubeadm_apiversion,
        kubernetes_config_init_configuration=init_configuration,
        kubernetes_config_cluster_configuration=cluster_configuration,
        kubenetes_config_kubelet_apiversion=v.config_kubelet_apiversion,
        kubernetes_config_kubelet_configuration=v.config_kubelet_configuration,
        kubernetes_config_kubeproxy_apiversion=v.config_kubeproxy_apiversion,
        kubernetes_config_kube_proxy_configuration=v.config_kube_proxy_configuration,
    )


def render_apt_preferences(version: str) -> str:
    """``templates/apt-preferences-kubernetes.j2`` as a plain f-string join.

    One ``Pin`` block per held package for ``version.*``, blocks joined by a
    blank line, file ending in one newline -- byte-identical to the role's
    three-block template.
    """
    blocks = [
        f"Package: {package}\nPin: version {version}.*\nPin-Priority: 1000"
        for package in ("kubectl", "kubeadm", "kubelet")
    ]
    return "\n\n".join(blocks) + "\n"


def kubeadm_init_command(v: KubernetesVars) -> str:
    """The ``kubeadm init`` command line of the role's two variants (D12)."""
    parts = ["kubeadm init", f"--config {v.kubeadm_kubelet_config_file_path}"]
    if v.ignore_preflight_errors:
        parts.append(f"--ignore-preflight-errors={v.ignore_preflight_errors}")
    if v.kubeadm_init_extra_opts:
        parts.append(v.kubeadm_init_extra_opts)
    return " ".join(parts)


def cni_apply_command(url: str) -> str:
    """``kubectl apply -f <url>`` with the task's retry budget inside the shell.

    Twelve attempts, five seconds apart: a failing apply retries, and the last
    attempt's combined output is the command's own output (success on stdout,
    failure on stderr) -- the barrier form of ``until``/``retries``/``delay``
    (D4). The ``changed_when`` the task carried is lost with the register.

    The text is a compound command, so an act runs it through
    :func:`env_carrier` rather than sending it out bare.
    """
    attempts = " ".join(str(number) for number in range(1, CNI_RETRIES + 1))
    return (
        f"for attempt in {attempts}; do "
        f"result=$(kubectl apply -f '{url}' 2>&1) && "
        "{ printf '%s\\n' \"$result\"; exit 0; }; "
        f"sleep {CNI_RETRY_DELAY}; done; "
        "printf '%s\\n' \"$result\" >&2; exit 1"
    )


def env_carrier(payload: str) -> str:
    """Put a compound shell ``payload`` on an ``sh -c`` carrier.

    An ``act`` of :class:`~reemote.actions.Shell` renders its ``env`` keyword
    as an ``env K=V ...`` prefix, and ``env`` accepts one *simple* command:
    the bare ``sudo env KUBECONFIG=... for attempt in 1 2 ...; do ...; done``
    a retry loop would otherwise become is a shell syntax error (``syntax error
    near unexpected token `do'``, exit 2) -- the same hazard that makes
    :class:`~reemote.actions.Script` ride an explicit ``sh -c``. Quoting the
    payload whole keeps every inner substitution intact and gives ``env`` a
    single command word to exec.
    """
    return f"sh -c {shlex.quote(payload)}"


def weave_probe_command() -> str:
    """``kubectl version | base64 | tr -d '\\n'`` with the task's retry loop.

    The output keeps the trailing-newline-free shape the weave URL's
    ``k8s-version=`` parameter expects. Like Ansible's pipe, the retry gate is
    the last stage's exit status -- reproduced verbatim. Like
    :func:`cni_apply_command`, an act runs the loop through
    :func:`env_carrier`.
    """
    attempts = " ".join(str(number) for number in range(1, CNI_RETRIES + 1))
    return (
        f"for attempt in {attempts}; do "
        "result=$(kubectl version | base64 | tr -d '\\n') && "
        "{ printf '%s' \"$result\"; exit 0; }; "
        f"sleep {CNI_RETRY_DELAY}; done; "
        "printf '%s\\n' \"$result\" >&2; exit 1"
    )


def notifying_names(v: KubernetesVars) -> tuple[str, ...]:
    """The install request names that queue ``restart kubelet``.

    Enumerated from the same resolved vars the install deploy loops over, so
    the notification set matches the requests exactly. The kernel tuning and
    the final service task carry no ``notify`` in the role, so their names are
    deliberately absent.
    """
    return tuple(f"Install Kubernetes package {package.name}" for package in v.packages)


# --- helper deploys ----------------------------------------------------------


def setup_repositories(v: KubernetesVars, family: str = "Ubuntu") -> Deploy:
    """``tasks/setup-<OS>.yml``: the deb822 trio on Ubuntu, the dnf pair on RedHat.

    The Ubuntu branch maps the role's tasks one-for-one: the dependency
    packages, the repository whose ``Signed-By`` URL
    :func:`~reemote.modules.apt.sources_file` fetches control-side, and the
    apt pin (D13 folds the gated cache refresh into the sources request). The
    RedHat branch leads with the key ``control`` fetch (the ``rpm_key``
    module's URL download, done on the controller like every reemote key
    transfer, and pinned to :data:`K8S_KEY_ID` to make the import
    idempotent); its gated ``makecache`` is not part of this deploy -- it is
    the body's checkpoint-gated request (D14).
    """
    if family == "RedHat":
        baseurl = redhat_base_url(v)
        gpgkey = redhat_gpg_key_url(v)

        def deploy(host: Host) -> Generator[StageItem, Any]:
            key_text = yield control(files.fetch_url, gpgkey, preview="")
            yield op(
                dnf.repo,
                name="Ensure Kubernetes repository exists",
                src=REPO_NAME,
                baseurl=baseurl,
                description="Kubernetes",
                enabled=True,
                gpgcheck=v.yum_gpg_check,
                gpgkey=gpgkey,
                repo_gpgcheck=v.yum_repo_gpg_check,
                sudo=True,
            )
            # The stream is built here, not at module scope: one pass per
            # host, and the request compares it by identity (rule 3).
            yield op(
                dnf.key,
                name="Add Kubernetes GPG keys",
                src=io.BytesIO(key_text.encode("utf-8")),
                keyid=K8S_KEY_ID,
                sudo=True,
            )

        return deploy

    repo = debian_repository_url(v)

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.packages,
            name="Ensure Kubernetes dependencies are installed",
            packages=DEBIAN_DEPENDENCIES,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Add Kubernetes repository",
            filename=REPO_NAME,
            types="deb",
            uris=repo,
            suites="/",
            signed_by=f"{repo}/Release.key",
            update_cache=True,
            sudo=True,
        )
        yield op(
            files.install,
            name="Add Kubernetes apt preferences file to pin a version",
            content=render_apt_preferences(v.version),
            dest=APT_PREFERENCES_PATH,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )

    return deploy


def install(v: KubernetesVars, family: str = "Ubuntu", in_container: bool = False) -> Deploy:
    """The ``package`` loop, ``sysctl-setup.yml`` and the kubelet service task.

    One wave, no barriers inside: the package quartet (one request each, the
    names :func:`notifying_names` enumerates), the always-installed procps
    (D7), the gated module pair (the persistence file plus the runtime load,
    D5/D6), the gated bridge sysctls, and the final ``service`` task. The
    per-family ``package`` dispatch mirrors apache: :func:`~reemote.modules.
    apt.packages` on Ubuntu (its ``latest`` is fact-gated and converges),
    :func:`~reemote.modules.dnf.packages` on RedHat (``latest`` always
    reports a change there, D11).
    """
    procps = PROCPS_REDHAT if family == "RedHat" else PROCPS_DEBIAN
    package_op = dnf.packages if family == "RedHat" else apt.packages

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for package in v.packages:
            yield op(
                package_op,
                name=f"Install Kubernetes package {package.name}",
                packages=(package.name,),
                present=package.state != "absent",
                latest=package.state == "latest",
                sudo=True,
            )
        yield op(
            package_op,
            name="Ensure procps is installed",
            packages=(procps,),
            sudo=True,
        )
        if not in_container:
            yield op(
                files.install,
                name="Persist br_netfilter module load",
                content=f"{BR_NETFILTER_MODULE}\n",
                dest=MODULES_LOAD_PATH,
                mode="0644",
                user="root",
                group="root",
                sudo=True,
            )
            yield op(
                server.modprobe,
                name="Ensure module br_netfilter is loaded",
                module=BR_NETFILTER_MODULE,
                sudo=True,
            )
            for key in BRIDGE_SYSCTL_KEYS:
                yield op(
                    sysctl.setting,
                    name=f"Let iptables see bridged traffic ({key})",
                    key=key,
                    value="1",
                    sudo=True,
                )
        yield op(
            systemd.service,
            name="Ensure kubelet is started and enabled at boot",
            service="kubelet",
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def handler(notified: frozenset[str]) -> Deploy:
    """``handlers/main.yml``: ``restart kubelet``.

    ``service_handler`` yields its request only on hosts the checkpoint's
    changed-set names, so on a converged run this deploy is empty -- the
    silent handler pass Ansible gives on no notifications.
    """
    return service_handler(notified, ("kubelet",), action="restarted")


def control_plane(v: KubernetesVars, advertise_address: str, initialized: bool) -> Deploy:
    """``tasks/control-plane-setup.yml``, join-token command included.

    The body has already read ``admin.conf`` through the ``FileExists``
    barrier and the default address through the ``DefaultIpv4Address`` one,
    so this deploy builds every request and act from those two frozen answers
    (D8: every ``kubectl`` act carries ``KUBECONFIG``; a failed act raises
    :class:`~reemote.hosts.CommandError`, the play-failing non-zero exit of
    Ansible's ``command`` module). It *returns* the composed join command --
    the role-side half of D2's replacement for the delegated ``set_fact``.

    The ``debug`` task (D9) and the symlink's mode (D10) are the recorded
    losses; the config directory and file are ungated, as upstream.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, str]:
        kubeconfig_env = {"KUBECONFIG": ADMIN_CONF}
        yield op(
            files.directory,
            name="Create the directory for the kubernetes_config_file",
            path=str(Path(v.kubeadm_kubelet_config_file_path).parent),
            sudo=True,
        )
        yield op(
            files.install,
            name="Deploy the config-file for kubeadm and kubelet",
            content=render_kubeadm_config(v, advertise_address),
            dest=v.kubeadm_kubelet_config_file_path,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )
        if not initialized:
            command = kubeadm_init_command(v)
            result = yield act(
                Shell,
                command=command,
                name="Initialize Kubernetes control plane with kubeadm init",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )
        yield op(
            files.directory,
            name="Ensure .kube directory exists",
            path=ROOT_KUBE_DIR,
            mode="0755",
            sudo=True,
        )
        yield op(
            files.link,
            name="Symlink the kubectl admin.conf to ~/.kube/config",
            path=f"{ROOT_KUBE_DIR}/config",
            target=ADMIN_CONF,
            sudo=True,
        )
        cni = v.pod_network.cni
        if cni == "flannel":
            url = v.flannel_manifest_file
            command = env_carrier(cni_apply_command(url))
            result = yield act(
                Shell,
                command=command,
                env=kubeconfig_env,
                name="Configure Flannel networking",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )
        elif cni == "calico":
            url = v.calico_manifest_file
            command = env_carrier(cni_apply_command(url))
            result = yield act(
                Shell,
                command=command,
                env=kubeconfig_env,
                name="Configure Calico networking",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )
        else:
            probe_text = env_carrier(weave_probe_command())
            probe = yield act(
                Shell,
                command=probe_text,
                env=kubeconfig_env,
                name="Get Kubernetes version for Weave installation",
                sudo=True,
            )
            if probe["exit_status"] != 0:
                raise CommandError(
                    host.name, probe_text, probe["exit_status"], probe["stderr"]
                )
            version = next(iter(probe["stdout"].splitlines()), "")
            command = f"kubectl apply -f '{WEAVE_BASE_URL}?k8s-version={version}'"
            result = yield act(
                Shell,
                command=command,
                env=kubeconfig_env,
                name="Configure Weave networking",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(host.name, command, result["exit_status"], result["stderr"])
        if v.allow_pods_on_control_plane and not initialized:
            result = yield act(
                Shell,
                command=TAINT_COMMAND,
                env=kubeconfig_env,
                name="Allow pods on control plane",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, TAINT_COMMAND, result["exit_status"], result["stderr"]
                )
        result = yield act(
            Shell,
            command=JOIN_TOKEN_COMMAND,
            name="Get the kubeadm join command from the Kubernetes control plane",
            sudo=True,
        )
        if result["exit_status"] != 0:
            raise CommandError(
                host.name,
                JOIN_TOKEN_COMMAND,
                result["exit_status"],
                result["stderr"],
            )
        return f"{result['stdout'].strip()} {v.join_command_extra_opts}".strip()

    return deploy


# --- the role ----------------------------------------------------------------


def kubernetes(v: VarsSet[KubernetesVars]) -> Deploy:
    """Install Kubernetes and bootstrap one cluster (control plane or node).

    Args:
        v: The role's resolved variables, one :class:`KubernetesVars` per host
            (``resolve_vars(KubernetesVars, "kubernetes", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` that returns
        :class:`KubernetesOutputs` for every host it runs -- a control plane
        publishing its fresh join command, a node (or an off-family host)
        carrying empty outputs.

    Raises:
        ValueError: No default IPv4 address exists for the API server (set
            ``apiserver_advertise_address``), or a ``node`` host was given no
            ``join_command``. Both raise before any request of the affected
            stage is applied.
        CommandError: A gated command -- ``kubeadm init``, a CNI apply, the
            weave probe, the taint or the join-token read -- exited non-zero,
            the play-failing equivalent of Ansible's ``command`` task.
    """

    def deploy(host: Host) -> Generator[StageItem, Any, KubernetesOutputs]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # The outputs still have to be published: a composing role
            # captures this return value with `yield from` (§18.2).
            return KubernetesOutputs()
        family = host.family

        # Wave 0: the repository stage. On RedHat the leading control fetch
        # closes an empty wave before it (like the elasticsearch role).
        yield from setup_repositories(hv, family)(host)

        if family == "RedHat":
            # The role gates ``yum -q makecache`` on the rpm_key task's
            # change; the checkpoint reads exactly that request (D14).
            repo_report = yield checkpoint("repository setup done")
            if host.name in changed_hosts(repo_report, ("Add Kubernetes GPG keys",)):
                yield op(
                    dnf.makecache,
                    name="Make cache if Kubernetes GPG key changed",
                    repos=(REPO_NAME,),
                    sudo=True,
                )

        # The docker gate of sysctl-setup.yml, read here because no fact
        # carries it (D6); the barrier also closes the repository wave.
        probe = yield act(
            Shell,
            command=DOCKER_PROBE_COMMAND,
            name="Check whether running inside docker",
        )
        in_container = probe["exit_status"] == 0

        # Ansible's ``ansible_default_ipv4.address`` default of the advertise
        # address: the control plane's kubeadm config is the only consumer.
        advertise_address = hv.apiserver_advertise_address
        if hv.role == "control_plane" and not advertise_address:
            # The fact reads as None when the routing table has no default
            # route at all -- the same hard error as an interface whose
            # address lookup came back empty.
            info = yield fact(DefaultIpv4Address)
            advertise_address = (info["address"] if info else "") or ""
            if not advertise_address:
                raise ValueError(
                    f"{host.name}: no default IPv4 address found for the API "
                    "server; set the apiserver_advertise_address variable"
                )

        # The install wave, then its handler (D3): the checkpoint must
        # immediately follow the stage it reports on.
        yield from install(hv, family, in_container)(host)
        install_report = yield checkpoint("install done")
        yield from handler(changed_hosts(install_report, notifying_names(hv)))(host)

        if hv.role == "control_plane":
            # main.yml's ``stat`` of admin.conf; the barrier also closes the
            # handler wave. The returned join command is the node hosts' input
            # in a composing program (D2).
            initialized = yield fact(FileExists, path=ADMIN_CONF)
            join_command = yield from control_plane(hv, advertise_address, bool(initialized))(host)
            return KubernetesOutputs(join_command=join_command, initialized=bool(initialized))

        # node-setup.yml: the shell task's ``creates=`` is a fact barrier, and
        # the join command itself comes from the variables, not the play
        # (D2). A failed join raises like the role's non-zero exit would.
        joined = yield fact(FileExists, path=KUBELET_CONF)
        if not joined:
            if not hv.join_command:
                raise ValueError(
                    f"{host.name}: a node needs the join_command variable -- run "
                    "the control plane first and bind its KubernetesOutputs.join_command"
                )
            command = f"{hv.join_command} {hv.join_command_extra_opts}".strip()
            result = yield act(
                Shell,
                command=command,
                name="Join node to Kubernetes control plane",
                sudo=True,
            )
            if result["exit_status"] != 0:
                raise CommandError(
                    host.name, command, result["exit_status"], result["stderr"]
                )
        return KubernetesOutputs()

    return deploy


__all__ = [
    "KubernetesOutputs",
    "KubernetesPackage",
    "KubernetesPodNetwork",
    "KubernetesVars",
    "kubernetes",
]
