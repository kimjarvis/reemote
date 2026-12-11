# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Put an escalation tool on every family the privilege demos elevate with.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``privilege_su.py``, ``privilege_sudo_pw.py`` and
``privilege_doas.py``, and it exists because those three scripts now run on the
whole demo fleet rather than on the RedHat hosts alone. The fleet is seven hosts across three families, and no
two of them ship the same escalation tooling: Enterprise Linux and Ubuntu carry
``sudo`` as part of the base image, while a stock Alpine image ships no ``sudo``
binary at all and only a passwordless ``doas``. Ubuntu ships no ``doas`` either.
Running the demos unguarded against that fleet would therefore die with ``sh:
sudo: not found`` on the Alpine hosts and ``sh: doas: not found`` on the Ubuntu
ones. This module installs the missing binary -- and only that, because every
image in the fleet has already granted the login user passwordless sudo -- so
each demo can elevate with its own vehicle everywhere that vehicle exists.

All three escalation vehicles can be demonstrated on every host, and this
helper is where the third one becomes possible. ``su`` needs a *target
account's* password, and no account on the fleet -- not ``root``, whose own
password is locked on the Enterprise Linux images, not the login users
themselves -- has one to give, so :func:`provision_su` provisions a real
unprivileged account (``reemote_su_demo``, with its own home) on every family
and sets its password from the operator's ``REEMOTE_SU_PASSWORD`` -- an
operator secret read from the environment in the ``TAILSCALE_AUTH_KEY``
tradition, never a committed value. ``privilege_su.py`` then points its
``su_user`` at that account and demonstrates ``su=True`` with operations the
account can genuinely perform. ``sudo`` needs a binary, and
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
provision_doas, provision_su``) and also runnable on its own, which provisions
the tools and the su demonstration account without running an example::

    uv run python examples/demonstrations/privilege/provision_privilege.py

Its teardown twin is ``deprovision_privilege.py``, which the sweep runs when it
leaves the directory. The basename is deliberately ``provision_privilege.py``
rather than ``provision.py``: the example harness imports every example in one
process, where a reused basename would resolve ``from ... import`` against
another directory's cached helper.
"""

import asyncio
import json
import os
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
    files,
    gather_action,
    op,
    run,
    server,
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

# The account ``privilege_su.py`` elevates to. ``su`` authenticates the target
# account's own password, and no account on the fleet has one, so this helper
# creates a real unprivileged login account with its own home and gives it the
# operator's ``REEMOTE_SU_PASSWORD`` as its password -- an operator secret read
# from the environment in the ``TAILSCALE_AUTH_KEY`` tradition, never a
# committed value.
SU_DEMO_USER = "reemote_su_demo"
SU_DEMO_HOME = f"/home/{SU_DEMO_USER}"
SU_PASSWORD_ENV = "REEMOTE_SU_PASSWORD"

# The welcome file the provisioner seeds in the demo account's home: the file
# ``privilege_su.py`` removes *as the account*, so the ``su=`` path has an
# operation that account can genuinely perform beside creating its own marker.
SU_SEEDED_FILE = f"{SU_DEMO_HOME}/welcome"
SU_SEEDED_CONTENT = "Welcome to the reemote su demonstration account.\n"

# Where the account's plaintext password is staged on the host, and the one
# elevated command that consumes and removes it. The plaintext never renders
# in a log: it travels as ``files.install`` content (logged as
# ``scp <files install>``), and the consuming command names only the spool
# path -- ``chpasswd`` does the hashing, with the host's own default
# algorithm, which is why ``server.user``'s encrypted-hash ``password=`` is
# not the vehicle here.
SU_CREDENTIAL_SPOOL = "/tmp/reemote-su-credential"
_chpasswd_inner = (
    f"chpasswd < {shlex.quote(SU_CREDENTIAL_SPOOL)} "
    f"&& rm -f {shlex.quote(SU_CREDENTIAL_SPOOL)}"
)
CHPASSWD_COMMAND = f"sh -c {shlex.quote(_chpasswd_inner)}"


def login_user(host: Host) -> str:
    """The host's inventory login name -- the account the grant is written for.

    Read from static inventory data (``connection.username``), never from the
    host, so the two deploy phases build the same grant text.
    """
    return host.connection.get("username") or host.connection.get("user") or host.name


def doas_rule(host: Host) -> str:
    """The doas grant: passwordless, because reemote's doas is ``doas -n``."""
    return f"permit nopass {login_user(host)}\n"


def su_credential() -> str:
    """The demo account's password, from the operator's environment.

    ``REEMOTE_SU_PASSWORD`` is an operator secret kept out of the repository,
    exactly like the tailscale auth key: the demo fails up front naming the
    variable rather than carrying a committed credential. The value is plain
    text -- ``chpasswd``'s only input form -- and reaches the host as
    ``files.install`` content, never in a command string.
    """
    credential = os.environ.get(SU_PASSWORD_ENV)
    if not credential:
        raise SystemExit(f"{SU_PASSWORD_ENV} must be set")
    return credential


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


def ensure_su_sudo(host: Host) -> Generator[OperationRequest]:
    """Provision the su demo account and seed its welcome file, over ``sudo``.

    The account is one ``server.user`` request (home and all) and the seed one
    ``files.install``, on the two families whose images ship sudo passwordless.
    The password is NOT set here: ``server.user``'s ``password=`` wants an
    *encrypted* hash and the operator supplies plain text, so the account is
    created locked and :func:`provision_su` fills the password in with the
    host's own ``chpasswd`` once every request has applied.
    """
    yield op(
        server.user,
        name="Create the su demonstration account",
        user=SU_DEMO_USER,
        home=SU_DEMO_HOME,
        create_home=True,
        sudo=True,
    )
    yield op(
        files.install,
        name="Seed the account's welcome file",
        content=SU_SEEDED_CONTENT,
        dest=SU_SEEDED_FILE,
        mode="0644",
        sudo=True,
    )


def ensure_su_doas(host: Host) -> Generator[OperationRequest]:
    """The Alpine twin of :func:`ensure_su_sudo`, over the image's own ``doas``.

    Stock Alpine ships no sudo binary -- and at ``privilege_su.py``'s position
    in the sweep none has been installed yet -- so the account work elevates
    over the ``doas`` the image carries with its ``permit nopass`` rule.
    """
    yield op(
        server.user,
        name="Create the su demonstration account",
        user=SU_DEMO_USER,
        home=SU_DEMO_HOME,
        create_home=True,
        doas=True,
    )
    yield op(
        files.install,
        name="Seed the account's welcome file",
        content=SU_SEEDED_CONTENT,
        dest=SU_SEEDED_FILE,
        mode="0644",
        doas=True,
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

# The su demonstration's account is one request shape on every family -- the
# only difference is the escalator each family can raise -- so the table maps
# both sudo families to one provisioner and Alpine to its doas twin.
SU_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": ensure_su_sudo,
    "RedHat": ensure_su_sudo,
    "Alpine": ensure_su_doas,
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


async def _set_credential(
    entries: list[dict[str, Any]], escalator: dict[str, bool]
) -> None:
    """Set the demo account's password on exactly these entries, or raise.

    ``chpasswd`` reads ``user:password`` from the spool the deploy staged and
    hashes it with the host's own default algorithm; the same elevated
    ``sh -c`` removes the spool again, so one round trip leaves no plaintext
    behind and no plaintext ever appears in a command string or a log. Nothing
    is sent when the list is empty. A non-zero exit is a real failure and is
    raised as ``CommandError`` naming the host.
    """
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=CHPASSWD_COMMAND, **escalator)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, CHPASSWD_COMMAND, result["exit_status"], result["stderr"]
            )


async def provision_su(inventory: list[dict[str, Any]], credential: str) -> None:
    """Give ``privilege_su.py`` a target account it can authenticate as.

    Provisions the ``reemote_su_demo`` account and its seeded welcome file on
    every family in the inventory, then sets the account's password from
    *credential* -- the operator's ``REEMOTE_SU_PASSWORD``, handed in by the
    caller so this helper never reaches for the environment itself. The
    password is staged as ``files.install`` content (rendered in every log as
    ``scp <files install>``) and consumed by the host's own ``chpasswd``; the
    plaintext appears in no command string. Same error contract as
    :func:`provision_sudo`.
    """
    await _provision(inventory, SU_PROVISIONERS)

    def spool(host: Host) -> Generator[OperationRequest]:
        # One unprivileged request: the /tmp spool is login-user-owned, and
        # the elevated chpasswd in ``_set_credential`` removes it again.
        yield op(
            files.install,
            name="Spool the account's password",
            content=f"{SU_DEMO_USER}:{credential}\n",
            dest=SU_CREDENTIAL_SPOOL,
            mode="0600",
        )

    await run(inventory, spool)
    await _set_credential(
        [entry for entry in inventory if entry.get("family") in ("Ubuntu", "RedHat")],
        {"sudo": True},
    )
    await _set_credential(
        [entry for entry in inventory if entry.get("family") == "Alpine"],
        {"doas": True},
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

    # The su account's password is an operator secret; fail naming the
    # variable before anything is contacted, the tailscale-key pattern.
    credential = su_credential()

    for label, table in (
        ("sudo", SUDO_PROVISIONERS),
        ("doas", DOAS_PROVISIONERS),
        ("su", SU_PROVISIONERS),
    ):
        hosts = [entry["host"] for entry in inventory if entry.get("family") in table]
        if hosts:
            print(f"== Provisioning {label} on: {', '.join(hosts)} ==")
        else:
            print(f"== No host provisioning can give {label} to; nothing to do ==")

    try:
        await provision_sudo(inventory)
        await provision_doas(inventory)
        await provision_su(inventory, credential)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        f"== tools ready (sudo everywhere, doas on Alpine and Ubuntu; "
        f"{DOAS_CONF} where it was needed) and {SU_DEMO_USER} provisioned =="
    )


if __name__ == "__main__":
    asyncio.run(main())
