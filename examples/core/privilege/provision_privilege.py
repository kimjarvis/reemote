# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the privilege demos' supporting software.

This is a *usage* example, not part of the library. It is the standalone
prerequisite step for ``privilege_su.py``, ``privilege_sudo_pw.py``,
``privilege_doas.py`` and ``privilege_combined.py``, and it exists because
those scripts run on the whole demo fleet rather than on the RedHat hosts
alone. The fleet is seven hosts across three families, and no two of them ship
the same escalation tooling: Enterprise Linux and Ubuntu carry ``sudo`` as part
of the base image, while a stock Alpine image ships no ``sudo`` binary at all
and only a passwordless ``doas``. Ubuntu ships no ``doas`` either. Running the
demos unguarded against that fleet would therefore die with ``sh: sudo: not
found`` on the Alpine hosts and ``sh: doas: not found`` on the Ubuntu ones.
This module installs the missing binary -- and restores the stock root sudoers
grant on Alpine, where cloud-init's replacement of sudo's ``/etc/sudoers``
dropped it -- so each demo can elevate with its own vehicle everywhere that
vehicle exists.

The other example scripts in this directory assume the supporting software is
already present on their hosts and do not call this script to install it; they
only import utility functions and constants such as :func:`inventory_parser`
and :data:`PACKAGE_MODULES` from here. Run this script separately to provision
the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
supporting software; ``--present False`` (``-p False``, also accepted as
``-p=False``) uninstalls it and returns the hosts to their previous state.
This script is responsible only for installing and uninstalling that software,
not for undoing every change made by the example scripts: the demos' artifacts
-- the ``nano`` package where the image does not ship it, the shared
``/etc/reemote-privilege-demo`` marker the sudo and doas demos create, and the
markers the su and combined demos write into the demo account's home -- are
example residue, and each example creates and removes them again inside its own
run, repeating the removals in its own ``finally`` cleanup.

All four escalation vehicles can be demonstrated on every host, and this
helper is where the third one becomes possible. ``su`` needs a *target
account's* password, and no account on the fleet -- not ``root``, whose own
password is locked on the Enterprise Linux images, not the login users
themselves -- has one to give, so :func:`provision_su` provisions a real
unprivileged account (``reemote_su_demo``, with its own home) on every family
and sets its password from the operator's ``REEMOTE_SU_PASSWORD`` -- an
operator secret read from the environment in the ``TAILSCALE_AUTH_KEY``
tradition, never a committed value. ``privilege_su.py`` then points its
``su_user`` at that account and demonstrates ``su=True`` with operations the
account can genuinely perform. ``sudo`` needs a binary, and one is in all
three families' own repositories: ``sudo`` in Ubuntu's main, EL's baseos and
Alpine's community. ``doas`` needs a binary too, and that is the one thing
provisioning cannot fix -- no Enterprise Linux repository carries doas at all,
not the EL 10 base repositories, not AppStream or CRB, and not EPEL, so
``privilege_doas.py`` guards on the two families that do have it rather than
building the tool from source, which no example may do.

Whether a grant file is needed on top of the package is a per-tool question,
and the answer came from the hosts rather than from the manuals. For the login
user, cloud-init writes a ``/etc/sudoers.d/90-cloud-init-users`` on all three
families -- on Alpine too, where the image ships the rule but not the binary
that would read it -- and its single line hands the login user
``ALL=(ALL) NOPASSWD:ALL``; ``sudo -n true`` succeeds as ``alpine`` after
``sudo -k`` clears the timestamp, so every single-flag demo elevates without an
extra grant. ``root`` is another matter on Alpine alone: the sudo package's
stock ``/etc/sudoers`` grants ``root ALL=(ALL:ALL) ALL``, but cloud-init
replaces that file with a stub that only includes ``/etc/sudoers.d``, leaving
root unable to invoke sudo. The chained demo in ``privilege_combined.py``
hits that: its fixed doas -> sudo -> su order renders ``doas -n sudo su ...``,
so the middle ``sudo`` runs as root and Alpine rejects it with ``root is not
in the sudoers file``. The Alpine step below therefore writes a
``/etc/sudoers.d/reemote-root`` drop-in restoring the package's own root line,
leaving cloud-init's file untouched, and the deprovision half deletes that
drop-in before it purges the package. Ubuntu and Enterprise Linux keep their
stock ``/etc/sudoers`` with the root line, so no drop-in is written there. The
``sudo_password`` ``privilege_sudo_pw.py`` attaches therefore stays inert next
to the cloud-init grant, and that is the point of the demo rather than a flaw
in it: sudo runs its askpass helper only when it actually needs a credential.

``doas`` is the one tool whose package is not enough. Ubuntu's ``doas`` deb
pulls in ``opendoas``, which installs ``/usr/bin/doas`` and a PAM profile but
ships no ``/etc/doas.conf`` at all, so without a second request ``doas -n``
would be denied on a freshly provisioned host: reemote's doas support is
passwordless (``doas -n`` -- the tool has no askpass mechanism and an asyncssh
channel offers no TTY), so the single line is ``permit nopass <login user>``.
Alpine needs neither step: its image already ships ``/etc/doas.conf`` with a
rule that covers the wheel member the demo logs in as.

The Ubuntu grant rides the *same* deploy as its package transaction, in the
order the dependency needs: the operation's facts are read before any of its
commands run, but the commands of the two requests execute in sequence within
the apply phase, and ``files.install`` mkdirs the parent directory of its
destination as part of the elevated install. Every request is fact-gated, so a
host that already has the tool and the rule plans no change and sends nothing:
the demo fleet re-runs this on every visit and pays only for the Alpine sudo
and Ubuntu doas installs the first time.

Deprovisioning reverses exactly what provisioning added, judged per family on
whether the image shipped it. ``sudo`` is a provisioning delta on Alpine alone
-- a stock Alpine image carries no sudo binary, which is the whole reason the
helper has to install one -- so it is purged there, and the host goes back to
being a doas-only machine. That restore matters beyond tidiness: an elevated
fact re-read picks its tool per host in the order sudo, doas, su, so leaving
sudo installed would silently switch every other Alpine example's fallback
reads onto a binary the image never had. ``doas`` is a provisioning delta on
Ubuntu alone, where the repository carries it and the image does not install
it, but the purge has to reach past the name the helper installed: on newer
Ubuntu ``doas`` is a thin package that depends on ``opendoas``, which owns
``/usr/bin/doas``, so removing ``doas`` alone leaves the binary behind as an
orphan. The old release calls that binary ``doas`` and has no ``opendoas`` in
its index at all, so the orphan step probes rather than names it -- a second
Ubuntu-only transaction on a host that never gained anything would fail on an
unknown package name. The grant file is removed *before* the package that
reads it, and the removal is explicit rather than left to the transaction:
Ubuntu's ``opendoas`` deb ships a binary, a PAM profile and no
``/etc/doas.conf`` at all, so the file this helper created is not one dpkg
knows about and a purge would leave it behind on a host that still had doas
installed. What this helper did write to sudoers is removed too: the Alpine
``/etc/sudoers.d/reemote-root`` drop-in goes before the sudo package is
purged, so sudoers returns to exactly the cloud-init-written state. Cloud-init's
own login-user rules are never touched -- they belong to the host, not to this
directory. The su
demonstration's state is the account itself: the deprovision half removes
``reemote_su_demo`` and its home on every family (and any credential spool a
crashed provisioning run left in ``/tmp``), because a login account is a
bigger footprint than any package.

The module is both importable (``from provision_privilege import
inventory_parser, PACKAGE_MODULES``) and a standalone program. Pass the
inventory file with ``--inventory`` (``-i``) and the desired state with
``--present`` (``-p``), for example::

    uv run python examples/core/privilege/provision_privilege.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_privilege.py`` rather than ``provision.py``: the example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against another directory's cached helper.
"""

import argparse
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

# Families the privilege demos cover; an inventory entry of any other family
# is left alone entirely, matching the other examples' provisioning scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The package manager per OS family, selected from the host's static ``family``:
# a host is never addressed by a manager it does not have. The provisioning
# steps and the demos' vehicle package both go through it, so it lives here
# where every script can import it rather than being duplicated per script.
PACKAGE_MODULES = {
    "Ubuntu": apt.packages,
    "RedHat": dnf.packages,
    "Alpine": apk.packages,
}

# The sudo and doas demos' vehicle package: one package that exists in all
# three families' own repositories and starts no service -- so no run can bind
# port 80 or leave a daemon behind. Installing it gives each of those two demos
# one elevated package transaction; uninstalling it again at the end of the
# same run (on the families whose images do not ship it) keeps the host as
# found.
NANO_PACKAGES = ("nano",)

# The sudo and doas demos' shared marker file, the file half of their vehicle:
# each of those two examples installs it with ``files.install`` and removes it
# again with ``files.file`` inside its own deploy, so a run leaves nothing
# behind and this helper has no example residue to clean up. It lives in
# ``/etc``, which only root can write, so creating and removing it genuinely
# exercises the escalation.
DEMO_FILE = "/etc/reemote-privilege-demo"
DEMO_CONTENT = "reemote privilege escalation demonstration marker.\n"

# What this helper installs. Both names are spelled identically in every family
# that carries them: ``sudo`` everywhere, ``doas`` on the two families whose
# repositories have it.
SUDO_PACKAGES = ("sudo",)
DOAS_PACKAGES = ("doas",)

# The doas grant file this helper writes on Ubuntu, and the mode its tool
# insists on: doas refuses a group- or world-writable configuration.
DOAS_CONF = "/etc/doas.conf"

# The sudo drop-in this helper writes on Alpine and the exact stock rule it
# restores: the sudo package ships ``root ALL=(ALL:ALL) ALL`` in
# ``/etc/sudoers``, but cloud-init replaces that file with a stub that only
# includes ``/etc/sudoers.d`` and grants the login user, leaving root unable to
# invoke sudo -- which the chained demo's doas -> sudo -> su order hits, since
# the middle sudo runs as root. sudo requires a root-owned file that no group
# or other user can write and ignores names containing ``.`` or ``~``, hence
# the 0440 mode and the dot-free name.
ROOT_SUDOERS_DROPIN = "/etc/sudoers.d/reemote-root"
ROOT_SUDOERS_RULE = "root ALL=(ALL:ALL) ALL\n"

# The account ``privilege_su.py`` elevates to. ``su`` authenticates the target
# account's own password, and no account on the fleet has one, so this helper
# creates a real unprivileged login account with its own home and gives it the
# operator's ``REEMOTE_SU_PASSWORD`` as its password -- an operator secret read
# from the environment in the ``TAILSCALE_AUTH_KEY`` tradition, never a
# committed value.
SU_DEMO_USER = "reemote_su_demo"
SU_DEMO_HOME = f"/home/{SU_DEMO_USER}"
SU_PASSWORD_ENV = "REEMOTE_SU_PASSWORD"

# Fallback credential for unattended runs (the example pipeline) where the
# operator secret is not exported. It is a demo-only password for the
# throwaway ``reemote_su_demo`` account, never a real credential.
SU_PASSWORD_DEFAULT = "reemote-su-demo-password"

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


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the privilege examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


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
    credential = os.environ.get(SU_PASSWORD_ENV) or SU_PASSWORD_DEFAULT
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
    """Install ``sudo`` with apk and restore root's stock sudoers grant.

    The only provisioning step that has to be flagged ``doas`` rather than
    ``sudo``: the host has no sudo to elevate with, so the transaction runs over
    the tool the image does ship. The package alone leaves one gap: cloud-init
    replaces Alpine's ``/etc/sudoers`` with a stub that only includes
    ``/etc/sudoers.d`` and grants the login user, dropping the stock
    ``root ALL=(ALL:ALL) ALL`` line -- so the second request restores that line
    as a drop-in for the chained demo, whose middle ``sudo`` runs as root after
    ``doas`` becomes root. Cloud-init's file and login-user rule are untouched.
    """
    yield op(
        apk.packages,
        name="Install sudo",
        packages=SUDO_PACKAGES,
        doas=True,
    )
    yield op(
        files.install,
        name="Restore root's sudoers grant",
        content=ROOT_SUDOERS_RULE,
        dest=ROOT_SUDOERS_DROPIN,
        mode="0440",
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
    """Provision the su demo account over ``sudo``.

    The account is one ``server.user`` request (home and all) on the two
    families whose images ship sudo passwordless. The password is NOT set
    here: ``server.user``'s ``password=`` wants an *encrypted* hash and the
    operator supplies plain text, so the account is created locked and
    :func:`provision_su` fills the password in with the host's own
    ``chpasswd`` once every request has applied.
    """
    yield op(
        server.user,
        name="Create the su demonstration account",
        user=SU_DEMO_USER,
        home=SU_DEMO_HOME,
        create_home=True,
        sudo=True,
    )


def ensure_su_doas(host: Host) -> Generator[OperationRequest]:
    """The Alpine twin of :func:`ensure_su_sudo`, over the image's own ``doas``.

    The account work elevates over the ``doas`` the image carries with its
    ``permit nopass`` rule, so it does not depend on ``ensure_sudo_apk`` having
    run first, whatever order the caller provisions in.
    """
    yield op(
        server.user,
        name="Create the su demonstration account",
        user=SU_DEMO_USER,
        home=SU_DEMO_HOME,
        create_home=True,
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

    Provisions the ``reemote_su_demo`` account on every family in the
    inventory, then sets the account's password from *credential* -- the
    operator's ``REEMOTE_SU_PASSWORD``, handed in by the caller so this helper
    never reaches for the environment itself. The password is staged as
    ``files.install`` content (rendered in every log as ``scp <files
    install>``) and consumed by the host's own ``chpasswd``; the plaintext
    appears in no command string. Same error contract as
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


# A teardown barrier: the same shape the directory's deploys have.
Deploy = Callable[[Host], Generator[OperationRequest]]


def teardown_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Delete the doas grant file, then purge the doas the helper installed.

    Two requests in dependency order inside one apply phase: the file goes first,
    because the deb does not own it and so no transaction would take it away. The
    purge only names ``doas``, which on newer releases is the wrapper and not the
    binary -- the orphan it leaves behind is removed afterwards, by
    ``_purge_orphan_doas``. The sudo half of the helper's work needs no reversal
    here: Ubuntu shipped both the binary and its ``NOPASSWD`` rule.
    """
    yield op(
        files.file,
        name=f"Remove {DOAS_CONF}",
        path=DOAS_CONF,
        present=False,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Remove doas",
        packages=DOAS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def teardown_alpine(host: Host) -> Generator[OperationRequest]:
    """Remove the sudoers drop-in and hand back sudo, over the family's own doas.

    The requests are flagged ``doas`` rather than ``sudo`` -- the host may have
    no sudo left to remove with by the time this runs, and the image's doas
    always works. The drop-in goes first, leaving sudoers as cloud-init wrote
    it, and purging sudo is what returns the host to the state the rest of the
    suite expects, the one where an elevated read has no sudo to fall back to.
    The demos' artifacts are not this helper's to remove: ``nano`` and the
    marker files are example residue, removed by the examples themselves.
    """
    yield op(
        files.file,
        name=f"Remove {ROOT_SUDOERS_DROPIN}",
        path=ROOT_SUDOERS_DROPIN,
        present=False,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Remove sudo",
        packages=SUDO_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's supporting-software teardown, keyed like the provision tables.
# RedHat needs no entry: the image shipped sudo, carries no doas package, and
# gained nothing from provisioning.
DEPROVISIONERS: dict[str, Deploy] = {
    "Ubuntu": teardown_ubuntu,
    "Alpine": teardown_alpine,
}


def su_removal_flags(host: Host) -> dict[str, bool]:
    """The escalator that can remove the demo account on this family.

    ``doas`` on Alpine -- this teardown still has the image's own tool even
    after sudo is purged -- and ``sudo`` on the two families that ship it.
    """
    return {"doas": True} if host.family == "Alpine" else {"sudo": True}


def teardown_su(host: Host) -> Generator[OperationRequest]:
    """Remove the su demo account, its home and any leftover credential spool.

    The account is the su demonstration's whole footprint: ``server.user`` with
    ``present=False`` and ``remove_home=True`` deletes the user and the home
    the demo wrote into. The spool removal needs no elevation -- the file is
    login-user-owned -- and is a no-op on a host where nothing crashed.
    """
    yield op(
        files.file,
        name=f"Remove {SU_CREDENTIAL_SPOOL}",
        path=SU_CREDENTIAL_SPOOL,
        present=False,
    )
    yield op(
        server.user,
        name="Remove the su demonstration account",
        user=SU_DEMO_USER,
        present=False,
        remove_home=True,
        **su_removal_flags(host),
    )


# The probe that keeps the orphan purge off the hosts that do not need it, and
# the purge itself. The old Ubuntu release has no ``opendoas`` package at all,
# so the name cannot simply join the doas purge -- apt would fail on an
# unknown package -- and the installed check decides instead.
DOAS_ORPHAN_PROBE = "dpkg-query -W opendoas"
DOAS_ORPHAN_RESTORE = "apt-get -y purge opendoas"


async def _hosts_by_probe(
    entries: list[dict[str, Any]], probe: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split the entries into (probe passed, probe failed) with one shell round trip.

    The probe runs unprivileged, so a non-zero exit means only that the test was
    false -- an unknown package -- not that anything failed.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=probe)
    passed: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for entry in entries:
        target = passed if results[entry["host"]]["exit_status"] == 0 else failed
        target.append(entry)
    return passed, failed


async def _elevated(entries: list[dict[str, Any]], command: str) -> None:
    """Run one privileged shell command on exactly these entries, or raise.

    Nothing is sent when the list is empty, which is how a probe-gated step stays
    off the hosts that never needed it. A non-zero exit is a real failure and is
    raised as ``CommandError`` naming the host.
    """
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(
        hosts,
        Shell,
        command=command,
        env={"DEBIAN_FRONTEND": "noninteractive"},
        sudo=True,
    )
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _purge_orphan_doas(entries: list[dict[str, Any]]) -> None:
    """Remove the ``opendoas`` binary that purging ``doas`` can leave behind.

    Newer Ubuntu releases split the package the helper installed in two: ``doas``,
    now gone, and ``opendoas``, which owns the executable. The old release has no
    such package, so the name cannot simply be added to the purge -- apt would
    fail on an unknown package -- and the installed check decides instead.
    """
    if not entries:
        return
    installed, _ = await _hosts_by_probe(entries, DOAS_ORPHAN_PROBE)
    await _elevated(installed, DOAS_ORPHAN_RESTORE)


async def deprovision_privilege(inventory: list[dict[str, Any]]) -> None:
    """Undo the provisioning on every family that gained something.

    The mirror of the ``--present True`` half: first the su demonstration's
    account and its home on every family, then each family's tool teardown
    deploy, then the Ubuntu-only orphan purge the transactions cannot express.
    Prints nothing -- the caller owns the output -- and the same error contract
    applies: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing
    command. A host that never gained anything plans no change and sends
    nothing. It does not touch the demos' artifacts: ``nano`` and the marker
    files are example residue, and each example removes its own.
    """
    await run(inventory, teardown_su)
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    await _purge_orphan_doas(ubuntu)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help=(
            "whether the privilege demos' supporting software should be "
            "present (True) or absent (False)"
        ),
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    if args.present:
        # The su account's password is an operator secret; fail naming the
        # variable before anything is contacted, the tailscale-key pattern.
        credential = su_credential()
        for label, table in (
            ("sudo", SUDO_PROVISIONERS),
            ("doas", DOAS_PROVISIONERS),
            ("su", SU_PROVISIONERS),
        ):
            names = [
                entry["host"] for entry in inventory if entry.get("family") in table
            ]
            if names:
                print(f"== Provisioning {label} on: {', '.join(names)} ==")
            else:
                print(
                    f"== No host provisioning can give {label} to; nothing to do =="
                )
    else:
        print(f"== Deprovisioning the supporting software on: {', '.join(hosts)} ==")

    try:
        if args.present:
            await provision_sudo(inventory)
            await provision_doas(inventory)
            await provision_su(inventory, credential)
        else:
            await deprovision_privilege(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print(
            "== supporting software ready (sudo everywhere, with root's stock "
            f"sudoers grant restored on Alpine at {ROOT_SUDOERS_DROPIN}, doas on "
            f"Alpine and Ubuntu with {DOAS_CONF} where it was needed, and "
            f"{SU_DEMO_USER} provisioned with its password set) =="
        )
    else:
        print(
            "== supporting software removed (the Alpine root drop-in and sudo "
            "gone from Alpine, doas and its grant gone from Ubuntu, and the su "
            "demonstration account gone from every family) =="
        )


if __name__ == "__main__":
    asyncio.run(main())
