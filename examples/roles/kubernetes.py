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
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    SwapEnabled,
    act,
    fact,
    op,
    resolve_vars,
    run_waves,
    scoped,
    server,
    validate_inventory,
)
from reemote.roles import ContainerdVars, KubernetesVars, containerd, kubernetes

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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's kubernetes role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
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


if __name__ == "__main__":
    asyncio.run(main())
