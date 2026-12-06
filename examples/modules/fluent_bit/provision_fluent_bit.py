# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the Fluent Bit binary on the demo hosts before the fluent_bit examples run.

This is a *usage* example, not part of the library. It is the shared prerequisite
step for the scripts under ``examples/modules/fluent_bit/`` that drive the
``fluent-bit`` command line: ``fluent_bit.configure`` spools the main
configuration and dry-runs it with ``fluent-bit --dry-run`` before installing, and
``fluent_bit.service`` reconciles a unit the package owns. Neither installs Fluent
Bit itself -- the reemote ``fluent_bit`` namespace drives an executable that has to
be present -- so on a host that ships no ``fluent-bit`` the ``command -v`` probe
falls through to the upstream tarball path ``/opt/fluent-bit/bin/fluent-bit``, which
is not there either, and the validation fails with ``No such file or directory``
(issue #107's ``fluent_bit_configure`` on a bare EL10 where the config example ran
before the package example). This helper installs the package, so ``command -v``
resolves the distribution binary at ``/usr/bin/fluent-bit`` and the dry-run runs
against a real engine.

Provisioning is the reemote equivalent of these shell commands::

    sudo dnf -y install epel-release    # RedHat: the repo that carries fluent-bit
    sudo dnf -y install fluent-bit      # RedHat (via fluent_bit.install)
    sudo apt-get install -y fluent-bit  # Ubuntu (via fluent_bit.install)
    doas apk add fluent-bit             # Alpine (apk has no sudo)

``fluent_bit.install`` selects apt, dnf or apk from the host's Linux family and is
idempotent on that manager's installed-packages fact, so a converged host sends
nothing; it covers all three families (unlike ``caddy.packages``), so no family
needs a bespoke package request. On Enterprise Linux the package lives in EPEL,
not the base repositories, so the RedHat deploy installs ``epel-release`` as a
leading request in the same generator before the Fluent Bit install -- one ``dnf``
transaction cannot see the repository file another transaction of that same run
writes, hence the two ordered requests rather than one. Where an Ubuntu archive
carries no ``fluent-bit``, add the vendor APT repository the same way
``examples/articles/fluent_bit/fluent_bit_bootstrap.py`` wires its dnf one.

The install writes the root-owned package database, so each request carries the
family's escalator (``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, which ships
no ``sudo``). ``provision_fluent_bit`` groups the inventory by ``family`` and runs
one ``run`` per family from :data:`PROVISIONERS`, so no host is contacted by a
package manager it does not have; an entry of an unknown family is left alone.

The module is importable (``from provision_fluent_bit import provision_fluent_bit``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/fluent_bit/provision_fluent_bit.py

The basename is deliberately ``provision_fluent_bit.py`` rather than ``provision.py``:
the server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper. It is
self-contained for the same reason -- it does not import another directory's helper,
since the harness re-imports each example with only its own directory on ``sys.path``.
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
    dnf,
    fluent_bit,
    op,
    run,
    validate_inventory,
)

# The EPEL repository-release package, enabled on Enterprise Linux before Fluent Bit
# so the binary resolves there on a bare EL9/EL10 host. A module-level tuple so the
# request kwargs stay hashable and identical across the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)


def install_fluent_bit_redhat(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install Fluent Bit with ``fluent_bit.install`` (RedHat/dnf).

    Two ordered requests in one branch-free deploy, so the prepare and apply
    sequences match: the ``epel-release`` transaction first, then the Fluent Bit
    install which reads the now-enabled repository. Both write the root-owned rpm
    database, hence ``sudo=True``; each is idempotent on the installed-packages
    fact, so a converged host plans no change.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        sudo=True,
    )


def install_fluent_bit_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Install Fluent Bit with ``fluent_bit.install`` (Ubuntu/apt).

    A single ``apt-get install fluent-bit`` request, idempotent once installed. Where
    the Ubuntu archive does not carry the package, extend this deploy with the
    vendor APT repository (see the module docstring).
    """
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        sudo=True,
    )


def install_fluent_bit_alpine(host: Host) -> Generator[OperationRequest]:
    """Install Fluent Bit with ``fluent_bit.install`` (Alpine, which has no ``sudo``).

    ``fluent_bit.install`` renders ``apk add fluent-bit`` for the Alpine family; the
    request is flagged ``doas=True`` because the demo Alpine host escalates through
    passwordless ``doas`` rather than ``sudo``.
    """
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# escalator. All three go through ``fluent_bit.install`` (which picks apt, dnf or
# apk itself); only RedHat leads with the EPEL enablement the package needs.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_fluent_bit_ubuntu,
    "RedHat": install_fluent_bit_redhat,
    "Alpine": install_fluent_bit_alpine,
}


async def provision_fluent_bit(inventory: list[dict[str, Any]]) -> None:
    """Install the ``fluent-bit`` binary on every host of the three supported families.

    The shared prerequisite the configure/service examples await before their own
    logic. The inventory is grouped by ``family`` and each family runs only its own
    deploy from :data:`PROVISIONERS`, so no host is contacted by a package manager it
    does not have; an entry of an unknown family is skipped entirely. Returns nothing
    and prints nothing -- it is a pure helper; the caller (an example's ``main`` or
    this module's) owns the output.

    An unreachable host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failing package transaction raises ``CommandError`` naming
    the host and the command.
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
        print(
            f"== Provisioning fluent_bit on the {family} hosts: {', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_fluent_bit(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== fluent-bit ready (fluent-bit --version runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
