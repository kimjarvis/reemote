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
3. Build the deploy -- ``kubernetes(vars_set)`` is the role's whole task list
   and its handler, one per-host generator -- and drive it with ``run_waves``,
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
mints a join token -- and the example needs a container runtime (``containerd``)
already present, exactly like the upstream role's README prerequisite. The
shipped ``inventory.json`` is live-demo data, so **do not run the apply pass
against machines you do not intend to turn into cluster members.** The dry
preview below (and the offline pytest suite) contact no cluster state that
matters: on the ``Ubuntu`` host the run parks at the ``/.dockerenv`` probe
barrier, on a ``RedHat`` host at the leading control-side GPG-key fetch, so
nothing is applied.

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
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import KubernetesVars, kubernetes

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They pin the demonstration to the ``1.30`` minor release -- the pkgs.k8s.io
# repository URLs, the apt version pin and the ``stable-1.30`` kubeadm version
# are all derived from it. The rest stays default: ``control_plane`` mode,
# Flannel on ``10.244.0.0/16``, pods allowed on the control plane and every
# preflight error ignored. Overrides use the model's bare field names -- the
# same names the inventory's ``kubernetes`` role mapping uses -- and win over it
# for every host.
KUBERNETES_OVERRIDES = {
    "version": "1.30",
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
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = kubernetes(vars_set)

        # Dry preview: the repository/install requests are planned, then the run
        # parks on the first barrier -- the control-side GPG-key fetch on a
        # RedHat host, the /.dockerenv probe on an Ubuntu host -- so nothing is
        # applied. run_waves owns the hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the first barrier) ==")
        print(report.tree())

        # Real run: the repository stage, the (RedHat-gated) makecache, the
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
