# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Incus on the demo hosts after the incus examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_incus.py``, walking its barriers back in the opposite
order::

    sudo/doas sh -c 'incus delete -f <name>'                   # live instances
    sudo/doas sh -c 'gpasswd -d <login user> <socket group>'  # the grant
    sudo systemctl disable --now incus            # Ubuntu and RedHat units
    doas rc-service incusd stop && doas rc-update del incusd    # Alpine
    sudo dnf -y remove incus incus-client epel-release          # RedHat
    sudo rm /etc/yum.repos.d/neelc_incus.repo     # the Copr repo file
    doas apk delete incus incus-client incus-openrc             # Alpine
    sudo apt-get purge -y incus incus-client      # Ubuntu
    sudo rm -rf /var/lib/incus        # after killing stray monitors and unmounting

Provisioning ran install -> service start -> probe-gated ``incus admin init
--minimal`` -> the guarded ``default``-profile root-device repair ->
``usermod -aG <socket group>``, so the teardown undoes the group
grant first (the user comes from the inventory exactly as the grant did, the
group is read off the surviving socket exactly as the grant read it, and a
membership guard keeps a host that was never granted a no-op), then stops and
disables the daemon -- ``systemd.service`` on the two sudo families,
``openrc.service`` with the ``incusd`` name on Alpine -- then removes the
packages per family and the ``neelc_incus`` repo file with
``dnf.repo(present=False)`` plus the EPEL release RPM the deploy installed
beside it (both listed in issue #107's residue). The instance removal comes
first because it is the only step that needs the daemon alive: a container still
running when the service is stopped keeps its ``lxc monitor`` process behind as
an orphan that no later ``incus`` command can reach, and a re-provisioned daemon
re-adopts it -- ``incus info`` then reports a ``Started`` date from the previous
life, and the next ``incus launch`` fails with ``Failed instance creation: The
instance is already running``. Deleting each listed instance with ``-f`` (which
stops a running one) therefore runs ahead of the group revoke, escalated like
every other step, and is a no-op where no client or no instance is present. A
delete that fails is not fatal: killing the container's own ``lxc monitor`` is
what the daemon notices, so the monitors go down and the delete is retried once,
and an instance that still resists destruction is reported with the daemon's own
message rather than raised -- stopping the whole removal there would strand the
packages, the grant and the state tree below it.

The profile root-device repair needs no undoing of its own: the device lives in
the daemon state tree the last action removes. The ``/var/lib/incus`` tree is
what the ``--minimal`` init created and no package transaction is guaranteed to
take it back, so one guarded elevated action removes it last -- first killing any
container monitor still attached to the tree (the safety net for a host already
orphaned by an interrupted teardown; the bracket in the pattern keeps
``pkill -f`` from matching this very shell, whose command line also names the
path), then lazily unmounting every mount under it (``guestapi``, ``shmounts``
and the per-instance ``devices`` bind mounts) that the daemon leaves behind once
any instance has run there, because a plain recursive delete over a live mount
exits "Device or resource busy". Every removal is fact-gated, so a host that was
never provisioned sends nothing.

The module is runnable on its own::

    uv run python examples/modules/incus/deprovision_incus.py
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Callable, Generator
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
    apk,
    apt,
    dnf,
    gather_action,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import (
    ADMIN_GROUP,
    ADMIN_SOCKETS,
    ALPINE_PACKAGES,
    COPR_REPO_ID,
    EPEL_PACKAGES,
    ESCALATORS,
    INCUS_PACKAGES,
    OPENRC_SERVICE_NAME,
    SERVICE_NAME,
    _login_user,
)

# The daemon's initialized state: created by the provisioner's ``incus admin
# init --minimal``, owned by no package guarantee. Guarded on existence. A
# container that outlived the daemon keeps the tree busy from inside it and
# squats on the instance's cgroup path, so its monitor is killed unconditionally
# first -- an already-purged host has no tree left to guard on but still holds the
# orphan, which is what poisons the next launch; the ``[l]xc`` bracket stops the
# pattern from matching this very shell, whose command line also names the path.
# Then every mount under the tree (``guestapi``, ``shmounts`` and the per-instance
# ``devices`` bind mounts) is detached deepest-first (the ``sort -r``) before the
# delete; dropping umount's stderr keeps a host that never launched an instance a
# pure no-op delete.
MONITOR_KILL_COMMAND = 'pkill -f "[l]xc monitor.*/var/lib/incus" || true'
DATA_CLEANUP_COMMAND = (
    "sh -c '"
    f'{MONITOR_KILL_COMMAND}; '
    "if [ -d /var/lib/incus ]; then "
    'findmnt -rno TARGET | grep "^/var/lib/incus" | sort -r '
    "| xargs -r -n1 umount -l 2>/dev/null; "
    "rm -rf /var/lib/incus; fi'"
)

# Every instance the daemon still lists, force-deleted (``-f`` stops a running
# instance and takes its snapshots along with it). ``--all`` is deliberately not
# used: it is newer than the oldest client in the fleet matrix, and a name loop
# reads exactly the list the examples wrote. Guarded on the client existing, so a
# host whose packages are already gone sends nothing.
#
# A delete that fails is reported rather than fatal, and retried once after the
# containers' own monitors are killed. Both halves matter. A daemon that adopted a
# container which outlived an earlier interrupted teardown cannot always stop it
# politely -- the fleet answers "Stopping the instance failed: Failed to destroy
# apparmor namespace: ... File .../incus-reemote-example not found" when the
# profile is already gone, and "... not found" for a rootfs the interrupted
# teardown deleted -- and refusing to continue would strand the packages, the group
# grant and the whole state tree below it. Killing the ``lxc monitor`` of an
# instance the daemon cannot reach is what the daemon then notices: the container
# is gone, the second ``incus delete`` only has to drop the record, and the short
# wait gives the daemon time to see it before that retry runs.
INSTANCE_CLEANUP_BODY = (
    "if ! command -v incus >/dev/null 2>&1; then exit 0; fi; "
    'note=""; '
    'destroy() { for n in $(incus list --format csv 2>/dev/null | cut -d, -f1); do '
    'if err=$(incus delete -f "$n" 2>&1); then :; else '
    'note="$note$n: $err "; fi; done; }; '
    "destroy; "
    'if [ -n "$note" ]; then note=""; '
    'pkill -f "[l]xc monitor.*/var/lib/incus" 2>/dev/null; '
    'i=0; while [ "$i" -lt 5 ]; do '
    "incus list --format csv 2>/dev/null | grep -q . || break; "
    'sleep 1; i=$((i+1)); done; destroy; fi; '
    'if [ -n "$note" ]; then echo "could not destroy instance $note" >&2; fi; '
    "exit 0"
)
INSTANCE_CLEANUP_COMMAND = f"sh -c {shlex.quote(INSTANCE_CLEANUP_BODY)}"


def unstart_systemd(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the ``incus`` unit the starter pass enabled."""
    yield op(
        systemd.service,
        name="Stop and disable Incus",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def unstart_openrc(host: Host) -> Generator[OperationRequest]:
    """Alpine's mirror: stop and del the ``incusd`` OpenRC service."""
    yield op(
        openrc.service,
        name="Stop and disable Incus",
        service=OPENRC_SERVICE_NAME,
        running=False,
        enabled=False,
        doas=True,
    )


def remove_incus_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the daemon and client debs."""
    yield op(
        apt.packages,
        name="Remove Incus",
        packages=INCUS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_incus_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the RPMs and the EPEL release, then the Copr file.

    One ``dnf.packages`` request over the union of the two install steps
    (daemon/client plus epel-release), then ``dnf.repo`` with ``present=False``
    takes back ``/etc/yum.repos.d/neelc_incus.repo`` -- the residue item
    issue #107 lists. Both fact-gated, both elevated.
    """
    yield op(
        dnf.packages,
        name="Remove Incus and epel-release",
        packages=INCUS_PACKAGES + EPEL_PACKAGES,
        present=False,
        sudo=True,
    )
    yield op(
        dnf.repo,
        name="Remove the Incus Copr repository",
        src=COPR_REPO_ID,
        present=False,
        sudo=True,
    )


def remove_incus_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: delete all three apks, the OpenRC scripts included."""
    yield op(
        apk.packages,
        name="Remove Incus",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


# Per family: package teardown and the service-units deploy that must precede
# it, keyed exactly like the provisioner's tables.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_incus_apt,
    "RedHat": remove_incus_dnf,
    "Alpine": remove_incus_apk,
}

STOPPERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": unstart_systemd,
    "RedHat": unstart_systemd,
    "Alpine": unstart_openrc,
}


async def _delete_instances(entries: list[dict[str, Any]], family: str) -> None:
    """Force-delete every instance the daemon still lists on each host.

    Runs while the service is still up -- the only step that must -- over the
    same family escalation as the rest of the teardown. Deleting through the
    daemon is what keeps a container from outliving it: an orphaned
    ``lxc monitor`` is invisible to every later ``incus`` command, and when a
    re-provisioned daemon adopts it again the next ``incus launch`` of that name
    fails with "The instance is already running". The command guards on the
    client and tolerates an instance the daemon cannot destroy -- it kills the
    monitors, waits briefly and retries, then prints the daemon's message -- so
    the only failures that reach the caller are transport- and
    escalation-level ones; a host that was never provisioned (or was already
    purged) sends nothing.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=INSTANCE_CLEANUP_COMMAND, **ESCALATORS[family]
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, INSTANCE_CLEANUP_COMMAND, result["exit_status"], result["stderr"]
            )
        note = (result["stderr"] or "").strip()
        if note:
            print(f"== Left behind on {name}: {note} ==")


async def _revoke_group(entries: list[dict[str, Any]], family: str) -> None:
    """Drop each host's SSH login user out of the admin group again.

    The mirror of ``_grant_group``: grouped by login user so one revoke serves
    every host sharing it, escalated the family's own way. The group is read
    off the surviving admin socket exactly as the grant read it -- Alpine's is
    ``incus``, not ``incus-admin`` -- falling back to :data:`ADMIN_GROUP` where
    no socket is left to stat (a teardown after an already-removed package is a
    no-op there, because the fallback name has no membership to undo either).
    The command is ``gpasswd -d`` rather than ``usermod -rG``, the form
    ``examples/roles/docker.py`` already uses, because shadow-utils only grew
    ``-r`` after 4.8.1 -- Ubuntu 22.04's ``usermod`` answers ``invalid option
    -- 'r'`` and exits 2, the same usage failure that is indistinguishable from
    "not a member". The guard therefore tests *membership* (``id -nG``) instead
    of the group's existence, so a host whose user was never granted sends
    nothing and a host that was gets a real removal.
    """
    escalate = ESCALATORS[family]
    by_user: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_user.setdefault(_login_user(entry), []).append(entry)
    for username, owned in by_user.items():
        quoted = shlex.quote(username)
        body = (
            'grp=""; '
            f"for s in {' '.join(ADMIN_SOCKETS)}; do "
            'if [ -S "$s" ]; then grp=$(stat -c %G "$s"); break; fi; '
            "done; "
            f'grp=${{grp:-{ADMIN_GROUP}}}; '
            f"if id -nG {quoted} 2>/dev/null | grep -qw \"$grp\"; then "
            f'gpasswd -d {quoted} "$grp"; fi'
        )
        command = f"sh -c {shlex.quote(body)}"
        hosts = [Host.from_inventory(entry) for entry in owned]
        try:
            results = await gather_action(hosts, Shell, command=command, **escalate)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(name, command, result["exit_status"], result["stderr"])


async def deprovision_incus(inventory: list[dict[str, Any]]) -> None:
    """Tear the Incus stack back down on every supported inventory host.

    The mirror of ``provision_incus`` in reverse: force-delete any instance the
    examples launched, revoke the group grant, stop and disable the service,
    remove the family's packages and repo file, then the guarded daemon-data
    cleanup. Unknown families are never contacted. Same error contract as the
    provisioner: typed transport/escalation/transaction errors naming the host.
    """
    for family, stop_deploy in STOPPERS.items():  # same family keys as DEPROVISIONERS
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        await _delete_instances(entries, family)
        await _revoke_group(entries, family)
        await run(entries, stop_deploy)
        await run(entries, DEPROVISIONERS[family])

    for family, flags in ESCALATORS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results = await gather_action(
                hosts, Shell, command=DATA_CLEANUP_COMMAND, **flags
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name, DATA_CLEANUP_COMMAND, result["exit_status"], result["stderr"]
                )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning incus on: {', '.join(hosts)} ==")
    try:
        await deprovision_incus(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== incus removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
