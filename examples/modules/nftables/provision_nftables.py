# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision nftables (the ``nft`` binary) on the Ubuntu and RedHat demo hosts.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/nftables/``: the
reemote ``nftables`` module drives the ``nft`` client and deliberately does not
install it (the baseline's ``requires_command`` gating is dropped, so a missing
binary surfaces as ``CommandNotFoundError`` rather than a silently empty fact),
and an example must never assume the host was handed over with the tool
present. Both demo families' baselines do ship ``nftables`` today, which makes
every request below a fact-gated no-op on a converged host -- but a bare host
would otherwise die on ``nft: not found`` before the first fact read.

Provisioning is the reemote equivalent of one shell command per family::

    sudo apt-get install -y nftables    # Ubuntu
    sudo dnf -y install nftables        # RedHat

The package owning the ``nft`` binary is named ``nftables`` on both families;
only the package manager differs. Each deploy yields its family's
``*.packages`` request, elevated with the family's own escalator from
:func:`nftables_example_common.privilege_kwargs` (``sudo`` on both supported
families, stock Alpine having no ``sudo`` binary at all), driven by ``run`` over
the inventory entries so it installs over the real SSH transport. The request is
idempotent on that manager's installed-packages fact, and the package names ride
a module-level tuple so the request kwargs stay hashable and identical in the
two deploy phases.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`, and
every example guards with ``is_nftables_host`` instead. The reason is the
kernel, not the package: the Alpine demo host runs the ``virt`` kernel, which
ships no ``nf_tables`` module, so ``nft`` cannot open its Netlink socket even as
root and no ``apk`` install can make a request in this namespace converge (see
:data:`nftables_example_common.NFTABLES_FAMILIES`). An entry of that family is
therefore contacted zero times by this helper; an Alpine host booted on a
kernel that does carry ``nf_tables`` needs only a third table row.

The module is importable (``from provision_nftables import provision_nftables``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/nftables/provision_nftables.py

The basename is deliberately ``provision_nftables.py`` rather than
``install.py`` or ``provision.py``: other example directories already own those
module names, and the offline example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against the
wrong directory's cached helper.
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
    apt,
    dnf,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from nftables_example_common import privilege_kwargs

# The package owning the ``nft`` binary the whole namespace drives. A
# module-level tuple so the request kwargs stay hashable and identical in the
# two deploy phases; both demo families' baselines ship it, so the install is a
# fact-gated no-op on a converged host.
NFTABLES_PACKAGES = ("nftables",)


def install_nftables_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``nftables`` (the ``nft`` binary) with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        **privilege_kwargs(host.family),
    )


def install_nftables_dnf(host: Host) -> Generator[OperationRequest]:
    """Install ``nftables`` (the ``nft`` binary) with ``dnf.packages``."""
    yield op(
        dnf.packages,
        name="Install nftables",
        packages=NFTABLES_PACKAGES,
        **privilege_kwargs(host.family),
    )


# Each supported inventory family's provisioning step, so an example never
# assumes the host was handed with ``nft`` already installed.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_nftables_apt,
    "RedHat": install_nftables_dnf,
}


async def provision_nftables(inventory: list[dict[str, Any]]) -> None:
    """Install ``nft`` on every host of a family this module knows.

    The shared prerequisite every nftables example awaits before its own gather
    or deploy. One ``run`` per family group, selected from static ``family``
    data, so no host is contacted by a package manager it does not have.
    Families outside ``NFTABLES_FAMILIES`` have no provisioner and are left
    alone. Returns nothing and prints nothing -- it is a pure helper; the caller
    (an example's ``main`` or this module's) owns the output. An unreachable
    host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the host
    and the command.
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
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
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
        print(f"== Provisioning nftables on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_nftables(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== nftables ready (sudo nft list tables responds on those hosts) ==")


if __name__ == "__main__":
    asyncio.run(main())
