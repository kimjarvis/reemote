# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install Docker CE on the article's Ubuntu and RedHat hosts with the docker role.

This is a *usage* example, not part of the library. It is the shared
prerequisite step of the article suite (it replaced this directory's
``bootstrap.py``): the reemote ``docker_compose_v2`` namespace drives
``docker compose`` (v2) but never installs Docker, so on a host without the
binary every request exits 127. Rather than name distro packages by hand, this
script drives the :func:`~reemote.roles.docker.docker` role at its model
defaults -- the vendor CE channel and package set plus the compose plugin on
both families, ``/etc/docker`` and the ``docker.socket``/``docker.service``
pair started and enabled. An Alpine entry is never contacted: the suite's
loader already dropped that family, and the role's own family guard returns
before its first ``yield`` for any host outside ``("Ubuntu", "RedHat")``.

The role is a wave stream -- ``fact`` barriers, checkpoints and its handler sit
inside the body -- so the deploy is driven by ``run_waves``, not ``run``. The
dry preview is honestly one wave deep: the stream parks on the
``LinuxDistribution`` fact barrier (the release read that freezes the
repository), reads no further state and applies nothing; ``--apply`` runs
every wave for real over SSH.

Provisioning is the reemote equivalent of::

    sudo apt-get install -y ca-certificates python3-debian            # Ubuntu
    deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu <codename> stable
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo dnf -y remove docker docker-client docker-common ...         # RedHat purge
    sudo curl -o /etc/yum.repos.d/docker-ce.repo <segment>/docker-ce.repo
    sudo dnf -y install docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo systemctl enable --now docker docker.socket                  # both families

One RedHat condition is not a package the role can install: dockerd programs
its bridge and NAT through the kernel's ``xt_addrtype`` module, and the EL10
altarch kernel ships no ``xt_*`` module at all, so ``systemctl start docker``
never returns there. Every RedHat entry therefore answers one read-only
``modprobe xt_addrtype`` question *before* the role runs; a host whose kernel
fails it is returned in the blocked mapping and skipped with a visible reason
instead of receiving a package set its daemon cannot use (Ubuntu carries no
such gap, so it is never probed and never adds a connection).

This helper shares only its name with the modules suite's sibling
``examples/modules/docker_compose_v2/provision_docker_compose_v2.py`` -- that
one installs the Ubuntu *archive* pair ``docker.io``/``docker-compose-v2`` and
an example-owned ``reemote-docker-ce`` dnf channel, deliberately not the
vendor's ``docker-ce.repo`` id, which is exactly the file *this* role run
downloads; the two designs coexist on one host without declaring the channel
twice.

The module is importable
(``from provision_docker_compose_v2 import provision_docker_compose_v2``, as
:mod:`inspect_stack` does) and also runnable on its own::

    uv run python examples/articles/docker_compose_v2/provision_docker_compose_v2.py
    uv run python examples/articles/docker_compose_v2/provision_docker_compose_v2.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import Host, Shell, gather_action, resolve_vars, run_waves
from reemote.roles import DockerVars, docker

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import INVENTORY, SUPPORTED_FAMILIES, parse_args

# The one question the EL10 kernel gap makes worth asking before an install --
# the same bare-``modprobe`` probe the modules-suite provisioner and the
# ``examples/roles/docker.py`` demo run: the exit status *is* the verdict,
# nothing masks it and nothing is written but module state that resets itself.
DOCKER_MODULE_PROBE = "modprobe xt_addrtype"

# Stand-in reason for a blocked host that printed none: ``modprobe`` writes its
# ``FATAL`` line to stderr, but a kernel with the module simply missing can
# also fail quietly, and the exit status alone already justifies the skip.
BLOCKED_REASON = (
    "the running kernel cannot load xt_addrtype, the netfilter module dockerd "
    "needs to program its NAT rules"
)


async def blocked_kernels(entries):
    """Return the RedHat hosts whose kernel cannot load the module dockerd needs.

    A question rather than a mutation, so a non-zero answer is expected and
    nothing is raised for it: each blocked host maps to the last non-empty line
    of its own stderr, falling back to :data:`BLOCKED_REASON`. Fresh ``Host``
    objects, every connection closed in the ``finally`` so the probe never
    leaks a session; connection and privilege failures still raise. Ubuntu
    entries are never contacted -- the gap is an Enterprise Linux kernel one,
    and probing a family that does not carry it would only add a connection and
    the chance of a false skip.
    """
    redhat = [entry for entry in entries if entry.get("family") == "RedHat"]
    if not redhat:
        return {}
    hosts = [Host.from_inventory(entry) for entry in redhat]
    try:
        results = await gather_action(hosts, Shell, command=DOCKER_MODULE_PROBE, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    blocked = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [
            line.strip()
            for line in (result["stderr"] or "").splitlines()
            if line.strip()
        ]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


async def provision_docker_compose_v2(inventory, *, dry=False):
    """Install Docker CE on every Ubuntu/RedHat entry by running the docker role.

    The shared prerequisite the article awaits before its Compose deploys (and
    what :mod:`inspect_stack` runs first). For every supported entry the
    capability probe (:func:`blocked_kernels`, RedHat only) runs first and a
    blocked host is set aside before any package is sent to it; the survivors
    get one ``run_waves`` pass of the role at its model defaults -- the family
    dispatch (vendor repository arm, package names, unit handling) is the
    role's, not this script's. Entries of any other family are left alone
    entirely.

    Returns ``(blocked, report)``: the mapping of every host the kernel probe
    blocked to its reason (empty when nothing was), and the ``run_waves``
    report -- ``None`` when nothing was left to install on, or, with
    ``dry=True``, the one-wave-deep preview tree. An unreachable host or a
    rejected escalation raises ``HostConnectionError``/``PrivilegeError``; a
    failed wave raises ``CommandError`` naming the host and the command. A
    failed *capability probe* raises nothing -- it is a skip.
    """
    entries = [entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES]
    blocked = await blocked_kernels(entries)
    entries = [entry for entry in entries if entry["host"] not in blocked]
    if not entries:
        return blocked, None
    vars_set = resolve_vars(DockerVars, "docker", entries)
    report, _hosts = await run_waves(entries, docker(vars_set), dry=dry)
    return blocked, report


def print_skips(blocked):
    """One ``== Skipped (host): reason ==`` line per capability-blocked host."""
    for name, reason in blocked.items():
        print(f"== Skipped ({name}): {reason} ==")


async def main(argv=None):
    args = parse_args(__doc__, argv)
    print("Hosts:", ", ".join(entry["host"] for entry in INVENTORY))
    if not INVENTORY:
        print("No Ubuntu/RedHat hosts in the inventory; nothing to do.")
        return
    blocked, report = await provision_docker_compose_v2(INVENTORY, dry=not args.apply)
    print_skips(blocked)
    if report is None:
        print("== Nothing to provision: every supported host was skipped ==")
        return
    if args.apply:
        print("\n== Wave tree (apply phase) ==")
        print(report.tree(show_commands=True))
        print(
            "== docker compose v2 ready (the role installed Docker CE and started "
            "the daemon) =="
        )
    else:
        print("\n== Wave tree (dry preview, parked at the first fact barrier) ==")
        print(report.tree(show_commands=True))
        print("Preview only; pass --apply to install Docker on these hosts.")


if __name__ == "__main__":
    asyncio.run(main())
