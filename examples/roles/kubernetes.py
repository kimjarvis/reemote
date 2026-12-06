# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``kubernetes`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.kubernetes`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``kubernetes`` role mapping (``version``, ``role``, ``pod_network``,
   ``packages``, the kubeadm/kubelet apiVersions and the rest of the
   :class:`~reemote.roles.kubernetes.KubernetesVars` fields) is bound under the
   bare field names, the call-site ``KUBERNETES_OVERRIDES`` below wins over
   them, and a bad value raises before any host is contacted.
3. Build the deploy -- the role's whole task list
   and its handler, one per-host generator -- composed behind the container
   runtime prerequisite (see below), and drive it with ``run_waves``,
   the barrier-aware driver a role needs: the ``admin.conf`` ``FileExists``
   read, the ``DefaultIpv4Address`` probe, the ``kubeadm init``/CNI/join-token
   ``act`` barriers and the ``install done`` checkpoint all sit *inside* the
   body, not in a gather-then-run split. ``run_waves`` owns the host connections
   and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

**This is a heavyweight, mutating role.** On a real control-plane host the apply
pass installs the pkgs.k8s.io repository, the ``kubelet``/``kubectl``/``kubeadm``/
``kubernetes-cni`` packages, runs ``kubeadm init``, applies a CNI manifest and
mints a join token. The
shipped ``inventory.json`` is live-demo data, so **do not run the apply pass
against machines you do not intend to turn into cluster members.** The dry
preview below (and the offline pytest suite) apply nothing: the composed
prerequisite opens with its ``LinuxDistribution`` read, so every host parks there
before the first repository request is planned.

Prerequisite
------------

The role needs a container runtime, exactly like the upstream role's README
prerequisite (``geerlingguy.containerd``). Instead of asking the operator to
install one out of band, this example composes the shipped
:func:`~reemote.roles.containerd.containerd` role as the leading stage of the
same deploy -- ``yield from scoped("containerd", containerd(containerd_vars))(host)``
-- which publishes the Docker CE repository, installs ``containerd.io``, starts
and enables the unit, and writes ``/etc/containerd/config.toml`` from
``containerd config default``. Both roles guard on the same two families, so the
composed stage emits nothing on a host the example skips (the Alpine entry) and
no ``when`` guard is needed.

``CONTAINERD_OVERRIDES`` below opens ``config_cgroup_driver_systemd``, the one
variable the combination needs: the kubernetes role ships
``config_kubelet_configuration = {"cgroupDriver": "systemd"}``, and kubelet only
starts against a containerd whose ``config.toml`` says the same -- this role's
own default is ``False``, and a plain ``containerd config default`` renders
``SystemdCgroup = false``.

**Swap has to be off.** The demo fleet's two RedHat hosts carry an active
``/swapfile``, and the kubelet refuses to start on a swapped host (``running with
swap on is not supported``, the unit exits 1), so ``kubeadm init`` dies waiting
for a control plane that never comes up (``error execution phase
wait-control-plane``). Neither role owns this: upstream's role ships no swap
task, and reemote has no swap operation -- only the ``hardware.SwapEnabled``
read. So the example leads with that read and, on a host reporting swap,
``swapoff --all`` through an ``act`` barrier plus ``server.fstab`` removal of the
``/swapfile`` entry so the fix survives a reboot. The read is gated on the
family behind a plain ``if`` because a barrier takes no ``when``, which also
keeps the skipped ``alpine`` host out of the wave.

Installing and running
----------------------

The role renders the kubeadm/kubelet config control-side with Jinja2 (via the
``to_nice_yaml`` filter), which reemote does not ship: install the
``reemote[templates]`` extra (or run inside this repo, whose ``dev`` group
declares jinja2). Run it with::

    uv run python examples/roles/kubernetes.py

The call-site overrides channel
-------------------------------

``KUBERNETES_OVERRIDES`` pins the cluster to the ``1.30`` minor release and
leaves the rest at the role's defaults (the ``control_plane`` role, Flannel
networking on ``10.244.0.0/16``, pods allowed on the control plane,
``--ignore-preflight-errors=all``). Overrides and the inventory mapping both use
the model's bare field names -- there is no key prefix anywhere -- and the
overrides win over the inventory's ``kubernetes`` role mapping for every host.

The ``1.30`` pin also dictates a second variable. The role renders its kubeadm
config with ``kubeadm.k8s.io/v1beta4`` (``config_kubeadm_apiversion``'s default),
an API kubeadm only added in release 1.31; a 1.30 ``kubeadm init`` reads that
file, refuses it and exits 1 before running any phase
(``experimental API spec: "kubeadm.k8s.io/v1beta4" is not allowed``). So the
example also sets ``config_kubeadm_apiversion`` to ``v1beta3`` -- the apiVersion
that same kubeadm prints from ``kubeadm config print init-defaults``.

A *node* host would also need the ``join_command`` variable -- the full
``kubeadm token create --print-join-command`` output -- which in a real deploy is
captured from a control plane's :class:`~reemote.roles.kubernetes.KubernetesOutputs`
and bound onto the node hosts (see ``examples/roles/composing_roles.py`` and
deviation D2 on the role page). This quickstart runs only the control-plane mode,
so it supplies no join command.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- every barrier is built
inside the body -- so ``kubernetes(vars_set)`` is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Convergence is what the offline
pytest suite pins: on a rerun against a converged host the packages are installed,
the repository and pin are in place, the kubeadm config file is byte-identical,
``admin.conf`` exists so ``kubeadm init`` and the taint are skipped, and the
notification set is empty so the ``restart kubelet`` handler never appears.

Hosts whose family is neither ``"Ubuntu"`` nor ``"RedHat"`` emit nothing at all
-- the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave; with this repo's own
``inventory.json``, the ``alpine`` entry is the one skipped host.

Skipping a kernel that cannot bridge pod traffic
-------------------------------------------------

One EL10 condition is not a package the role can install. The kubelet turns pod
networking through the bridge with the ``net.bridge.bridge-nf-call-iptables``
sysctls the role persists (``BRIDGE_SYSCTL_KEYS``), and those keys only exist
once the ``br_netfilter`` module is loaded -- the same module the role modprobes
(``server.modprobe``) and records in ``MODULES_LOAD_PATH``. An altarch kernel
that ships no such module makes ``modprobe br_netfilter`` die with "Module
br_netfilter not found", the sysctls never appear and the preflight fails, so the
cluster never comes up (an issue-#107 class D host/kernel condition). Rather than
report a failure the operator cannot act on, ``main`` probes every supported host
for the module up front with one elevated ``modprobe br_netfilter`` action and,
when no host's kernel can supply it, prints a skip and exits 0 without deploying
or undoing anything -- the same control-side capability gate the ``docker``
example uses on EL10. A kernel that has the module (loadable or built in, as
Ubuntu and a normal EL kernel do) makes ``modprobe`` exit 0 and the demo runs
unchanged.

Undoing the demo
----------------

The program tears the cluster back down: like the apache example's restore
pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run hands the machine back too. The pass leads with one guarded
elevated action -- ``kubeadm reset --force`` where ``admin.conf`` says the
host was ever initialized, the same gate the role's init task reads, so an
untouched host runs nothing -- then a plain ``run`` of the removal direction
of the operations both roles used: ``systemd.service`` down-and-disables
``kubelet`` and the composed containerd prerequisite's ``containerd``; the
repositories go back (Ubuntu two URL-signed ``apt.sources_file`` requests
with ``present=False``, each of which also deletes its repo-named keyring,
RedHat the ``kubernetes`` ``dnf.repo`` plus its imported key, the containerd
role's *file*-installed ``docker-ce.repo`` and its key); the packages --
``kubelet``, ``kubectl``, ``kubeadm``, ``kubernetes-cni`` and
``containerd.io`` -- are removed with the family's own manager
(``purge=True`` on apt); and the ``files``/``sysctl`` requests name what no
package owns -- the apt pin, the ``br_netfilter`` persistence file, the two
bridge sysctls' persisted lines (their runtime values are transient kernel
state), and the ``/root/.kube``, ``/etc/kubernetes`` and ``/etc/containerd``
trees. The swap-off prerequisite is *not* undone: a host that ran the kubelet
stays swapless until its operator says otherwise, and an unconditional
``server.fstab`` restore would invent a line on a host that never had one.
The stock dependencies (``python3-debian``, procps, ``container-selinux``)
stay, like the fluentd example's undo leaves its dependency pair. Every
request is fact-gated, so an already-clean host or a re-run plans nothing;
Alpine hosts receive no requests at all.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    SwapEnabled,
    act,
    apt,
    dnf,
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    server,
    sysctl,
    systemd,
    validate_inventory,
)
from reemote.roles import ContainerdVars, KubernetesVars, containerd, kubernetes
from reemote.roles.containerd import (
    APT_FILENAME,
    CONFIG_DIR,
    DEFAULT_PACKAGE,
    DOCKER_KEY_ID,
    REPO_BASE,
    SERVICE,
    YUM_REPOFILE,
)
from reemote.roles.kubernetes import (
    ADMIN_CONF,
    APT_PREFERENCES_PATH,
    BR_NETFILTER_MODULE,
    BRIDGE_SYSCTL_KEYS,
    K8S_KEY_ID,
    MODULES_LOAD_PATH,
    REPO_NAME,
    ROOT_KUBE_DIR,
    debian_repository_url,
)

#: The swap file the demo fleet's RedHat hosts mount (their ``/etc/fstab`` entry
#: is keyed by this device). ``server.fstab`` with ``present=False`` no-ops on a
#: host that has no such line, so the name is only an assumption about
#: persistence -- ``swapoff --all`` is what the kubelet actually needs.
SWAP_FILE = "/swapfile"


def is_redhat(host: Host) -> bool:
    """Static family test: the swap read is a barrier, and barriers take no ``when``."""
    return host.family == "RedHat"


# The prerequisite role's variables, handed to ``resolve_vars`` as call-site
# ``overrides``. The systemd cgroup driver is the one setting the kubernetes role
# depends on (its kubelet config renders ``cgroupDriver: systemd``); everything
# else -- the package, the Docker CE repository URLs, the started/enabled unit --
# stays at the role's defaults, which are upstream's. Overrides use the model's
# bare field names and win over the inventory's ``containerd`` mapping for every
# host.
CONTAINERD_OVERRIDES = {
    "config_cgroup_driver_systemd": True,
}

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They pin the demonstration to the ``1.30`` minor release -- the pkgs.k8s.io
# repository URLs, the apt version pin and the ``stable-1.30`` kubeadm version
# are all derived from it -- and to that release's kubeadm configuration API,
# which ``v1beta4`` (the role's default) predates. The rest stays default:
# ``control_plane`` mode, Flannel on ``10.244.0.0/16``, pods allowed on the
# control plane and every preflight error ignored. Overrides use the model's
# bare field names -- the same names the inventory's ``kubernetes`` role mapping
# uses -- and win over it for every host.
KUBERNETES_OVERRIDES = {
    "version": "1.30",
    "config_kubeadm_apiversion": "v1beta3",
}

# The two families the composed roles act on; the undo pass filters on the
# same inventory key their family guards read.
FAMILIES = ("Ubuntu", "RedHat")

# The packages the undo removes: the role's default ``packages`` loop, derived
# from the model so the undo tracks it, plus the composed containerd
# prerequisite's own package. The example overrides neither list.
KUBE_PACKAGES = tuple(package.name for package in KubernetesVars().packages)

# The repository identifiers the removal requests name, derived exactly as the
# roles derive them from the pinned version. Neither URL is *fetched* on the
# removal path -- ``present=False`` only needs the URL form so the operation
# also deletes the repo-named keyring beside it -- so the containerd one names
# the canonical ``ubuntu`` segment even where the install read ``debian``.
K8S_REPO_URL = debian_repository_url(
    KubernetesVars(version=KUBERNETES_OVERRIDES["version"])
)
K8S_SIGNED_BY = f"{K8S_REPO_URL}/Release.key"
DOCKER_SIGNED_BY = f"{REPO_BASE}/ubuntu/gpg"

# What the roles wrote outside any package: the apt pin, the module
# persistence file and the two config trees are role constants; the kubeadm
# config file's parent -- ``/etc/kubernetes`` -- is the config dir default's.
KUBE_CONFIG_DIR = str(Path(KubernetesVars().kubeadm_kubelet_config_file_path).parent)

# The reset neither role has an operation-inverse for, guarded on the same
# ``admin.conf`` existence the role's init task gates on: a host that never
# initialized (or was already reset) runs nothing and exits 0.
KUBEADM_RESET_COMMAND = f"sh -c 'if [ -f {ADMIN_CONF} ]; then kubeadm reset --force; fi'"


def undo_kubernetes(host: Host) -> Generator[OperationRequest]:
    """Hand everything both roles installed back, in removal order.

    Both units down first (the kubelet's static pods and containerd stop
    before their binaries go), the repositories next so no later
    transaction re-reads a dead channel, then the packages, then the files
    and persisted sysctls no package owns. The branches read only
    ``host.family`` -- static inventory data -- so the deploy is as
    deterministic as the roles' own bodies, and every request is
    fact-gated: a host the demo never touched plans nothing.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable kubelet",
        service="kubelet",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Stop and disable containerd",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    packages = (*KUBE_PACKAGES, DEFAULT_PACKAGE)
    if host.family == "Ubuntu":
        # present=False on a URL-signed sources_file removes the .sources
        # file and the keyrings the URL form installed beside it.
        yield op(
            apt.sources_file,
            name="Remove the pkgs.k8s.io repository",
            filename=REPO_NAME,
            signed_by=K8S_SIGNED_BY,
            present=False,
            sudo=True,
        )
        yield op(
            apt.sources_file,
            name="Remove the Docker CE repository",
            filename=APT_FILENAME,
            signed_by=DOCKER_SIGNED_BY,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name=f"Remove {APT_PREFERENCES_PATH}",
            path=APT_PREFERENCES_PATH,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove the Kubernetes and containerd packages",
            packages=packages,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.repo,
            name="Remove the pkgs.k8s.io repository",
            src=REPO_NAME,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the Kubernetes GPG key",
            keyid=K8S_KEY_ID,
            present=False,
            sudo=True,
        )
        # The containerd role installs its repo with files.install of the
        # fetched docker-ce.repo text, not a dnf.repo section: the undo is
        # the file, plus the key its dnf.key request imported.
        yield op(
            files.file,
            name=f"Remove {YUM_REPOFILE}",
            path=YUM_REPOFILE,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove the Docker GPG key",
            keyid=DOCKER_KEY_ID,
            present=False,
            sudo=True,
        )
        yield op(
            dnf.packages,
            name="Remove the Kubernetes and containerd packages",
            packages=packages,
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {MODULES_LOAD_PATH}",
        path=MODULES_LOAD_PATH,
        present=False,
        sudo=True,
    )
    for key in BRIDGE_SYSCTL_KEYS:
        # present=False drops the key's persisted lines; the runtime value is
        # transient kernel state the reset already made irrelevant. ``value`` is
        # still required -- the operation names the assignment it manages by key
        # and value together -- so the undo repeats the "1" the role wrote.
        yield op(
            sysctl.setting,
            name=f"Remove persisted sysctl {key}",
            key=key,
            value="1",
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name=f"Remove {ROOT_KUBE_DIR}",
        path=ROOT_KUBE_DIR,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {KUBE_CONFIG_DIR}",
        path=KUBE_CONFIG_DIR,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {CONFIG_DIR}",
        path=CONFIG_DIR,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Reset the initialized control planes, then run the undo deploy."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    # The reset rides its own action pass before any package goes: kubeadm
    # still has to exist to run it, and its guarded ``if`` makes it a no-op
    # on a host the apply pass never initialized.
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=KUBEADM_RESET_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, KUBEADM_RESET_COMMAND, result["exit_status"], result["stderr"]
            )
    await run(entries, undo_kubernetes)
    print(
        "\n== Undo pass: cluster reset, packages, repositories, keys and "
        "config trees removed =="
    )


#: The kubelet's pod networking needs the ``br_netfilter`` module (the role
#: modprobes and persists it); ``modprobe`` exits 0 when the running kernel can
#: supply it and non-zero only when it truly lacks one -- exactly the EL10
#: altarch gap this example skips on.
KUBE_MODULE_PROBE = f"modprobe {BR_NETFILTER_MODULE}"


async def kubernetes_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The ``FAMILIES`` entries whose kernel can load the br_netfilter module.

    Returns ``None`` when the inventory holds no Ubuntu/RedHat host at all --
    there is then nothing to gate and ``main`` runs its no-op deploy unchanged --
    and otherwise the supported subset on which ``modprobe br_netfilter`` exits
    0. An empty subset is the blocked case the demo skips. Connection handling
    mirrors :func:`undo_demo`: fresh hosts, one elevated ``Shell`` action, every
    connection closed in the ``finally`` so the probe never leaks a session.
    """
    supported = [entry for entry in entries if entry.get("family") in FAMILIES]
    if not supported:
        return None
    hosts = [Host.from_inventory(entry) for entry in supported]
    try:
        results = await gather_action(
            hosts, Shell, command=KUBE_MODULE_PROBE, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return [
        entry
        for entry in supported
        if results[entry["host"]]["exit_status"] == 0
    ]


async def main() -> None:
    # Armed once the demo commits to deploying -- after the read-only capability
    # gate below -- and read by the undo finally: while it is still ``None``
    # nothing was installed, so there is nothing to hand back and a clean skip
    # touches no host. ``demo_ok`` distinguishes the two ways the program can
    # fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #107 class D): the kubelet's pod-network needs
        # the br_netfilter module, and no package installs one into an altarch
        # kernel that does not ship it. Skip cleanly when no supported host can
        # load it -- returning before ``inventory`` is armed, so the undo finally
        # touches no host and prints no teardown of a demo that never ran -- and
        # otherwise narrow the demo to the hosts that can.
        capable = await kubernetes_capable(entries)
        if capable is not None:
            if not capable:
                print(
                    "\n== Skipped: no host's kernel can load br_netfilter, the module"
                    " the kubelet needs for its bridge netfilter sysctls -- an EL10"
                    " altarch kernel gap the role cannot install around =="
                )
                return
            entries = capable

        # Arm the undo pass now that the demo will really deploy (the capability
        # probe above only read module state and installed nothing). Resolve the
        # role's variables: the inventory's kubernetes role mapping, overlaid with
        # the call-site overrides. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- not mid-run.
        inventory = entries
        vars_set = resolve_vars(
            KubernetesVars, "kubernetes", inventory, overrides=KUBERNETES_OVERRIDES
        )
        # The prerequisite role's variables: containerd.io from the Docker CE
        # repository, with the systemd cgroup driver the kubelet config expects.
        containerd_vars = resolve_vars(
            ContainerdVars, "containerd", inventory, overrides=CONTAINERD_OVERRIDES
        )
        # One per-host generator that embeds both role factories: the runtime
        # first, then the role's whole task list and handler, barriers and all.
        # Both factories guard on the same two families, so an unsupported host
        # still emits nothing. The scope labels put the role in front of each
        # line of the wave tree. A plain (non-async) factory per role, so each
        # is called, not awaited.
        def deploy(host: Host):
            # Kubernetes needs a swapless host. The read is gated on the family
            # (a barrier takes no ``when``), so the skipped alpine host stays out
            # of the wave and an Ubuntu host with no swap emits nothing here.
            if is_redhat(host) and (yield fact(SwapEnabled)):
                yield act(
                    Shell,
                    command="swapoff --all",
                    name="Disable swap for the kubelet",
                    sudo=True,
                )
                yield op(
                    server.fstab,
                    name="Stop mounting the swap file at boot",
                    device=SWAP_FILE,
                    present=False,
                    sudo=True,
                )
            yield from scoped("containerd", containerd(containerd_vars))(host)
            yield from scoped("kubernetes", kubernetes(vars_set))(host)

        # Dry preview: the run reaches the prerequisite's opening
        # ``LinuxDistribution`` read and parks there -- wave 0 holds the barrier
        # and nothing else, so no request is even planned and nothing is applied.
        # The kubernetes role's repository stage and /.dockerenv probe sit several
        # waves later and are never reached. run_waves owns the hosts and closes
        # them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the first barrier) ==")
        print(report.tree())

        # Real run: the runtime's repository stage and its two control fetches
        # (RedHat only), the containerd.io install, its config.toml probe and
        # write and the ``restart containerd`` handler -- then the kubernetes
        # stage: the repository stage, the (RedHat-gated) makecache, the
        # package/kernel-tuning install wave, its checkpoint and the restart
        # handler, then the control-plane stage -- the kubeadm config, the
        # gated ``kubeadm init``, the kubeconfig symlink, the CNI apply, the
        # taint and the join-token read -- one barrier closing each wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: no default IPv4 address for the
        # API server, or a node host given no join_command. Each is raised
        # before the affected stage is applied, so nothing is half-done.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- the
        # kubeadm init, CNI apply, weave probe, taint or join-token read that
        # exited non-zero. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # host is parked mid-install with dead vendor channels and a
        # half-initialized control plane. Broad ``Exception`` catching,
        # ``demo_ok``-gated re-raise: same contract as the apache example's
        # restore finally -- a stranded cluster on an otherwise clean run must
        # fail the program, a teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
