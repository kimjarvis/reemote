# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Caddy binary on the demo hosts before the caddy examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for the scripts under ``examples/modules/caddy/`` that drive
the ``caddy`` command line directly: ``caddy.config`` stages a Caddyfile and runs
``caddy validate`` against the spooled bytes before installing it, ``caddy.validate``
runs the validator on the live file, and ``caddy.service`` reconciles a unit the
package owns. None of these install Caddy themselves -- the reemote ``caddy``
namespace drives an executable that has to be present -- so on a host that ships
no ``caddy`` the validate step exits 127 and the operation raises
``CommandNotFoundError`` (issue #107's ``caddy: command not found`` on a bare EL10
where the config example ran before the package example). This helper makes the
binary available, so those examples demonstrate the real validate-and-install
flow rather than a missing-tool error.

Provisioning is the reemote equivalent of these shell commands::

    sudo dnf -y install epel-release    # RedHat: the repo that carries caddy
    sudo dnf -y install caddy           # RedHat (via caddy.packages)
    sudo apt-get update && sudo apt-get install -y caddy   # Ubuntu (caddy.packages)
    doas apk add caddy                  # Alpine (apk has no sudo)

``caddy.packages`` selects apt or dnf from the host's Linux family and is
idempotent on that manager's installed-packages fact, so a converged host sends
nothing; it raises ``ValueError`` on any other family, so Alpine is provisioned
with ``apk.packages`` directly rather than through it. On Enterprise Linux the
package lives in EPEL, not the base repositories, so the RedHat deploy installs
``epel-release`` as a leading request in the same generator before the Caddy
install -- one ``dnf`` transaction cannot see the repository file another
transaction of that same run writes, hence the two ordered requests rather than
one.

The install writes the root-owned package database and, on Ubuntu, the APT state,
so every request is flagged for the family's escalator (``sudo`` on Ubuntu and
RedHat, ``doas`` on Alpine, which ships no ``sudo``). ``provision_caddy`` groups
the inventory by ``family`` and runs one ``run`` per family from
:data:`PROVISIONERS`, so no host is contacted by a package manager it does not
have; an entry of an unknown family is left alone entirely.

The module is importable (``from provision_caddy import provision_caddy``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/caddy/provision_caddy.py

The basename is deliberately ``provision_caddy.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's
helper, since the harness re-imports each example with only its own directory on
``sys.path``.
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
    apk,
    caddy,
    dnf,
    op,
    run,
    validate_inventory,
)

# The EPEL repository-release package, enabled on Enterprise Linux before Caddy so
# the binary resolves there on a bare EL9/EL10 host. A module-level tuple so the
# request kwargs stay hashable and identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The Alpine community apk that owns the ``caddy`` executable. ``caddy.packages``
# does not support Alpine, so this is the apk name ``apk.packages`` installs.
CADDY_PACKAGES = ("caddy",)


def install_caddy_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install Caddy with ``caddy.packages`` (RedHat/dnf).

    Two ordered requests in one branch-free deploy, so the prepare and apply
    sequences match: the ``epel-release`` transaction first, then
    ``caddy.packages(update=True)`` which reads the now-enabled repository. Both
    write the root-owned rpm database, hence ``sudo=True``; each is idempotent on
    the installed-packages fact, so a converged host plans no change.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
    )


def install_caddy_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Caddy with ``caddy.packages`` (Ubuntu/apt).

    A single ``apt-get install caddy`` request, refreshing indexes so the archive
    package resolves; idempotent once installed, hence no-op on a converged host.
    """
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
    )


def install_caddy_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Caddy with ``apk.packages`` (Alpine, which has no ``sudo``).

    ``caddy.packages`` raises ``ValueError`` on Alpine, so this branch names the
    apk directly. The request is flagged ``doas=True``; the driver runs the
    passwordless ``doas -n apk add caddy`` its doas config allows.
    """
    yield op(
        apk.packages,
        name="Install Caddy",
        packages=CADDY_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# escalator. Ubuntu and RedHat go through ``caddy.packages`` (which picks apt or
# dnf itself); only Alpine bypasses it for the apk, and RedHat leads with EPEL.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_caddy_ubuntu,
    "RedHat": install_caddy_redhat,
    "Alpine": install_caddy_alpine,
}


async def provision_caddy(inventory: list[dict[str, Any]]) -> None:
    """Install the ``caddy`` binary on every host of the three supported families.

    The shared prerequisite the config/validate/service examples await before
    their own logic. The inventory is grouped by ``family`` and each family runs
    only its own deploy from :data:`PROVISIONERS`, so no host is contacted by a
    package manager it does not have; an entry of an unknown family is skipped
    entirely. Returns nothing and prints nothing -- it is a pure helper; the
    caller (an example's ``main`` or this module's) owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failing package transaction raises ``CommandError``
    naming the host and the command.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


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

    provisioned = False
    for family in PROVISIONERS:
        hosts = [
            entry["host"] for entry in inventory if entry.get("family") == family
        ]
        if not hosts:
            continue
        provisioned = True
        print(f"== Provisioning caddy on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_caddy(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== caddy ready (sudo caddy version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
