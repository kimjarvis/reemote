# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision fail2ban on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``fail2ban`` module drives the ``fail2ban-client`` command and
deliberately does not install it. The module drops the baseline's
``requires_command`` gate, so a host without the tool raises
``CommandNotFoundError`` instead of answering an invented empty jail list. A
bare demo host has no fail2ban at all, which is what made every fact read and
every operation in the suite die with ``fail2ban-client: command not found``.

The other example scripts in this directory assume fail2ban is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` and
:func:`privilege_kwargs` from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards.

Installing the package is not by itself enough to run those examples. Five of
the six scripts address a jail -- they name ``sshd`` outright and
``fail2ban_jails.py`` prints the jail list the other five depend on -- and
upstream ``jail.conf`` ships every jail disabled, so a bare install leaves
``fail2ban-client status sshd`` answering that no such jail exists. This module
therefore performs the four steps an operator would, in the order the
dependencies force::

    # Ubuntu -- fail2ban is in the archive
    sudo apt-get install -y fail2ban

    # RedHat -- fail2ban and its firewalld action are EPEL packages; enable
    # the repository first on a bare Enterprise Linux host
    sudo dnf -y install epel-release
    sudo dnf -y install fail2ban fail2ban-firewalld

    # Alpine -- fail2ban is in the main repository and pulls its OpenRC
    # script and iptables dependencies; a stock Alpine image has no sudo
    doas -n apk add fail2ban

    printf '[sshd]\\nenabled = true\\n' > /etc/fail2ban/jail.d/reemote-demo.conf
    sudo systemctl enable --now fail2ban       # Ubuntu and RedHat
    doas -n rc-update add fail2ban default     # Alpine (openrc.service)
    doas -n rc-service fail2ban start          # Alpine
    sudo fail2ban-client reload                # only if that file changed

The RedHat transaction carries a second package because the base RPM does not
supply the action Enterprise Linux needs. Without ``fail2ban-firewalld`` the
shipped ``jail.conf`` default ``banaction = iptables-multiport`` stands, and
every jail start shells out to an ``iptables`` binary Enterprise Linux no longer
installs. ``fail2ban-firewalld`` replaces the action defaults with
``firewallcmd-rich-rules``, which talks to the firewalld that actually runs
there. Ubuntu needs no companion: its package ships a
``jail.d/defaults-debian.conf`` that already selects the nftables action, the
systemd backend and the ``sshd`` jail. Alpine's ``fail2ban`` package pulls
``fail2ban-openrc`` and ``iptables`` with it, so its OpenRC init script and
default action are in place.

The RedHat deploy carries two ordered requests because a bare Enterprise Linux
host has no EPEL repository. One ``dnf`` transaction cannot see the repository
file another transaction of the same run writes, hence the separate leading
``epel-release`` request rather than one combined transaction; the enable step
is itself idempotent, because ``dnf.packages`` resolves ``epel-release``
through the installed virtual provides once the release package is in place.

The jail drop-in is written with ``files.install`` rather than ``files.put``:
``/etc/fail2ban`` is root-owned and a transfer rides unprivileged scp, so
``files.install`` is the operation that spools the text to ``/tmp`` and lands it
with one elevated request. It is idempotent on ``FileContents``, so a host that
already carries exactly those lines plans nothing, and it is a ``jail.d`` file
of the demo suite's own rather than an edit of ``jail.conf`` -- fail2ban merges
every ``jail.d`` fragment over the distribution's defaults, which is the point
of the directory. On Alpine the fragment also sets ``backend = polling``:
Alpine 3.25's fail2ban package ships a ``paths-debian.conf`` that sets
``sshd_backend = systemd``, but Alpine runs OpenRC, has no systemd Python module
and logs sshd to ``/var/log/messages`` (which the package's own
``jail.d/alpine-ssh.conf`` already names), so the systemd backend fails the
jail start with ``No module named 'systemd'``. Polling reads that file and works
on both Alpine releases. Every request elevates with the family's own tool:
``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine (via
:func:`privilege_kwargs`).

The install is the first pass; the jail fragment is written in a second pass
over all supported hosts; the service step rides a third pass, its own deploy
per family. ``systemd.service`` and ``openrc.service`` read the unit state
before they act, so planning them in the install deploy would look for a
service file the package has not created yet: a deploy gathers its facts before
any of its commands run. The reload rides a fourth pass, and is the reason it
is a pass at all -- on a cold host the unit starts with the drop-in already in
place and nothing needs reloading, while on a host whose ``fail2ban`` was
already running, changing that file is exactly the case
``fail2ban.reload_config`` exists for. So the jail write hands its report to
``changed_hosts``, and :func:`reload_fail2ban` yields a request only for the
hosts in that frozen set, the two-run handler idiom of ``docs/handlers.md``. A
converged host freezes an empty set and the deploy yields nothing at all.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
fail2ban on every host of the three supported families, idempotently.
``--present False`` (``-p False``, also accepted as ``-p=False``) reverses the
same steps in the order the dependencies force: stop and disable the service
(``systemd.service`` on Ubuntu/RedHat, ``openrc.service`` on Alpine), remove the
suite's own ``jail.d`` fragment with ``files.file(present=False)``, then remove
each family's packages -- the Ubuntu deb purged through ``apt.packages``, the
whole Enterprise Linux fail2ban package set (the ``fail2ban`` engine, its
``fail2ban-server``/``fail2ban-sendmail``/``fail2ban-selinux`` subpackages and
``fail2ban-firewalld``) with
``extra_uninstall_args="--setopt=clean_requirements_on_remove=False"`` (dnf's
default dependency cleanup can otherwise be aborted by a failing scriptlet in a
dragged-in package and strand fail2ban installed), and the Alpine apk with
``apk.packages(present=False)``. ``dnf.packages`` skips names that are not
installed, so listing the whole set is safe on a host where only some are
present, and the shared ``epel-release`` repository package is left in place.
A host that never provisioned plans no change on every step. This script is
responsible only for installing and uninstalling supporting software, not for
undoing changes made by the example scripts; each example undoes its own
runtime changes.

The module is both importable (``from provision_fail2ban import
provision_fail2ban``) and a standalone program. Pass the inventory file with
``--inventory`` (``-i``) and the desired state with ``--present`` (``-p``), for
example::

    uv run python examples/modules/fail2ban/provision_fail2ban.py --inventory inventory.json --present True
    uv run python examples/modules/fail2ban/provision_fail2ban.py --inventory inventory.json --present False

Use ``--present False`` to deprovision. The basename is deliberately
``provision_fail2ban.py`` rather than ``install.py`` or ``provision.py``: other
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

import argparse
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
    changed_hosts,
    dnf,
    fail2ban,
    files,
    op,
    openrc,
    run,
    systemd,
    validate_inventory,
)

# Families the fail2ban examples cover; an inventory entry of any other family
# is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The escalation tool per OS family: Ubuntu and RedHat ship passwordless sudo,
# while a stock Alpine image ships only passwordless doas and no sudo at all.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The Ubuntu package set: fail2ban alone, because the Debian package's own
# ``jail.d/defaults-debian.conf`` already carries the action and jail choices the
# examples rely on. A module-level tuple so the request kwargs stay hashable and
# identical in the prepare and apply phases.
FAIL2BAN_PACKAGES = ("fail2ban",)

# The Alpine package set: fail2ban in Alpine's main repository; its dependencies
# pull ``fail2ban-openrc`` (the init script openrc.service manages) and iptables.
ALPINE_PACKAGES = ("fail2ban",)

# The Enterprise Linux set: the engine plus the subpackage that redirects its
# ban actions from the absent ``iptables`` binary to the running firewalld (see
# the module docstring). Both arrive from EPEL, which the deploy enables first.
EL_PACKAGES = ("fail2ban", "fail2ban-firewalld")

# The complete Enterprise Linux removal set: installing the ``fail2ban``
# metapackage pulls ``fail2ban-server`` (which owns ``fail2ban-client``, the
# package tree and the site-packages copy), ``fail2ban-sendmail`` and
# ``fail2ban-selinux`` as dependents. ``dnf.packages(present=False)`` filters
# the tuple against the installed-packages fact before yielding ``dnf remove``,
# so absent names are skipped and a host where only some survived still
# converges.
EL_REMOVE_PACKAGES = (
    "fail2ban",
    "fail2ban-firewalld",
    "fail2ban-server",
    "fail2ban-sendmail",
    "fail2ban-selinux",
)

# The EPEL repository-release package, enabled on Enterprise Linux before the
# fail2ban transaction so both packages resolve on a bare EL9/EL10 host. A
# module-level tuple so the request kwargs stay hashable and identical across
# the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The jail fragment the suite owns. ``.conf`` under ``jail.d`` is merged over
# ``jail.conf`` by fail2ban itself, and only ``[sshd]``/``enabled`` are needed to
# give the examples a real jail to address. Alpine also pins the polling backend
# over its newer paths-debian.conf, which selects systemd where Alpine has none.
JAIL_PATH = "/etc/fail2ban/jail.d/reemote-demo.conf"
JAIL_CONTENT = "[sshd]\nenabled = true\n"
ALPINE_JAIL_CONTENT = "[sshd]\nenabled = true\nbackend = polling\n"


def jail_content(family: str) -> str:
    """The drop-in content for one family: Alpine pins polling, the rest default."""
    return ALPINE_JAIL_CONTENT if family == "Alpine" else JAIL_CONTENT


# The notifying request name, so the reload pass can select exactly the hosts
# whose jail file changed. ``changed_hosts`` matches on the request name.
CONFIG_NAMES = ("Enable the sshd jail",)

# The unit both init systems' packages install under this name; one process
# serves the client socket every fact and operation in this suite reads.
SERVICE_NAME = "fail2ban"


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
    """Build the parser shared by the fail2ban examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def install_fail2ban_apt(host: Host) -> Generator[OperationRequest]:
    """Install fail2ban from the Ubuntu archive with ``apt``.

    One request, branch-free, so the sequence is identical in the prepare and
    apply phases. ``apt.packages`` is idempotent on ``AptPackages``: a host that
    already has the deb plans no change and sends nothing. Installing writes the
    root-owned dpkg database and the package's ``/etc/fail2ban`` tree, hence
    ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install fail2ban",
        packages=FAIL2BAN_PACKAGES,
        sudo=True,
    )


def install_fail2ban_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install fail2ban and its firewalld action with ``dnf``.

    The RedHat half of the same step, as two ordered requests in one
    branch-free deploy so the prepare and apply sequences match: the
    ``epel-release`` transaction first, then the package transaction that
    reads the now-enabled repository. The two packages land in one
    transaction: ``fail2ban`` is the engine and the ``fail2ban-client`` the
    module shells out to, and ``fail2ban-firewalld`` is the drop-in that swaps
    ``jail.conf``'s ``banaction = iptables-multiport`` default for
    ``firewallcmd-rich-rules``, which is what works on a host that runs
    firewalld and ships no ``iptables`` binary. ``dnf.packages`` is idempotent
    on the installed-packages fact (and ``epel-release`` on the provides
    fact), and both requests are elevated because the rpm database and the
    config tree are root-owned.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )
    yield op(
        dnf.packages,
        name="Install fail2ban",
        packages=EL_PACKAGES,
        sudo=True,
    )


def install_fail2ban_apk(host: Host) -> Generator[OperationRequest]:
    """Install fail2ban from Alpine's main repository with ``apk``.

    The Alpine half. ``apk.packages`` is idempotent on the installed-packages
    fact: a host that already has fail2ban plans no change and sends nothing.
    The request elevates with ``doas=True`` because the Alpine image ships no
    ``sudo`` and its root-owned apk database needs root.
    """
    yield op(
        apk.packages,
        name="Install fail2ban",
        packages=ALPINE_PACKAGES,
        doas=True,
    )


def configure_jail(host: Host) -> Generator[OperationRequest]:
    """Enable the ``sshd`` jail by installing the suite's own ``jail.d`` fragment.

    The examples address ``sshd`` by name, and nothing in the distributions
    guarantees it is enabled -- the upstream ``jail.conf`` disables every jail.
    ``files.install`` is the spool-and-install half of that write: the content
    goes to a ``/tmp`` spool over scp and one elevated ``mkdir``/``cp``/``chmod``
    lands it at the root-owned destination, in a single deploy. Idempotence is on
    content, so a host that already carries the same lines yields no command;
    the request is named so the reload pass below can tell a real change from a
    no-op. Alpine's fragment also sets ``backend = polling`` (see the module
    docstring), so the content is chosen from the static family and stays stable
    across both phases. The escalation follows the host family through
    :func:`privilege_kwargs`.
    """
    yield op(
        files.install,
        name="Enable the sshd jail",
        content=jail_content(host.family),
        dest=JAIL_PATH,
        user="root",
        group="root",
        mode="0644",
        **privilege_kwargs(host.family),
    )


def start_fail2ban_systemd(host: Host) -> Generator[OperationRequest]:
    """Enable and start the ``fail2ban`` unit on the systemd families.

    The pass that has to follow the install, because its facts describe a
    service file the package creates. ``systemd.service`` compares the desired
    ``running``/``enabled`` state with the unit facts first, so a host whose
    install already brought the server up yields nothing; the request only
    closes the gap where the unit is stopped or disabled. Managing a system
    unit needs root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Start and enable fail2ban",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
    )


def start_fail2ban_openrc(host: Host) -> Generator[OperationRequest]:
    """Enable and start ``fail2ban`` on Alpine through OpenRC.

    ``openrc.service`` reads the ``OpenrcServices``/``OpenrcEnabled`` facts for
    the ``default`` runlevel first, so a service already running and enabled
    plans no change. Alpine elevates with passwordless ``doas``.
    """
    yield op(
        openrc.service,
        name="Start and enable fail2ban",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        doas=True,
    )


def stop_fail2ban_systemd(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the systemd ``fail2ban`` unit (fact-gated)."""
    yield op(
        systemd.service,
        name="Stop and disable fail2ban",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
    )


def stop_fail2ban_openrc(host: Host) -> Generator[OperationRequest]:
    """Stop and disable OpenRC's ``fail2ban`` service (fact-gated)."""
    yield op(
        openrc.service,
        name="Stop and disable fail2ban",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        doas=True,
    )


def remove_jail_fragment(host: Host) -> Generator[OperationRequest]:
    """Delete the suite's own jail.d fragment, leaving the package tree alone."""
    yield op(
        files.file,
        name="Remove the sshd jail fragment",
        path=JAIL_PATH,
        present=False,
        **privilege_kwargs(host.family),
    )


def remove_fail2ban_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the deb (fact-gated on AptPackages)."""
    yield op(
        apt.packages,
        name="Remove fail2ban",
        packages=FAIL2BAN_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_fail2ban_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the fail2ban engine and every subpackage it installed.

    The ``fail2ban`` metapackage pulls ``fail2ban-server`` (owning
    ``fail2ban-client`` and ``/etc/fail2ban``), ``fail2ban-sendmail`` and
    ``fail2ban-selinux``; removing only ``fail2ban`` and
    ``fail2ban-firewalld`` left those behind. Listing the whole set in one
    request closes that gap, and ``dnf.packages`` drops any name that is not
    installed. ``clean_requirements_on_remove=False`` keeps the transaction to
    the fail2ban packages. Left at its default, dnf also erases the dependencies
    it dragged in -- ``ipset`` among them -- and one failing scriptlet in a
    package the suite never named aborts the removal outright, so fail2ban stays
    installed and the steps after it never run. An orphaned dependency left
    installed is the cheaper outcome.
    """
    yield op(
        dnf.packages,
        name="Remove fail2ban packages",
        packages=EL_REMOVE_PACKAGES,
        present=False,
        extra_uninstall_args="--setopt=clean_requirements_on_remove=False",
        sudo=True,
    )


def remove_fail2ban_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: remove fail2ban with ``apk`` (fact-gated, ``doas``)."""
    yield op(
        apk.packages,
        name="Remove fail2ban",
        packages=ALPINE_PACKAGES,
        present=False,
        doas=True,
    )


def reload_fail2ban(
    host: Host, notified: frozenset[str] = frozenset()
) -> Generator[OperationRequest]:
    """Reload the jail policy, but only on the hosts whose fragment changed.

    The handler of this two-run sequence: it closes over the frozen set
    ``changed_hosts`` froze from :func:`configure_jail`'s report, so both of its
    phases reach the same decision and the determinism guard holds.
    ``fail2ban.reload_config`` is deliberately stateless -- it always issues
    ``fail2ban-client reload`` -- which is exactly why the *caller* has to gate
    it: a provisioner that reloaded unconditionally would churn a server that has
    nothing to pick up. A host absent from ``notified`` yields nothing.
    """
    if host.name in notified:
        yield op(
            fail2ban.reload_config,
            name="Reload the jail policy",
            **privilege_kwargs(host.family),
        )


# Each supported family's install and package-removal deploy, its service
# deploy, and its stop/disable twin. A family with no entry here is left alone
# entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_fail2ban_apt,
    "RedHat": install_fail2ban_dnf,
    "Alpine": install_fail2ban_apk,
}

DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_fail2ban_apt,
    "RedHat": remove_fail2ban_dnf,
    "Alpine": remove_fail2ban_apk,
}

STARTERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": start_fail2ban_systemd,
    "RedHat": start_fail2ban_systemd,
    "Alpine": start_fail2ban_openrc,
}

STOPPERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": stop_fail2ban_systemd,
    "RedHat": stop_fail2ban_systemd,
    "Alpine": stop_fail2ban_openrc,
}


async def provision_fail2ban(inventory: list[dict[str, Any]]) -> None:
    """Install, configure and start fail2ban on every supported host.

    Per family listed in :data:`PROVISIONERS` the matching entries are grouped
    from the static ``family`` key and driven through that family's install
    deploy; the jail fragment then runs as a second ``run`` over all supported
    families, the service bring-up as a third through each family's
    :data:`STARTERS` deploy (systemd on Ubuntu/RedHat, OpenRC on Alpine), and
    the gated reload as a fourth only if the fragment changed. An entry whose
    family has no table row is never connected, written to or sent a
    ``fail2ban-client`` command. Each ``run`` owns the hosts it builds and closes
    them, which is also why the later steps are separate deploys rather than
    steps inside the first: their facts have to be read after the install
    commands have run.

    Returns nothing and prints nothing -- it is a pure helper; the caller owns
    the output. An unreachable host or a rejected escalation raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed install, file write,
    service step or ``fail2ban-client reload`` raises ``CommandError`` naming
    the host and the command.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return

    for family, install in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, install)

    _, report, _ = await run(supported, configure_jail)
    assert report is not None

    for family, starter in STARTERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, starter)

    notified = changed_hosts(report, CONFIG_NAMES)
    if notified:
        await run(supported, lambda host: reload_fail2ban(host, notified))


async def deprovision_fail2ban(inventory: list[dict[str, Any]]) -> None:
    """Remove fail2ban on every supported host.

    The mirror of :func:`provision_fail2ban` in reverse: stop and disable the
    service per family through :data:`STOPPERS`, remove the suite's seeded
    fragment, then run each family's package removal from
    :data:`DEPROVISIONERS`. Unknown families are never contacted. Same error
    contract: ``HostConnectionError`` / ``PrivilegeError`` for transport and
    escalation failures, ``CommandError`` naming the host for a failing
    transaction or file write.
    """
    supported = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not supported:
        return

    for family, stopper in STOPPERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, stopper)

    await run(supported, remove_jail_fragment)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether fail2ban should be present (True) or absent (False)",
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

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} fail2ban on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_fail2ban(inventory)
        else:
            await deprovision_fail2ban(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== fail2ban ready (fail2ban-client status lists the sshd jail) ==")
    else:
        print("== fail2ban removed ==")


if __name__ == "__main__":
    asyncio.run(main())
