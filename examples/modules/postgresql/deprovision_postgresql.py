# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision PostgreSQL after the postgresql examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_postgresql.py``, walking its barriers back in the opposite order::

    sudo systemctl stop postgresql && sudo systemctl disable postgresql
    sudo rm -rf /var/lib/pgsql/data            # RedHat, guarded
    sudo apt-get purge -y postgresql postgresql-contrib postgresql-*...
    sudo dnf -y remove postgresql postgresql-server postgresql-contrib
    sudo dnf -y module reset postgresql      # only where modularity exists

The unit goes down first -- while the server package is still installed, so
``systemd.service`` (``running=False``, ``enabled=False``) can talk to a unit
file that still exists; the request is fact-gated, so an already-stopped host
sends nothing. Then the cluster storage the provisioner created: on Enterprise
Linux ``postgresql-setup --initdb`` wrote ``/var/lib/pgsql/data`` and the RPM
created the ``postgres`` account, neither of which ``dnf remove`` fully takes
back, so one guarded elevated action deletes the data directory only when its
``PG_VERSION`` marker is there (the same test the initialization used) and
``userdel``s the account only while it exists. On Ubuntu the apt transaction
owns all of that -- ``postgresql-common``'s postrm drops the registered cluster
and the ``postgres`` user on purge -- so the reversal is packages: one
``apt.packages`` request with ``present=False, purge=True`` for the two named
debs, then a guarded ``dpkg -l 'postgresql*'`` sweep that purges the versioned
server and client debs the metapackage pulled in (``postgresql-16`` etc.) and
that a named purge alone would orphan -- run non-interactively, because a
``postrm`` allowed to ask a question stops the whole teardown dead. The RedHat
transaction names the union of client, server and contrib so no stream-installed
RPM survives either.

Last, the EL9 module stream. ``dnf module disable`` would leave an explicit
disable mark the host never had, and no operation inverts ``enable`` -- but
``dnf -y module reset`` returns the stream to exactly the unmarked default it
had before provisioning, so the teardown rides one guarded elevated action
instead: ``dnf -q module list postgresql`` first checks the host has
modularity at all, so an EL10 host whose DNF5 has no ``module`` verb fails the
guard and resets nothing. Alpine is never contacted: no ``PROVISIONERS`` entry
there, and none here either.

The module is runnable on its own::

    uv run python examples/modules/postgresql/deprovision_postgresql.py
"""

import asyncio
import json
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
    apt,
    dnf,
    gather_action,
    op,
    run,
    systemd,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_postgresql import (
    PG_SERVICE,
    REDHAT_PG_MODULE,
    REDHAT_PG_PACKAGES,
    UBUNTU_PG_PACKAGES,
)

# The client RPM the server pulls in as a dependency on Enterprise Linux: the
# base image has no psql, so removing it by name is part of the exact reversal.
REDHAT_REMOVED_PACKAGES = ("postgresql", *REDHAT_PG_PACKAGES)

# RedHat leftovers ``dnf remove`` does not take back: the initialized data
# directory (guarded on the same PG_VERSION marker initdb's guard tested) and
# the RPM-created account (guarded on existing). A never-provisioned host
# matches neither test and exits 0 unchanged.
PGDATA_CLEANUP_COMMAND = (
    "sh -c 'if [ -s /var/lib/pgsql/data/PG_VERSION ]; then "
    "rm -rf /var/lib/pgsql/data; fi; "
    "if id postgres >/dev/null 2>&1; then userdel postgres; fi'"
)

# Ubuntu: purge the versioned debs the metapackage brought in. ``dpkg -l`` with
# the glob lists them (and the meta names again, harmlessly); the ``ii`` filter
# keeps installed rows only, and an empty list skips the purge entirely.
#
# The purge carries the library's own non-interactive apt preamble -- the one
# ``apt.packages`` emits through ``_noninteractive_apt`` and that the request
# above rides -- because this command is written out by hand. Without it,
# ``postgresql-14.postrm`` on jammy starts ``/usr/share/debconf/frontend`` and
# blocks reading the piped stdin that never answers: the teardown hangs at its
# budget, and the kill that follows leaves a transaction holding the dpkg
# frontend lock (issue #123). ``--force-confdef``/``--force-confold`` keep the
# existing config files, exactly as on the library path.
UBUNTU_PG_SWEEP_COMMAND = (
    "sh -c 'pkgs=$(dpkg -l \"postgresql*\" 2>/dev/null | awk \"/^ii/ {print \\$2}\"); "
    "if [ -n \"$pkgs\" ]; then DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" '
    '-o Dpkg::Options::="--force-confold" '
    "purge $pkgs; fi'"
)

# RedHat: undo the EL9 ``dnf.module`` enable the provisioner may have run.
# ``reset`` (not ``disable``) is the true inverse -- it clears the stream mark
# instead of replacing it -- and the ``module list`` guard skips EL10 hosts,
# whose DNF5 has no modularity and rejects the verb outright.
MODULE_RESET_COMMAND = (
    f"sh -c 'if dnf -q module list {REDHAT_PG_MODULE} >/dev/null 2>&1; "
    f"then dnf -y module reset {REDHAT_PG_MODULE}; fi'"
)


def stop_postgresql(host: Host) -> Generator[OperationRequest]:
    """Stop and disable ``postgresql.service`` (fact-gated on the unit state)."""
    yield op(
        systemd.service,
        name="Stop and disable postgresql",
        service=PG_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )


def remove_postgresql_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the two debs the provisioner named."""
    yield op(
        apt.packages,
        name="Remove postgresql and postgresql-contrib",
        packages=UBUNTU_PG_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_postgresql_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove client, server and contrib in one transaction."""
    yield op(
        dnf.packages,
        name="Remove postgresql, postgresql-server and postgresql-contrib",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Family package teardowns; the module reset runs as RedHat's own last barrier,
# as one guarded shell action (see MODULE_RESET_COMMAND).
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_postgresql_apt,
    "RedHat": remove_postgresql_dnf,
}


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check its exit."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, f"sudo {command}", result["exit_status"], result["stderr"])


async def deprovision_postgresql(inventory: list[dict[str, Any]]) -> None:
    """Tear the PostgreSQL server back down on the Ubuntu and RedHat hosts.

    The mirror of ``provision_postgresql`` in reverse: service down, cluster
    storage gone, packages out, module stream reset -- with the same
    barrier rhythm, the guards riding inside the elevated actions themselves.
    Other families are never contacted. Same error contract as the provisioner.
    """
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    supported = ubuntu + redhat
    if not supported:
        return

    await run(supported, stop_postgresql)

    if redhat:
        await _run_shell(redhat, PGDATA_CLEANUP_COMMAND)
    if ubuntu:
        await run(ubuntu, remove_postgresql_apt)
        await _run_shell(ubuntu, UBUNTU_PG_SWEEP_COMMAND)
    if redhat:
        await run(redhat, remove_postgresql_dnf)
        await _run_shell(redhat, MODULE_RESET_COMMAND)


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
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning postgresql on: {', '.join(hosts)} ==")
    try:
        await deprovision_postgresql(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== postgresql removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
