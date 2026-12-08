# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Incus on the demo hosts after the incus examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_incus.py``, walking its four family barriers back in the opposite
order::

    sudo/gp doas sh -c 'gpasswd -d <login user> incus-admin'  # the grant
    sudo systemctl disable --now incus            # Ubuntu and RedHat units
    doas rc-service incusd stop && doas rc-update del incusd    # Alpine
    sudo dnf -y remove incus incus-client epel-release          # RedHat
    sudo rm /etc/yum.repos.d/neelc_incus.repo     # the Copr repo file
    doas apk delete incus incus-client incus-openrc             # Alpine
    sudo apt-get purge -y incus incus-client      # Ubuntu
    sudo rm -rf /var/lib/incus                   # the --minimal preseed's state

Provisioning ran install -> service start -> probe-gated ``incus admin init
--minimal`` -> ``usermod -aG incus-admin``, so the teardown undoes the group
grant first (the user comes from the inventory exactly as the grant did, and a
``getent`` guard keeps a host without the group a no-op), then stops and
disables the daemon -- ``systemd.service`` on the two sudo families,
``openrc.service`` with the ``incusd`` name on Alpine -- then removes the
packages per family and the ``neelc_incus`` repo file with
``dnf.repo(present=False)`` plus the EPEL release RPM the deploy installed
beside it (both listed in issue #107's residue). The ``/var/lib/incus`` tree is
what the ``--minimal`` init created and no package transaction is guaranteed to
take it back, so one guarded elevated action removes it last. Every removal is
fact-gated, so a host that was never provisioned sends nothing.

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
# init --minimal``, owned by no package guarantee. Guarded on existence.
DATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/incus ]; then rm -rf /var/lib/incus; fi'"
)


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


async def _revoke_group(entries: list[dict[str, Any]], family: str) -> None:
    """Drop each host's SSH login user out of ``incus-admin`` again.

    The mirror of ``_grant_group``: grouped by login user so one revoke serves
    every host sharing it, escalated the family's own way. The command is
    ``gpasswd -d`` rather than ``usermod -rG``, the form ``examples/roles/docker.py``
    already uses, because shadow-utils only grew ``-r`` after 4.8.1 -- Ubuntu
    22.04's ``usermod`` answers ``invalid option -- 'r'`` and exits 2, the same
    usage failure that is indistinguishable from "not a member". The guard
    therefore tests *membership* (``id -nG``) instead of the group's existence,
    so a host whose user was never granted sends nothing and a host that was
    gets a real removal.
    """
    escalate = ESCALATORS[family]
    by_user: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_user.setdefault(_login_user(entry), []).append(entry)
    for username, owned in by_user.items():
        command = (
            f"sh -c 'if id -nG {shlex.quote(username)} 2>/dev/null "
            f"| grep -qw {ADMIN_GROUP}; then "
            f"gpasswd -d {shlex.quote(username)} {ADMIN_GROUP}; fi'"
        )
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

    The mirror of ``provision_incus`` in reverse: revoke the group grant, stop
    and disable the service, remove the family's packages and repo file, then
    the guarded daemon-data cleanup. Unknown families are never contacted. Same
    error contract as the provisioner: typed transport/escalation/transaction
    errors naming the host.
    """
    for family, stop_deploy in STOPPERS.items():  # same family keys as DEPROVISIONERS
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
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
