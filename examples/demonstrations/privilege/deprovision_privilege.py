# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hand the privilege demonstrations' host changes back after they have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_privilege.py`` and reverses what that helper installs as well as what
the three widened demos leave behind::

    sudo rm /etc/doas.conf && sudo apt-get purge -y opendoas doas   # Ubuntu
    doas apk delete sudo nano                              # Alpine
    sudo dnf -y remove nano                                # RedHat
    sudo apt-get -y --reinstall --force-confmiss install nano  # Ubuntu, nanorc gone
    sudo userdel -r reemote_su_demo                        # every family

Three things were installed on the fleet, and each one is judged on whether the
image shipped it. ``sudo`` is a provisioning delta on Alpine alone -- a stock
Alpine image carries no sudo binary, which is the whole reason the helper has to
install one -- so it is purged there, and the host goes back to being a
doas-only machine. That restore matters beyond tidiness: an elevated fact re-read
picks its tool per host in the order sudo, doas, su, so leaving sudo installed
would silently switch every other Alpine example's fallback reads onto a binary
the image never had. ``doas`` is a provisioning delta on Ubuntu alone, where the
repository carries it and the image does not install it, but the purge has to
reach past the name the helper installed: on newer Ubuntu ``doas`` is a thin
package that depends on ``opendoas``, which owns ``/usr/bin/doas``, so removing
``doas`` alone leaves the binary behind as an orphan. The old release calls that
binary ``doas`` and has no ``opendoas`` in its index at all, so the orphan step
probes rather than names it -- a second Ubuntu-only transaction on a host that
never gained anything would fail on an unknown package name. ``nano`` is neither:
it is in every repository, but only the Ubuntu images actually ship it -- the two
Enterprise Linux and two Alpine hosts had no ``nano`` before this directory ran --
so the package is removed on those four hosts and *kept* on the three Ubuntu ones.

Keeping nano on Ubuntu is the one place the teardown cannot stop at a package
transaction, because the demos' second operation deleted the ``/etc/nanorc`` the
deb owns. An installed package with a missing payload file plans no change, so
``apt.packages(present=True)`` would restore nothing; the step is the package
manager's own reinstall, sent only to the hosts whose probe says the file is
still gone. It is the same probe-gated shape ``provision_lxc`` uses for its
bridge, and on a host the directory never reached it sends nothing. The reinstall
needs one more flag than intuition suggests: dpkg reads a deleted conffile as a
local modification that a same-version reinstall must preserve, so the unpack
runs clean and ``/etc/nanorc`` stays absent until ``--force-confmiss`` tells dpkg
the file is missing and should be reinstalled.

The grant file is removed *before* the package that reads it, and the removal is
explicit rather than left to the transaction. Ubuntu's ``opendoas``
deb ships a binary, a PAM profile and no ``/etc/doas.conf`` at all, so the file
the helper created is not one dpkg knows about and a purge would leave it behind
on a host that still had doas installed. No sudoers file is touched, because none
is written: every image in the fleet already grants its login user passwordless
sudo through cloud-init, and that rule belongs to the host, not to this directory.
Either way, a passwordless rule created for a demo and left in place after the
tool that reads it is gone is exactly the kind of silent grant a teardown exists to
prevent.

The su demonstration's state is the account itself: ``teardown_su`` removes
``reemote_su_demo`` and its home on every family (and any credential spool a
crashed provisioning run left in ``/tmp``), because a login account is a
bigger footprint than any package. Nothing here reverses the ``httpd``
install that older revisions of ``privilege_su.py`` left on the two RedHat
hosts -- ``httpd-core`` is pinned by packages later trees install -- and that
is deliberate. The invariant this script protects is the one that breaks other
examples -- no bound port ``80``, no lingering escalation grant, no tool the
image did not ship, and no account this directory created.

The module is runnable on its own::

    uv run python examples/demonstrations/privilege/deprovision_privilege.py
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
    files,
    gather_action,
    op,
    run,
    server,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_privilege import (
    DOAS_CONF,
    DOAS_PACKAGES,
    NANO_PACKAGES,
    NANORC,
    SU_CREDENTIAL_SPOOL,
    SU_DEMO_USER,
    SUDO_PACKAGES,
)

# Two restore steps that a package transaction cannot express, each with the probe
# that keeps it off the hosts that do not need it. The first puts a deleted
# deb-owned conffile back: the package is still installed, so ``apt.packages``
# plans nothing, and ``--force-confmiss`` is what makes dpkg recreate the file
# rather than honour its deletion. The second takes the binary the ``doas`` purge
# orphans on the releases where ``doas`` is only a dependency wrapper.
NANORC_PROBE = f"test -e {NANORC}"
NANORC_RESTORE = (
    "apt-get -y -o Dpkg::Options::=--force-confmiss --reinstall install nano"
)
DOAS_ORPHAN_PROBE = "dpkg-query -W opendoas"
DOAS_ORPHAN_RESTORE = "apt-get -y purge opendoas"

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


def teardown_redhat(host: Host) -> Generator[OperationRequest]:
    """Remove the demo's vehicle, the only thing this family gained.

    Neither escalation step applies to Enterprise Linux -- sudo is in the base
    image, and there is no doas package to undo -- so the teardown is the mirror
    of the install the two demos ran.
    """
    yield op(
        dnf.packages,
        name="Remove nano",
        packages=NANO_PACKAGES,
        present=False,
        sudo=True,
    )


def teardown_alpine(host: Host) -> Generator[OperationRequest]:
    """Hand back sudo and the demo package, both through the image's own doas.

    Every request is flagged ``doas`` rather than ``sudo``, and the order is what
    makes that work: the package goes while the host still has both tools, and the
    last transaction -- the vehicle -- runs over the doas the image shipped.
    Removing sudo is what returns the host to the state the rest of the suite
    expects, the one where an elevated read has no sudo to fall back to. There is
    no sudoers file to delete, because provisioning wrote none.
    """
    yield op(
        apk.packages,
        name="Remove sudo",
        packages=SUDO_PACKAGES,
        present=False,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Remove nano",
        packages=NANO_PACKAGES,
        present=False,
        doas=True,
    )


# Each family's teardown deploy, keyed exactly like provision_privilege's tables.
DEPROVISIONERS: dict[str, Deploy] = {
    "Ubuntu": teardown_ubuntu,
    "RedHat": teardown_redhat,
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


async def _hosts_by_probe(
    entries: list[dict[str, Any]], probe: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split the entries into (probe passed, probe failed) with one shell round trip.

    The probe runs unprivileged, so a non-zero exit means only that the test was
    false -- an absent file, an unknown package -- not that anything failed.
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


async def _restore_nanorc(entries: list[dict[str, Any]]) -> None:
    """Reinstall nano, conffile and all, on the Ubuntu hosts missing ``/etc/nanorc``.

    The demos manage that file with ``files.file(present=False)``, so on a family
    that shipped the package the teardown has to give the file back rather than
    merely assert the package. ``test -e`` decides per host, and only the hosts
    that fail the probe get the elevated reinstall.
    """
    if not entries:
        return
    _, missing = await _hosts_by_probe(entries, NANORC_PROBE)
    await _elevated(missing, NANORC_RESTORE)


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
    """Undo the provisioning and the vehicle on every family that was changed.

    The mirror of ``provision_privilege``: first the su demonstration's
    account and its home on every family, then each family's tool teardown
    deploy, then the two Ubuntu-only restore steps the transactions cannot
    express. Prints nothing -- the caller owns the output -- and the same
    error contract applies: ``HostConnectionError`` / ``PrivilegeError`` for
    transport and escalation failures, ``CommandError`` naming the host for a
    failing command. A host that never gained anything plans no change and sends
    nothing.
    """
    await run(inventory, teardown_su)
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    await _purge_orphan_doas(ubuntu)
    await _restore_nanorc(ubuntu)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"] for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning the privilege demos on: {', '.join(hosts)} ==")
    try:
        await deprovision_privilege(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(
        "== grants and tools gone (sudo back to Alpine's doas-only state, doas and "
        "its grant gone from Ubuntu, nano gone where it was installed, and the su "
        "demonstration account gone from every family) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
