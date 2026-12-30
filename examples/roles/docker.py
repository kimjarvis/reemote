# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``docker`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.docker`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``docker`` role mapping (``edition``, ``users``,
   ``daemon_options``, ``restart_handler_state`` and the rest of the
   :class:`~reemote.roles.docker.DockerVars` fields) is bound under the bare
   field names, the
   call-site ``DOCKER_OVERRIDES`` below wins over them, and a bad value raises
   before any host is contacted.
3. Build the deploy -- ``docker(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``fact`` barriers (the ``LinuxDistribution``
   release read, the RedHat repo-file ``FileExists`` guard and the
   ``control`` key fetch behind it, and the ``Groups`` getent gate before the
   user memberships),
   its two checkpoints and the ``restart docker`` handler sit *inside* the
   body, not in separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the distribution and
group reads are ``fact`` barriers, not factory IO, the Ubuntu signing key is
fetched by ``apt.sources_file`` itself, and the RedHat key/repo pair rides the
body's ``FileExists`` guard plus a ``control`` fetch -- so ``docker(vars_set)``
is *called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``DOCKER_OVERRIDES`` (``users=("supervisor",)`` plus two ``daemon_options``) is
handed to ``resolve_vars`` and wins over the inventory's ``docker`` role
mapping for every host, so the demonstration exercises the ``/etc/docker/
daemon.json`` write, the ``restart docker`` handler it notifies, and the
``docker`` group membership -- not just the package install. Overrides and the
inventory mapping both use the model's bare field names -- there is no key
prefix anywhere. Precedence is model defaults < inventory role mapping < these
overrides.

One behaviour to watch on a real host: because ``run_waves`` keeps each
connection open for the whole run, a *new* group membership lands on the next
pass -- the Ansible role's ``meta: reset_connection`` reconnected the open SSH
session so ``supervisor`` could run ``docker`` within the same play. Here, log
out and back in (or rerun) after the first pass that adds a user.

Installing and running
----------------------

The role renders nothing: its only template is ``daemon.json``, produced with
the standard library's ``json.dumps``, so no ``reemote[templates]`` extra is
needed. Run it with::

    uv run python examples/roles/docker.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing. A converged rerun is the honest preview: run the whole
program a second time and it reports no change and queues no restart, because
the repository and packages are in place, the daemon.json is byte-identical,
the service is running and enabled, and the user is already in the group -- so
neither ``Install Docker packages.`` nor ``Configure Docker daemon options.``
changes, and with no notification the handler wave is empty. On a RedHat host
the converged rerun additionally fetches nothing: the ``FileExists`` guard on
the managed ``.repo`` file skips the key and repo downloads entirely.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.

Skipping a kernel that cannot run Docker
----------------------------------------

One EL10 condition is not a package the role can install: dockerd programs its
bridge and NAT through an ``iptables -t nat -A ... -m addrtype`` rule served by
the ``xt_addrtype`` kernel module, and an altarch build that ships no ``xt_*``
modules makes that append die with "Extension addrtype ... not supported, missing
kernel module" -- the daemon exits and ``systemctl start docker`` never returns
(both an issue-#107 class D host/kernel condition). Rather than report a failure
the operator cannot act on, ``main`` probes every supported host for the module
up front with one elevated ``modprobe xt_addrtype`` action and, when no host's
kernel can supply it, prints a skip and exits 0 without deploying or undoing
anything -- a control-side capability gate, since whether a kernel module is
present is a property of the running kernel rather than the distribution name.
A kernel that has the module (loadable
or built in, as Ubuntu and a normal EL kernel do) makes ``modprobe`` exit 0 and the
demo runs unchanged.

Undoing the demo
----------------

The program does not leave Docker on the hosts: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass is a guarded action plus a
plain ``run`` over the same inventory, not the role -- the role converges
toward the present direction, so handing the machine back needs the removal
direction of the very operations it used. First one elevated, existence-gated
shell action drops each demo user from the ``docker`` group while the group
still exists (``server.user`` has no append-inverse: its ``groups`` without
``append`` would *replace* the user's whole membership set, not subtract).
Then the deploy: ``systemd.service`` down-and-disables ``docker`` and the
``docker.socket`` activation unit the role converged beside it (D11); the
repository goes back (Ubuntu one ``apt.sources_file`` with ``present=False``,
which takes the ``docker.sources`` file *and* the ``docker.asc`` keyring its
URL ``signed_by`` installed, RedHat the ``files.download_url``-installed
``docker-ce.repo`` as a plain file plus ``dnf.key(keyid=DOCKER_KEY_ID)`` --
the role lays that repo down as a file, not a ``dnf.repo`` section); the
whole derived package set -- the edition quartet, ``containerd.io``,
``docker-buildx-plugin`` and ``docker-compose-plugin`` -- is removed with the
family's own manager (``purge=True`` on apt); and two ``files`` requests name
what no package owns, ``/etc/docker/daemon.json`` and the ``/etc/docker``
directory itself. No drop-in undo is needed: the example never sets
``service_start_command``, so the role wrote no ``ExecStart`` override. The
stock dependency pair (``ca-certificates``, ``python3-debian``) stays, like
the fluentd example's undo leaves its dependency pair. Every request is
fact-gated, so an already-clean host or a re-run plans nothing.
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
    apt,
    dnf,
    files,
    gather_action,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import DockerVars, docker
from reemote.roles.docker import (
    DAEMON_JSON_PATH,
    DOCKER_CONF_DIR,
    DOCKER_KEY_ID,
    DOCKER_SOCKET_UNIT,
    derive_packages,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``users`` turns on the getent gate and the membership wave for the inventory's
# own SSH user, and ``daemon_options`` turns on the daemon.json write and the
# ``restart docker`` handler it notifies, so the demonstration covers the full
# stream, not just the packages. Overrides use the model's bare field
# names -- the same names the inventory's ``docker`` role mapping uses -- and
# win over it for every host.
DOCKER_OVERRIDES = {
    "users": ("supervisor",),
    "daemon_options": {
        "log-driver": "json-file",
        "log-opts": {"max-size": "10m"},
    },
}

# The two families the role acts on; the undo pass filters on the same
# inventory key the role's own family guard reads.
FAMILIES = ("Ubuntu", "RedHat")

# The undo's footprint, read off the model defaults the example leaves in
# place: the edition-derived package set plus the compose plugin the role
# installs by default, the sources-file name and signing URL exactly as
# :func:`~reemote.roles.docker.docker_plan` derives the Ubuntu pair, and the
# RedHat ``.repo`` path from the same edition. The overrides win over the
# inventory, so the demo users are known statically too.
_DEFAULTS = DockerVars()
DOCKER_PACKAGES = (*derive_packages(_DEFAULTS.edition), _DEFAULTS.compose_package)
DOCKER_SOURCES_NAME = _DEFAULTS.apt_filename
DOCKER_SIGNED_BY = f"{_DEFAULTS.repo_url}/ubuntu/gpg"
YUM_REPOFILE = f"/etc/yum.repos.d/docker-{_DEFAULTS.edition}.repo"
DEMO_USERS = DOCKER_OVERRIDES["users"]

# The append-inverse ``server.user`` does not offer: subtract only the docker
# membership, guarded on the group's existence (it is package-owned, so an
# already-purged host runs nothing), and ``|| true`` absorbs gpasswd's "not a
# member" exit for a host the demo never reached.
_GROUP_UNDO_STEPS = "; ".join(
    f"gpasswd -d {user} docker || true" for user in DEMO_USERS
)
DOCKER_GROUP_UNDO_COMMAND = (
    f"sh -c 'if getent group docker >/dev/null 2>&1; then {_GROUP_UNDO_STEPS}; fi'"
)


def undo_docker(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back, in removal order.

    Service down before the packages go (the unit file must exist for
    ``systemctl disable --now``), and the socket-activation unit goes with it:
    the role starts and enables ``docker.socket`` beside the service (D11), so
    handing the machine back stops and disables it too. The repository follows
    so no later transaction re-reads a dead channel, then the package set, then
    the daemon configuration no package owns. The branches read only
    ``host.family`` -- static inventory data -- so the deploy is as
    deterministic as the role's own body, and every request is fact-gated:
    a host the demo never touched plans nothing.
    """
    if host.family not in FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable docker",
        service="docker",
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name=f"Stop and disable {DOCKER_SOCKET_UNIT}",
        service=DOCKER_SOCKET_UNIT,
        running=False,
        enabled=False,
        sudo=True,
    )
    if host.family == "Ubuntu":
        # present=False on a URL-signed sources_file removes the .sources
        # file and the keyring the URL installed beside it.
        yield op(
            apt.sources_file,
            name="Remove the Docker CE repository",
            filename=DOCKER_SOURCES_NAME,
            signed_by=DOCKER_SIGNED_BY,
            present=False,
            sudo=True,
        )
        yield op(
            apt.packages,
            name="Remove the Docker packages",
            packages=DOCKER_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        # The role's RedHat repo is a files.download_url of docker-ce.repo, not a
        # dnf.repo section, and its key rides a dnf.key import: a file removal
        # and a key removal are the exact inverses.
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
            name="Remove the Docker packages",
            packages=DOCKER_PACKAGES,
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {DAEMON_JSON_PATH}",
        path=DAEMON_JSON_PATH,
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


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Drop the group memberships, then run the undo deploy over both families."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    # The membership action runs while the package-created group still exists;
    # its guarded ``if`` makes it a no-op on a host that never had one.
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=DOCKER_GROUP_UNDO_COMMAND, sudo=True
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                DOCKER_GROUP_UNDO_COMMAND,
                result["exit_status"],
                result["stderr"],
            )
    await run(entries, undo_docker)
    print("\n== Undo pass: docker, repository, key, memberships and config removed ==")


#: dockerd's NAT setup needs the kernel's ``xt_addrtype`` module; ``modprobe``
#: exits 0 when it is loadable or built in and non-zero only when the running
#: kernel truly lacks it -- exactly the EL10 altarch gap this example skips on.
DOCKER_MODULE_PROBE = "modprobe xt_addrtype"


async def docker_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The ``FAMILIES`` entries whose kernel can load the module dockerd needs.

    Returns ``None`` when the inventory holds no Ubuntu/RedHat host at all --
    there is then nothing to gate and ``main`` runs its no-op deploy unchanged --
    and otherwise the supported subset on which ``modprobe xt_addrtype`` exits 0.
    An empty subset is the blocked case the demo skips. Connection handling
    mirrors :func:`undo_demo`: fresh hosts, one elevated ``Shell`` action, every
    connection closed in the ``finally`` so the probe never leaks a session.
    """
    supported = [entry for entry in entries if entry.get("family") in FAMILIES]
    if not supported:
        return None
    hosts = [Host.from_inventory(entry) for entry in supported]
    try:
        results = await gather_action(
            hosts, Shell, command=DOCKER_MODULE_PROBE, sudo=True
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

        # Capability gate (issue #107 class D): dockerd cannot start on a kernel
        # without xt_addrtype, and no package installs one. Skip cleanly when no
        # supported host has it -- returning before ``inventory`` is armed, so the
        # undo finally touches no host and prints no teardown of a demo that never
        # ran -- and otherwise narrow the demo to the hosts that do.
        capable = await docker_capable(entries)
        if capable is not None:
            if not capable:
                print(
                    "\n== Skipped: no host's kernel can load xt_addrtype, the netfilter"
                    " module dockerd needs to program its NAT rules -- an EL10 altarch"
                    " kernel gap the role cannot install around =="
                )
                return
            entries = capable

        # Arm the undo pass now that the demo will really deploy (the capability
        # probe above only read module state and installed nothing), then resolve
        # the role's variables: the inventory's docker role mapping, overlaid with
        # the call-site overrides. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- not mid-run.
        inventory = entries
        vars_set = resolve_vars(DockerVars, "docker", inventory, overrides=DOCKER_OVERRIDES)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = docker(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, the repo setup and packages, the
        # packages checkpoint, the daemon configure and its checkpoint, the
        # restart handler, then the Groups gate and the memberships.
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
        # or the role body's own hard error: the gathered distribution carries
        # no VERSION_CODENAME for the repository's Suites, a host declared into
        # the RedHat family gathers a distribution outside it, or a non-empty
        # users list runs while the docker group does not exist after the
        # install. Each is raised at its barrier, before the requests it gates
        # are built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # host is parked mid-install with a dead download.docker.com channel
        # that poisons every later apt transaction. Broad ``Exception``
        # catching, ``demo_ok``-gated re-raise: same contract as the apache
        # example's restore finally -- a stranded install on an otherwise
        # clean run must fail the program, a teardown hiccup on a failed run
        # must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
