# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision logrotate on the demo hosts before the logrotate examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/logrotate/``: the
reemote ``logrotate`` namespace drives the ``logrotate`` command line
(``logrotate -d``, ``logrotate -vf``, ``logrotate.rule``'s validation pass)
but never installs it, so on a host without the binary the operations fail with
``sh: logrotate: not found`` -- the class the issue #112 sweep recorded for
``logrotate_rule.py``. The version and status facts answer cleanly when the
binary is absent, but with nothing installed they merely report emptiness;
installing the package first makes every script in the directory demonstrate
the real thing.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y logrotate     # Ubuntu, from the archive
    sudo dnf -y install logrotate         # RedHat, from the base repository
    doas apk add logrotate                # Alpine (which ships no sudo)

The package carries not only the binary but the main ``/etc/logrotate.conf``
the rotate and validate examples target, and on systemd families the
``logrotate.timer`` unit the service example reconciles. Stock repositories on
all three families ship it, so there is no vendor-repository step.

Each package step is a real, idempotent ``*.packages`` operation on its
family's installed-packages fact, so a host that already carries logrotate
plans no change and sends nothing. ``provision_logrotate`` groups the
inventory by ``family`` and drives only the matching deploy, so no host is
contacted by a package manager it does not have; an entry of an unknown family
is left alone entirely. Stock Alpine ships no ``sudo``, only a passwordless
``doas``, so the Alpine request escalates with ``doas=True`` while the Ubuntu
and RedHat requests use ``sudo=True``.

The module is importable (``from provision_logrotate import provision_logrotate``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/logrotate/provision_logrotate.py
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

# The logrotate package name is identical on all three families; a module-level
# tuple so the request kwargs stay hashable and identical in the prepare and
# apply phases.
LOGROTATE_PACKAGES = ("logrotate",)


def install_logrotate_apt(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``apt.packages`` (Ubuntu).

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes the root-owned dpkg database, so ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        sudo=True,
    )


def install_logrotate_dnf(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``dnf.packages`` (RedHat).

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, so a host that already has the RPM plans no
    change. The transaction writes the root-owned rpm database, hence
    ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        sudo=True,
    )


def install_logrotate_apk(host: Host) -> Generator[OperationRequest]:
    """Install logrotate with ``apk.packages`` (Alpine, which has no ``sudo``).

    The community repository carries the package on the stock image. Idempotent
    on the installed-packages fact; the request is flagged ``doas=True`` and the
    driver runs the passwordless ``doas -n apk add logrotate`` its doas config
    allows.
    """
    yield op(
        apk.packages,
        name="Install logrotate",
        packages=LOGROTATE_PACKAGES,
        doas=True,
    )


# Each inventory family's provisioning deploy -- its package manager and its
# escalator, frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_logrotate_apt,
    "RedHat": install_logrotate_dnf,
    "Alpine": install_logrotate_apk,
}


async def provision_logrotate(inventory: list[dict[str, Any]]) -> None:
    """Install logrotate on every supported host.

    The shared prerequisite the logrotate examples await before their own
    gather or deploy. One ``run`` per family, driven by that family's deploy
    from :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so
    no host is contacted by a package manager it does not have, and a family
    with no host in the inventory is skipped. Returns nothing and prints
    nothing -- it is a pure helper; the caller owns the output. An unreachable
    host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the
    host and the command.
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
        print(f"== Provisioning logrotate on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_logrotate(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== logrotate ready (logrotate rule/validate/rotate/service run) ==")


if __name__ == "__main__":
    asyncio.run(main())
