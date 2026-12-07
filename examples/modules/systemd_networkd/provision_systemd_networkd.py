# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the ``networkctl`` client on the Enterprise Linux demo hosts.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for the ``systemd_networkd`` examples that ask the daemon
which links exist: the reemote module drives the ``networkctl`` client and
deliberately does not install it (the baseline's ``requires_command`` gating is
dropped, so a missing binary surfaces as ``CommandNotFoundError`` rather than a
silently empty table), and not every target host ships it. Every fact read and
every command the examples send would therefore fail before doing anything on
such a host, so this module installs the client first -- on the one family that
lacks it, ``"RedHat"``.

The family split is a packaging detail of systemd, not of reemote:

* On ``"Ubuntu"`` the client sits in the ``systemd`` package every Ubuntu server
  installs, so ``networkctl`` is already on ``PATH`` and there is nothing for
  this helper to do. Ubuntu is therefore absent from :data:`PROVISIONERS`
  entirely -- not skipped, never contacted.
* On Enterprise Linux the client lives in a separate ``systemd-networkd``
  package that neither major's base image ships -- but the two majors reach it
  through different repositories, and on EL9 not through a base one at all.
  Measured against the demo roster: CentOS Stream 9's own repositories --
  ``baseos``/``appstream``/``crb`` plus ``extras-common``, since an EL9 host ships
  no ``extras`` repo id -- carry no ``systemd-networkd`` and nothing in them
  provides ``*/networkctl``, while EPEL 9 ships ``systemd-networkd-253.34-1.el9``
  and owns the client; on AlmaLinux 10 the same package comes from the EPEL the
  host already has configured (``257.9-2.el10_2``). A bare EL9 host therefore has
  to be given the repository before it can be given the package -- which is why
  the deploy below yields two ordered requests rather than one, and why the
  read-only fact and operation scripts failed there with ``Unable to find a match:
  systemd-networkd`` until this helper asked EPEL first.
* The ``"Alpine"`` family runs OpenRC and has no networkd at all, so no example
  runs there and this helper contacts no Alpine host either.

Provisioning is the reemote equivalent of two shell commands::

    sudo dnf -y install epel-release        # RedHat: the repo that carries it
    sudo dnf -y install systemd-networkd    # RedHat

which are real operations: the deploy yields that family's two ``dnf.packages``
requests, driven by ``run`` over the default ``Host.from_inventory`` factory, so
it installs over the real SSH transport and each request is idempotent on the
manager's installed-packages fact -- a converged host plans no change and sends
nothing. ``epel-release`` is idempotent the same way and cheap where the release
package is already in place. On CentOS Stream 9 it needs no repository
enablement at all, because the distribution's own ``extras-common`` carries it:
``dnf repoquery --disablerepo='*' --enablerepo=extras-common epel-release``
answers ``epel-release-9-7.el9.noarch`` on a host with no
``/etc/yum.repos.d/epel.repo``, and the same scoped query finds no
``systemd-networkd`` there -- ``extras-common`` ships the release RPM, not the
EPEL content. On AlmaLinux 10 ``epel-release`` is a virtual provide of the
installed ``epel-release-almalinux-altarch``, so the request is a no-op. Two
ordered requests rather than one because a ``dnf`` transaction
cannot see the repository file a package of that same transaction writes. The
transactions write the root-owned rpm database, hence ``sudo=True``.

**This helper installs the client only; it never enables or starts the daemon.**
The Enterprise Linux images render networking with NetworkManager, and starting
``systemd-networkd.service`` beside it would hand the same interfaces to a second
manager -- with ``.network`` units present, that can re-address the link carrying
the session. With the daemon stopped the client still runs, but it declines to
emit a JSON document: plain ``networkctl list`` prints the kernel's link table
for a human reader, reporting each link as ``unmanaged``, while ``networkctl
list --json=short`` -- the command ``NetworkdLinks`` runs -- writes nothing to
stdout, and the empty read projects to an empty table. So the read-only
examples converge on EL after this step, and the one that prints the table
prints nothing. The examples that *change* links or unit files need a running
daemon and the spare links they name, and skip EL with their own ``when`` guard
instead of asking this helper to bring networkd up.

The module is importable (``from provision_systemd_networkd import
provision_systemd_networkd``) and also runnable on its own, to make ``networkctl``
available without running an example::

    uv run python examples/modules/systemd_networkd/provision_systemd_networkd.py

The basename is deliberately ``provision_systemd_networkd.py`` rather than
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
    dnf,
    op,
    run,
    validate_inventory,
)

# The package owning ``networkctl`` on Enterprise Linux, where systemd's
# networking pieces are split out of the ``systemd`` main package. A module-level
# tuple so the request kwargs stay hashable and identical in the prepare and apply
# phases, and so the teardown helper can name the same set.
NETWORKD_PACKAGES = ("systemd-networkd",)

# The repository that package comes from on EL9, enabled by a leading request in
# the same deploy. Module-level for the same reason; deliberately *not* part of
# :data:`NETWORKD_PACKAGES`, because the teardown removes the client and leaves
# the distribution's repository configuration alone.
EPEL_PACKAGES = ("epel-release",)


def install_networkd_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install the ``networkctl`` client with ``dnf.packages``.

    The RedHat half, in two ordered requests: the ``epel-release`` transaction
    first (EL9's base repositories ship no ``systemd-networkd`` and provide no
    ``networkctl``; EPEL ships both), then the install that reads the now-enabled
    repository. Each is idempotent on the installed-packages fact, so a host that
    already has the RPM plans no change and sends nothing, and on a host whose
    EPEL release package is already installed the leading request is a no-op.
    Installing the package only places the binary and the unit files: the service
    is left exactly as its preset has it, which is what keeps this prerequisite
    safe on a NetworkManager-rendered host (see the module docstring). Both
    transactions write the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install systemd-networkd (the networkctl client)",
        packages=NETWORKD_PACKAGES,
        sudo=True,
    )


# Each inventory family's provisioning deploy. Only the family that lacks the
# client has an entry: Ubuntu ships ``networkctl`` inside ``systemd``, and
# Alpine runs OpenRC, so neither is contacted at all.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": install_networkd_dnf,
}


async def provision_systemd_networkd(inventory: list[dict[str, Any]]) -> None:
    """Put ``networkctl`` on every RedHat host in the inventory.

    The shared prerequisite the read-only networkd example awaits before its own
    logic. One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have, and an entry of any
    other family is left alone entirely. Returns nothing and prints nothing -- it
    is a pure helper; the caller (an example's ``main`` or this module's) owns the
    output. Each ``run`` drives its deploy to completion over the real SSH
    transport and closes the hosts it opened. With no RedHat host in the
    inventory the step is skipped.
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

    hosts = [
        entry["host"] for entry in inventory if entry.get("family") in PROVISIONERS
    ]
    if not hosts:
        print("\n== No 'RedHat' host in the inventory; nothing to provision ==")
        return

    print(f"== Provisioning networkctl on the RedHat hosts: {', '.join(hosts)} ==")
    try:
        await provision_systemd_networkd(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== networkctl ready (``networkctl list`` runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
