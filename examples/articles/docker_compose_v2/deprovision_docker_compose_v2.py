# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the article's Docker install and application state on Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_docker_compose_v2.py``: it reverses exactly the state that helper
and the suite's Compose deploys leave behind, returning a host to the state it
had before the article ran. The live sweep calls it once per directory
boundary; no example imports or awaits it.

Deprovisioning is the reemote equivalent of::

    docker compose -f compose.yaml -f compose.production.yaml \
        --project-directory /opt/reemote-compose-article \
        --project-name reemote-compose-article down --remove-orphans   # while the files exist
    sudo rm -rf /opt/reemote-compose-article
    sudo apt-get remove -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo rm -f /etc/apt/sources.list.d/docker.sources /etc/apt/keyrings/docker.asc       # Ubuntu, via the role
    sudo dnf -y remove docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo rm -f /etc/yum.repos.d/docker-ce.repo; sudo rpm --delete-pubkey gpg-pubkey-621e9f35...  # RedHat
    sudo rm -rf /var/lib/docker            # image storage the packages leave

The uninstall itself is the docker role again, in its absent direction:
``packages_state``/``compose_package_state`` ``"absent"`` drops the derived CE
set through the family's own manager, and ``add_repo=False`` takes the Ubuntu
``.sources`` file *and* the ``docker.asc`` keyring its URL ``signed_by``
installed back with it (the role's RedHat branch has no repo-removal task, so
the vendor file is handed back by hand below). ``service_manage=False`` skips
the socket/service requests: the packager's own removal scripts stop and
disable the daemon on the way out. Only hosts the provisioning actually
managed are sent through the role pass -- one read-only probe asks for the
``docker`` binary or the managed channel file, so an already-clean host runs
nothing, exactly the contract every step in this script keeps.

What the role cannot express rides plain operations, mirroring
``examples/roles/docker.py``'s undo pass. On RedHat the vendor
``docker-ce.repo`` was laid down by ``files.download_url`` and the key by
``dnf.key``, so a file removal and a key removal are the exact inverses --
leaving the channel behind would poison every later transaction on a shared
host. ``/etc/docker`` is not package payload either, and neither is the image
storage under ``/var/lib/docker`` (created on the first pull, holding the
article's named volume); one guarded elevated shell removes it last. The
stock dependency pair the role's Ubuntu setup keeps
(``ca-certificates``, ``python3-debian``) stays, like the role demo's undo
leaves it.

The article's own state goes first: a guarded ``docker compose down`` runs
while the staged compose files still exist (gated on the files *and* the
``docker`` binary, so a host that was never provisioned sends no daemon call
and never exits 127), then ``/opt/reemote-compose-article`` -- a path this
suite owns outright -- is removed with them.

The module is importable
(``from deprovision_docker_compose_v2 import deprovision_docker_compose_v2``)
and runnable on its own; without ``--apply`` it only probes and prints what
the pass would touch::

    uv run python examples/articles/docker_compose_v2/deprovision_docker_compose_v2.py
    uv run python examples/articles/docker_compose_v2/deprovision_docker_compose_v2.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    Shell,
    dnf,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
)
from reemote.roles import DockerVars, docker
from reemote.roles.docker import DOCKER_CONF_DIR, DOCKER_KEY_ID

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from compose_article_common import (
    COMPOSE_FILES,
    INVENTORY,
    PROJECT_DIRECTORY,
    PROJECT_NAME,
    SUPPORTED_FAMILIES,
    parse_args,
)

# The role's absent direction: the derived CE set and the compose plugin go
# back through the family's own manager, the Ubuntu repository goes back via
# ``apt.sources_file(present=False)`` (keyring included), and the service is
# left to the packager scripts -- the role would otherwise try to converge
# units its own package pass has just removed.
UNINSTALL_OVERRIDES = {
    "packages_state": "absent",
    "compose_package_state": "absent",
    "add_repo": False,
    "service_manage": False,
}

# RedHat half of the role's setup arm, read off the model defaults the
# provisioning left in place: the edition-derived ``.repo`` path the
# ``files.download_url`` wrote, and the pinned signing key's rpm short id.
YUM_REPOFILE = "/etc/yum.repos.d/docker-ce.repo"

# "Did the provisioning ever manage this host?" -- the docker binary the
# package owns, or either managed channel file. Elevated for symmetry with the
# other steps (all of which need root), read-only in substance; a non-zero
# answer means "clean", so the role pass skips the host entirely instead of
# having its setup wave install the stock dependency pair on a machine the
# article never touched.
MANAGED_PROBE_COMMAND = (
    "sh -c 'command -v docker >/dev/null 2>&1 "
    "|| [ -e /etc/apt/sources.list.d/docker.sources ] "
    f"|| [ -e {YUM_REPOFILE} ]'"
)

# Bring the article stack down while its staged files still exist, so no
# orphaned container outlives the teardown: guarded on the project's own
# ``compose.yaml`` and the ``docker`` binary, scoped to the frozen project
# name, with the ``; true`` tail the modules-suite twin documents -- a host
# the article never reached sends no daemon call at all.
STACK_DOWN_COMMAND = (
    f"sh -c 'if [ -e {PROJECT_DIRECTORY}/compose.yaml ] "
    "&& command -v docker >/dev/null 2>&1; then docker compose "
    f"--project-directory {PROJECT_DIRECTORY} --project-name {PROJECT_NAME} "
    f"-f {COMPOSE_FILES[0]} -f {COMPOSE_FILES[1]} down --remove-orphans; "
    "fi; true'"
)

# The article's project directory is its own (nothing else in the suite or on
# the demo hosts lives under ``/opt/reemote-compose-article``), so -- unlike
# the modules twin's shared ``/srv/app`` -- it goes whole, env file, staged
# assets and overlay included.
PROJECT_CLEANUP_COMMAND = f"sh -c 'rm -rf {PROJECT_DIRECTORY}'"

# The image storage Docker creates on its first pull; not package payload, so
# package removal leaves it behind -- with it the article's retained named
# volume. The ``[ -d ]`` test keeps the step a no-op where it was never made;
# a busy storage mount fails the ``rm`` and is reported as a ``CommandError``
# naming the host rather than silently ignored.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/docker ]; then rm -rf /var/lib/docker; fi'"
)


def cleanup_docker(host):
    """The residue the role's absent pass cannot name, in removal order.

    The branches read only ``host.family`` -- static inventory data -- so the
    deploy is as deterministic as the role's own body, and every request is
    fact-gated: an already-clean host plans nothing. RedHat loses the vendor
    ``.repo`` file (the exact inverse of the role's ``files.download_url``) and
    the imported signing key; both families lose ``/etc/docker``, which no
    package owns once the daemon configuration is gone.
    """
    if host.family not in SUPPORTED_FAMILIES:
        return
    if host.family == "RedHat":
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
        files.directory,
        name=f"Remove {DOCKER_CONF_DIR}",
        path=DOCKER_CONF_DIR,
        present=False,
        sudo=True,
    )


async def _run_shell(entries, command):
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    Every step is elevated, mirroring the provisioning helpers: the daemon
    call and the cleanups touch root-owned state. Each command carries its own
    ``sh -c`` so the whole compound body lands inside one escalation; a
    non-zero exit raises ``CommandError`` naming the host.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def managed_hosts(entries):
    """Return the supported entries whose host the provisioning left Docker on.

    One read-only :data:`MANAGED_PROBE_COMMAND` pass over ``entries``; the
    survivors keep their inventory order. Fresh ``Host`` objects closed in the
    ``finally``, same connection contract as every other helper here.
    """
    if not entries:
        return []
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=MANAGED_PROBE_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return [entry for entry in entries if results[entry["host"]]["exit_status"] == 0]


async def deprovision_docker_compose_v2(inventory):
    """Take the article stack down, then hand Docker back, Ubuntu/RedHat only.

    The mirror of ``provision_docker_compose_v2.provision_docker_compose_v2``:
    every supported entry gets the guarded ``down`` and the project-directory
    removal (both no-ops on a clean host), the role's absent pass runs only
    where the probe found the provisioning's footprint, the plain cleanup
    follows on those same hosts, and the guarded storage removal closes over
    all supported entries. Entries of any other family are never contacted.
    Same error contract as the twin: unreachable hosts and rejected
    escalations raise ``HostConnectionError``/``PrivilegeError``, a failing
    transaction or shell raises ``CommandError`` naming the host. The helper
    prints nothing -- the caller owns the output.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return
    await _run_shell(supported, STACK_DOWN_COMMAND)
    await _run_shell(supported, PROJECT_CLEANUP_COMMAND)
    managed = await managed_hosts(supported)
    if managed:
        vars_set = resolve_vars(
            DockerVars, "docker", managed, overrides=UNINSTALL_OVERRIDES
        )
        await run_waves(managed, docker(vars_set))
        await run(managed, cleanup_docker)
    await _run_shell(supported, STORAGE_CLEANUP_COMMAND)


async def main(argv=None):
    args = parse_args(__doc__, argv)
    print("Hosts:", ", ".join(entry["host"] for entry in INVENTORY))
    if not INVENTORY:
        print("No Ubuntu/RedHat hosts in the inventory; nothing to do.")
        return
    if not args.apply:
        managed = await managed_hosts(INVENTORY)
        print(
            "Would remove Docker CE on:",
            ", ".join(entry["host"] for entry in managed) or "(none: every host is clean)",
        )
        print(
            "Every supported host loses the guarded stack down, the project "
            "directory and any image storage; the role's absent pass and the "
            "residue cleanup run only on the hosts named above."
        )
        print("Preview only; pass --apply to hand these hosts back.")
        return
    await deprovision_docker_compose_v2(INVENTORY)
    print("== Docker removed (host back to its pre-article state) ==")


if __name__ == "__main__":
    asyncio.run(main())
