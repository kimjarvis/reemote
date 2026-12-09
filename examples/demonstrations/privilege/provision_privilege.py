# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Put an escalation tool on every family the privilege demos elevate with.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``privilege_sudo_pw.py`` and ``privilege_doas.py``, and it
exists because those two scripts now run on the whole demo fleet rather than on
the RedHat hosts alone. The fleet is seven hosts across three families, and no
two of them ship the same escalation tooling: Enterprise Linux and Ubuntu carry
``sudo`` as part of the base image, while a stock Alpine image ships no ``sudo``
binary at all and only a passwordless ``doas``. Ubuntu ships no ``doas`` either.
Running the demos unguarded against that fleet would therefore die with ``sh:
sudo: not found`` on the Alpine hosts and ``sh: doas: not found`` on the Ubuntu
ones. This module installs the missing binary -- and only that, because every
image in the fleet has already granted the login user passwordless sudo -- so
each demo can elevate with its own vehicle everywhere that vehicle exists.

Only two of the three escalation vehicles can be demonstrated on every host, and
this helper is where that boundary is drawn from. ``su`` needs a *target
account's* password, and no account on the fleet -- not ``root``, not the login
users themselves -- has the demo credential as its password, so
``privilege_su.py`` stays on the RedHat hosts, where the two operations it composes
have already converged and nothing has to be elevated. ``sudo`` needs a binary, and
one is in all three families' own repositories: ``sudo`` in Ubuntu's main, EL's
baseos and Alpine's community. ``doas`` needs a binary too, and that is the one
thing provisioning cannot fix -- no Enterprise Linux repository carries doas at
all, not the EL 10 base repositories, not AppStream or CRB, and not EPEL, so
``privilege_doas.py`` guards on the two families that do have it rather than
building the tool from source, which no example may do.

Whether a grant file is needed on top of the package is a per-tool question, and
the answer came from the hosts rather than from the manuals. ``sudo`` needs none
anywhere: cloud-init writes a ``/etc/sudoers.d/90-cloud-init-users`` on all three
families -- on Alpine too, where the image ships the rule but not the binary that
would read it -- and its single line hands the login user
``ALL=(ALL) NOPASSWD:ALL``. With only that image file in ``/etc/sudoers.d``,
``sudo -n true`` still succeeds as ``alpine`` after ``sudo -k`` clears the
timestamp, which is why the Alpine step below is a package transaction and nothing
else: an extra passwordless rule is host state that no example should create just
to have something to clean up. The ``sudo_password`` ``privilege_sudo_pw.py``
attaches therefore stays inert next to the grant, and that is the point of the
demo rather than a flaw in it: sudo runs its askpass helper only when it actually
needs a credential.

``doas`` is the one tool whose package is not enough. Ubuntu's ``doas`` deb pulls
in ``opendoas``, which installs ``/usr/bin/doas`` and a PAM profile but ships no
``/etc/doas.conf`` at all, so without a second request ``doas -n`` would be denied
on a freshly provisioned host: reemote's doas support is passwordless (``doas -n``
-- the tool has no askpass mechanism and an asyncssh channel offers no TTY), so
the single line is ``permit nopass <login user>``. Alpine needs neither step: its
image already ships ``/etc/doas.conf`` with a rule that covers the wheel member
the demo logs in as.

The Ubuntu grant rides the *same* deploy as its package transaction, in the order
the dependency needs: the operation's facts are read before any of its commands
run, but the commands of the two requests execute in sequence within the apply
phase, and ``files.install`` mkdirs the parent directory of its destination as
part of the elevated install. Every request is fact-gated, so a host that already
has the tool and the rule plans no change and sends nothing: the demo fleet re-runs
this on every visit and pays only for the Alpine sudo and Ubuntu doas installs the
first time.

The module is importable (``from provision_privilege import provision_sudo,
provision_doas``) and also runnable on its own, which provisions both tools
without running an example::

    uv run python examples/demonstrations/privilege/provision_privilege.py

Its teardown twin is ``deprovision_privilege.py``, which the sweep runs when it
leaves the directory. The basename is deliberately ``provision_privilege.py``
rather than ``provision.py``: the example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against
another directory's cached helper.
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
    files,
    op,
    run,
    validate_inventory,
)

# The package manager per OS family, selected from the host's static ``family``:
# a host is never addressed by a manager it does not have. Both demos manage one
# package through it, so it lives with the tables rather than in either script.
PACKAGE_MODULES = {
    "Ubuntu": apt.packages,
    "RedHat": dnf.packages,
    "Alpine": apk.packages,
}

# The demos' vehicle: one package that exists in all three families' own
# repositories, owns a root-owned configuration file, and starts no service --
# so neither run can bind port 80 or leave a daemon behind. Installing ``nano``
# and removing the ``/etc/nanorc`` it owns gives every demo one elevated package
# transaction and one elevated file removal, the two command shapes the
# escalation flags actually have to be visible in.
NANO_PACKAGES = ("nano",)
NANORC = "/etc/nanorc"

# What this helper installs. Both names are spelled identically in every family
# that carries them: ``sudo`` everywhere, ``doas`` on the two families whose
# repositories have it.
SUDO_PACKAGES = ("sudo",)
DOAS_PACKAGES = ("doas",)

# The one grant file this helper writes, and the mode its tool insists on: doas
# refuses a group- or world-writable configuration. sudo needs no file at all --
# every image already dropped its own rule in ``/etc/sudoers.d``.
DOAS_CONF = "/etc/doas.conf"


def login_user(host: Host) -> str:
    """The host's inventory login name -- the account the grant is written for.

    Read from static inventory data (``connection.username``), never from the
    host, so the two deploy phases build the same grant text.
    """
    return host.connection.get("username") or host.connection.get("user") or host.name


def doas_rule(host: Host) -> str:
    """The doas grant: passwordless, because reemote's doas is ``doas -n``."""
    return f"permit nopass {login_user(host)}\n"


def ensure_sudo_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``sudo`` with apt. Nothing else is needed: the rule is already there.

    Ubuntu's cloud image ships the binary and cloud-init has written the login
    user's ``NOPASSWD`` rule, so the package request is the whole step and plans no
    change on a host that has always had it.
    """
    yield op(
        apt.packages,
        name="Install sudo",
        packages=SUDO_PACKAGES,
        sudo=True,
    )


def ensure_sudo_dnf(host: Host) -> Generator[OperationRequest]:
    """Install ``sudo`` with dnf -- a no-op on Enterprise Linux.

    EL ships the tool and its cloud-init grant in the base image, so this request
    exists to make the family table complete: the request is built, its fact is
    read, and a converged host sends nothing.
    """
    yield op(
        dnf.packages,
        name="Install sudo",
        packages=SUDO_PACKAGES,
        sudo=True,
    )


def ensure_sudo_apk(host: Host) -> Generator[OperationRequest]:
    """Install ``sudo`` with apk, the one family where the binary is missing.

    The only provisioning step that has to be flagged ``doas`` rather than
    ``sudo``: the host has no sudo to elevate with, so the transaction runs over
    the tool the image does ship. Nothing follows it. The sudo apk's own
    ``/etc/sudoers`` includes ``/etc/sudoers.d``, and cloud-init has already put
    the login user's ``NOPASSWD`` rule in that directory, so the package is the
    whole step.
    """
    yield op(
        apk.packages,
        name="Install sudo",
        packages=SUDO_PACKAGES,
        doas=True,
    )


def ensure_doas_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``doas`` with apt and create the grant file it has no default for.

    The ``doas`` deb is a thin front end that pulls in ``opendoas``, the binary and
    its PAM profile; no ``/etc/doas.conf`` comes with either, so without the second
    request ``doas -n`` would be denied on a freshly provisioned host.
    """
    yield op(
        apt.packages,
        name="Install doas",
        packages=DOAS_PACKAGES,
        sudo=True,
    )
    yield op(
        files.install,
        name="Grant passwordless doas",
        content=doas_rule(host),
        dest=DOAS_CONF,
        mode="0644",
        sudo=True,
    )


# The families each demo's tool can be brought to, and how. Alpine appears only
# under sudo -- it already has a working doas -- and RedHat only under sudo too:
# no EL repository carries doas, so there is nothing to install there and
# privilege_doas.py skips the family outright.
SUDO_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": ensure_sudo_apt,
    "RedHat": ensure_sudo_dnf,
    "Alpine": ensure_sudo_apk,
}

DOAS_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": ensure_doas_apt,
}


async def _provision(
    inventory: list[dict[str, Any]],
    provisioners: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Run one install deploy per family the table covers, grouping first.

    The inventory is split by ``family`` before anything is contacted, so a family
    with no entry here is never materialized, never connected and never sent a
    package command. Each group's deploy runs to completion on its own ``run``,
    which is what keeps a host of one family from sharing a wave with another.
    """
    for family, deploy in provisioners.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_sudo(inventory: list[dict[str, Any]]) -> None:
    """Make ``sudo=True`` work on every family in the inventory.

    The shared prerequisite of ``privilege_sudo_pw.py``. All three families are
    covered; a family absent from the inventory is simply not contacted. Prints
    nothing -- the caller owns the output. An unreachable host raises
    ``HostConnectionError``, a rejected elevation ``PrivilegeError``, and a failed
    transaction or install ``CommandError`` naming the host.
    """
    await _provision(inventory, SUDO_PROVISIONERS)


async def provision_doas(inventory: list[dict[str, Any]]) -> None:
    """Make ``doas=True`` work on the two families whose repositories carry it.

    The shared prerequisite of ``privilege_doas.py``: installs doas and writes its
    grant file on Ubuntu, and does nothing at all on the other two -- Alpine needs
    no step and Enterprise Linux has no package to install. Same error contract as
    :func:`provision_sudo`.
    """
    await _provision(inventory, DOAS_PROVISIONERS)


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

    for label, table in (("sudo", SUDO_PROVISIONERS), ("doas", DOAS_PROVISIONERS)):
        hosts = [entry["host"] for entry in inventory if entry.get("family") in table]
        if hosts:
            print(f"== Provisioning {label} on: {', '.join(hosts)} ==")
        else:
            print(f"== No host provisioning can give {label} to; nothing to do ==")

    try:
        await provision_sudo(inventory)
        await provision_doas(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        f"== tools ready (sudo everywhere, doas on Alpine and Ubuntu; "
        f"{DOAS_CONF} where it was needed) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
