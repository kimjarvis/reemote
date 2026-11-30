# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the example pip virtualenv on the demo hosts before the pip examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``pip_packages.py`` (and, for its first half only,
``pip_venv.py``): reemote's ``pip`` module deliberately dropped the baseline's
``virtualenv`` option (venv creation belongs to the sibling
``pip.virtualenv``/``pip.venv`` operations, which a deploy expresses as its own
request), so a virtualenv is targeted by passing its interpreter as
``pip=<venv>/bin/pip`` instead -- and this module creates that virtualenv up
front. It is also the documented way to install on modern Ubuntu at all: the
system interpreter is *externally managed* (PEP 668), so a bare ``pip install``
there is refused, while a venv is always installable.

Provisioning is the reemote equivalent of one package command per family, plus
the same venv creation on every host::

    sudo apt-get install -y python3-venv     # Ubuntu
    sudo dnf -y install python3-pip-wheel    # RedHat
    doas apk add python3                     # Alpine
    python3 -m venv --clear /tmp/reemote-pip-example-venv

The first three are real operations -- ``install_python3_venv_apt``,
``install_python3_venv_dnf`` and ``install_python3_venv_apk`` each yield one
elevated ``*.packages`` request, driven by ``run`` over the default
``Host.from_inventory`` factory, so they install over the real SSH transport and
are idempotent on that manager's installed-packages fact -- a host that already
has the package plans no change and sends nothing. What each family needs is the
stock ``ensurepip`` wheel that ``python3 -m venv`` bootstraps into the new
environment, and where that wheel lives differs: Ubuntu splits it out of the
interpreter into the ``python3-venv`` deb (which pulls the ``python3-pip-whl``
package owning ``/usr/share/python-wheels``), Enterprise Linux patches
``ensurepip`` to read ``/usr/share/python3-wheels`` from the ``python3-pip-wheel``
RPM, and Alpine folds the wheel into the ``python3`` apk itself
(``ensurepip/_bundled``) -- so on Alpine the request simply names the interpreter
and converges as a no-op on a host that has it. Without the wheel,
``python3 -m venv`` produces a pip-less venv (or fails outright).

The fourth step deliberately stays a ``Shell`` *action* instead of a sibling
``pip.venv`` request -- the operation creates only when the path is absent,
while this helper needs ``--clear``'s always-fresh recreation -- and it rides
through ``gather_action``. Actions act immediately and cannot run inside a deploy
(prepare must never send, and the generator is re-invoked per phase), so
``provision_pip_venv`` awaits the package deploys to completion first and only
then fans the ``venv`` command out. ``--clear`` makes the creation idempotent
too: the path is replaced with a fresh environment on every run, which also
resets any package state a previous example left behind. The command runs
*unprivileged* on every family (a /tmp venv belongs to the SSH user, and the
``pip`` commands the examples later send must run as that same user), and its
exit status is data, so a non-zero result is raised as a ``CommandError`` naming
the host, while an unreachable host or a rejected sudo/doas credential still
raises ``HostConnectionError`` / ``PrivilegeError``.

No request anywhere here carries a ``when`` guard. The family is selected
*before* each deploy runs, because each half needs its own package manager and
its own escalator: ``install_venv_packages`` groups the inventory by ``family``
and drives only the matching deploy, so a host is contacted exactly once and by
the manager that exists on it, and an entry of an unknown family is left alone
entirely. Elevation differs the same way -- ``apt``/``dnf`` write a root-owned
package database that ``sudo`` reaches, while the Alpine host has no ``sudo``
installed at all (``sudo apk add`` would die with ``sh: sudo: not found`` before
reaching ``apk``), so its request is flagged ``doas=True`` and the driver runs
the passwordless ``doas -n`` its ``/etc/doas.conf`` allows.

The module is importable (``from provision_pip import provision_pip_venv``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/pip/provision_pip.py

The basename is deliberately not ``install.py`` or ``provision.py``: the
flatpak and server example directories already own those module names, and
the offline example harness imports every example in one process, where a
reused basename would resolve ``from ... import`` against the wrong
directory's cached helper.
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
    apk,
    apt,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

# The Ubuntu deb that supplies the stock ``ensurepip`` wheel (through the
# ``python3-pip-whl`` package it pulls). A module-level tuple, so the request
# kwargs stay hashable and identical in the prepare and apply phases.
UBUNTU_VENV_PACKAGES = ("python3-venv",)

# The Enterprise Linux RPM behind EL's patched ``ensurepip``, which reads its
# wheel out of ``/usr/share/python3-wheels`` rather than a bundled directory.
REDHAT_VENV_PACKAGES = ("python3-pip-wheel",)

# Alpine asks for nothing extra: the ``python3`` apk itself owns
# ``ensurepip/_bundled/pip-*.whl``. Naming the interpreter keeps the deploy
# uniform and is a no-op on a host that already has it.
ALPINE_VENV_PACKAGES = ("python3",)

# The example virtualenv: a fixed /tmp path, so every SSH user can create it
# without root and the examples can agree on the interpreter location without
# reading any host fact. ``--clear`` recreates it from scratch on every run.
VENV_PATH = "/tmp/reemote-pip-example-venv"
VENV_CREATE_COMMAND = f"python3 -m venv --clear {VENV_PATH}"


def install_python3_venv_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu wheel package with ``apt.packages`` -- the first prerequisite.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has ``python3-venv`` plans no
    change. Installing writes system state, so the request is flagged
    ``sudo=True`` and the driver elevates the rendered
    ``apt-get -y ... install python3-venv``.
    """
    yield op(
        apt.packages,
        name="Install python3-venv",
        packages=UBUNTU_VENV_PACKAGES,
        sudo=True,
    )


def install_python3_venv_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Enterprise Linux wheel package with ``dnf.packages``.

    The RedHat half of the same step. EL splits the wheel ``ensurepip`` installs
    into the ``python3-pip-wheel`` RPM (from BaseOS), so naming it is what makes
    ``python3 -m venv`` produce a pip-bearing environment here; the request is
    idempotent on dnf's installed-packages fact. The transaction writes the
    root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install python3-pip-wheel",
        packages=REDHAT_VENV_PACKAGES,
        sudo=True,
    )


def install_python3_venv_apk(host: Host) -> Generator[OperationRequest]:
    """Ask for the interpreter that owns the Alpine wheel with ``apk.packages``.

    Alpine's half of the step needs no separate wheel package: ``python3``
    itself ships ``ensurepip/_bundled/pip-*.whl``, so this request only pins the
    prerequisite in code and converges as a no-op on a host that has the
    interpreter. ``apk.packages`` is idempotent on ``ApkInstalledPackages``. The
    request is flagged ``doas=True`` rather than ``sudo=True``: the Alpine host
    has no ``sudo``, and the driver runs the passwordless ``doas -n apk add
    python3`` that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install python3",
        packages=ALPINE_VENV_PACKAGES,
        doas=True,
    )


# Each inventory family's prerequisite deploy -- its package manager, the package
# that puts its ``ensurepip`` wheel where ``venv`` looks, and its escalator,
# frozen into one request each.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_python3_venv_apt,
    "RedHat": install_python3_venv_dnf,
    "Alpine": install_python3_venv_apk,
}


def supported_entries(inventory: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every inventory entry whose family this helper knows how to provision.

    Reads only the static ``family`` key of each entry, so an inventory holding
    a fourth family is left untouched rather than contacted by a package manager
    it does not have.
    """
    return [entry for entry in inventory if entry.get("family") in PROVISIONERS]


async def install_venv_packages(inventory: list[dict[str, Any]]) -> None:
    """Install the family's ``ensurepip`` wheel package on every supported host.

    One ``run`` per family, driven by that family's deploy from
    :data:`PROVISIONERS`: the inventory is grouped by ``family`` first, so no
    host is contacted by a package manager it does not have and no request needs
    a ``when`` guard. Each ``run`` closes the hosts it opened. An unreachable
    host or a rejected escalation raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install raises ``CommandError`` naming the host
    and the package command. With no host of a family in the inventory that
    family's step is skipped. Prints nothing -- it is a pure helper; the caller
    owns the output.
    """
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_pip_venv(inventory: list[dict[str, Any]]) -> None:
    """Provision the example virtualenv on every supported host, in order.

    The shared prerequisite ``pip_packages.py`` awaits before its own logic, and
    the shape ``pip_venv.py`` reduces to its first step. Scoped to the three
    families in :data:`PROVISIONERS`: the inventory is filtered first, so no
    other demo host is materialized or contacted. Returns nothing and prints
    nothing -- it is a pure helper; the caller (an example's ``main`` or this
    module's) owns the output.

    Two barriers, in order:

    1. :func:`install_venv_packages` drives each family's ``*.packages`` deploy
       to completion over the real SSH transport, closing its own hosts.
    2. ``gather_action`` fans the unprivileged ``Shell`` venv creation out
       across freshly built hosts and closes them when it finishes. It runs
       only after the deploy barrier, because an action cannot run inside a
       deploy.

    A non-zero venv-creation exit is raised as a ``CommandError`` naming the
    host (the action's exit status is otherwise data); an unreachable host or
    a rejected sudo/doas credential raises ``HostConnectionError`` /
    ``PrivilegeError`` from either step. With no supported family in the
    inventory this is a no-op.
    """
    entries = supported_entries(inventory)
    if not entries:
        return

    # 1. Install the wheel package. ``run`` owns and closes the hosts it
    #    materializes.
    await install_venv_packages(entries)

    # 2. Create the venv. ``gather_action`` re-connects (the deploy closed its
    #    hosts) and closes them again when it finishes, so build fresh ones.
    #    Unprivileged on every family: the venv belongs to the SSH user, whose
    #    own ``pip`` commands the examples later send must run as the same user.
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=VENV_CREATE_COMMAND)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                VENV_CREATE_COMMAND,
                result["exit_status"],
                result["stderr"],
            )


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
        hosts = [entry["host"] for entry in inventory if entry.get("family") == family]
        if not hosts:
            continue
        provisioned = True
        print(
            f"== Provisioning the pip example venv on the {family} hosts: "
            f"{', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_pip_venv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== venv ready at {VENV_PATH} ==")


if __name__ == "__main__":
    asyncio.run(main())
