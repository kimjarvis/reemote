# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision fail2ban on the Ubuntu and RedHat hosts for the fail2ban examples.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/fail2ban/``: the
``fail2ban`` module drives the ``fail2ban-client`` command and deliberately
drops the baseline's ``requires_command`` gate, so a host without the tool
raises ``CommandNotFoundError`` instead of answering an invented empty jail
list. The AlmaLinux 10 demo host was handed over with no fail2ban at all, which
is what made every fact read and every operation in that suite die with
``sudo: fail2ban-client: command not found``.

Installing the package is not by itself enough to run those examples. All six
address a jail -- five name ``sshd`` outright and ``fail2ban_jails.py`` prints
the jail list the other five depend on -- and upstream ``jail.conf`` ships every
jail disabled, so a bare install leaves ``fail2ban-client status sshd``
answering that no such jail exists. This module therefore does the four things a
operator would, in the order the dependencies force::

    # Ubuntu -- fail2ban is in the archive's own ``universe`` component
    sudo apt-get install -y fail2ban

    # RedHat -- fail2ban is an EPEL package, and so is its firewalld subpackage;
    # a bare Enterprise Linux host does not ship the repository enabled
    sudo dnf -y install epel-release
    sudo dnf -y install fail2ban fail2ban-firewalld

    printf '[sshd]\\nenabled = true\\n' > /etc/fail2ban/jail.d/reemote-demo.conf
    sudo systemctl enable --now fail2ban
    sudo fail2ban-client reload                       # only if that file changed

The RedHat transaction carries a second package because of what the base RPM
does *not* contain. ``rpm -ql fail2ban`` lists no ``jail.d`` file at all on the
CentOS 9 demo host -- the ``jail.d/00-firewalld.conf`` that host does have is
owned by ``fail2ban-firewalld`` -- so without that subpackage the shipped
``jail.conf`` default ``banaction = iptables-multiport`` stands, and every jail
start shells out to an ``iptables`` binary the Enterprise Linux host has never
installed (the AlmaLinux 10 one reports ``package iptables is not installed``
and carries only ``iptables-libs``). ``fail2ban-firewalld`` replaces both action
defaults with ``firewallcmd-rich-rules``, which talks to the firewalld that
actually runs there (``active``, ``enabled``, ``firewall-cmd --state`` answers
``running``). Ubuntu needs no companion: its package ships a
``jail.d/defaults-debian.conf`` that already selects the nftables action, the
systemd backend and the ``sshd`` jail.

The RedHat deploy carries two ordered requests because of what a bare
Enterprise Linux host ships. Both demo EL hosts (AlmaLinux 10 and CentOS
Stream 9) came over with ``rpm -q epel-release`` answering *not installed* and
no ``epel.repo`` file, and a ``dnf repoquery fail2ban`` then finds nothing --
fail2ban is not in any base repository, so the install needs its repository
enabled first. One ``dnf`` transaction cannot see the repository file another
transaction of that same run writes, hence the separate leading
``epel-release`` request rather than one combined transaction; the enable step
is itself idempotent, because ``dnf.packages`` resolves ``epel-release``
through the installed virtual provides once the release package is in place.
The two-packages-in-one-transaction shape below is unchanged: the target
transaction reads the freshly enabled repository.

The jail drop-in is written with ``files.install`` rather than ``files.put``:
``/etc/fail2ban`` is root-owned and a transfer rides unprivileged scp, so
``files.install`` is the operation that spools the text to ``/tmp`` and lands it
with one elevated request. It is idempotent on ``FileContents``, so a host that
already carries exactly those two lines plans nothing, and it is a ``jail.d``
file of the demo suite's own rather than an edit of ``jail.conf`` or of the
crowdsec article's ``90-reemote.local`` -- fail2ban merges every ``jail.d``
fragment over the distribution's defaults, which is the point of the directory.

The last two steps ride their own deploys. ``systemd.service`` reads the unit
state before it acts, so planning it in the install deploy would look for a
service file the package has not created yet: a deploy gathers its facts before
any of its commands run, hence the second pass over the same host group. The
reload rides a third, and is the reason it is a pass at all -- on a cold host the
unit starts with the drop-in already in place and nothing needs reloading, while
on a host whose ``fail2ban`` was already running, changing that file is exactly
the case ``fail2ban.reload_config`` exists for. So the jail write hands its
report to ``changed_hosts``, and ``reload_fail2ban`` yields a request only for
the hosts in that frozen set, the two-run handler idiom of ``docs/handlers.md``.
A converged host freezes an empty set and the deploy yields nothing at all.

The ``"Alpine"`` family is deliberately absent from :data:`PROVISIONERS`, and
every example guards with ``is_ubuntu_or_redhat`` instead. The reason is the
shape of these requests, not the availability of the package (Alpine 3.24
carries ``fail2ban`` in its ``main`` repository): each request here is elevated
with ``sudo=True``, and the Alpine demo host has no ``sudo`` -- its escalator is
``/usr/bin/doas`` -- while the service step manages a systemd unit, which that
host does not run. Adding a third table entry would mean re-spelling all four
steps as ``doas=True`` requests around ``openrc.service``, which is a different
example than the one these six scripts are demonstrating.

Both install deploys and both later passes are idempotent and elevated, so a
converged host plans no change and sends no command.

The module is importable (``from provision_fail2ban import provision_fail2ban``)
and also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/fail2ban/provision_fail2ban.py

The basename is deliberately ``provision_fail2ban.py`` rather than ``install.py``
or ``provision.py``: other example directories already own those module names, and
the offline example harness imports every example in one process, where a reused
basename would resolve ``from ... import`` against the wrong directory's cached
helper.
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
    changed_hosts,
    dnf,
    fail2ban,
    files,
    op,
    run,
    systemd,
    validate_inventory,
)

# The Ubuntu package set: fail2ban alone, because the Debian package's own
# ``jail.d/defaults-debian.conf`` already carries the action and jail choices the
# examples rely on. A module-level tuple so the request kwargs stay hashable and
# identical in the prepare and apply phases.
FAIL2BAN_PACKAGES = ("fail2ban",)

# The Enterprise Linux set: the engine plus the subpackage that redirects its
# ban actions from the absent ``iptables`` binary to the running firewalld (see
# the module docstring). Both arrive from EPEL, which the deploy enables first.
EL_PACKAGES = ("fail2ban", "fail2ban-firewalld")

# The EPEL repository-release package, enabled on Enterprise Linux before the
# fail2ban transaction so both packages resolve on a bare EL9/EL10 host. A
# module-level tuple so the request kwargs stay hashable and identical across
# the prepare and apply phases.
EPEL_PACKAGES = ("epel-release",)

# The jail fragment the suite owns. ``.conf`` under ``jail.d`` is merged over
# ``jail.conf`` by fail2ban itself, and only ``[sshd]``/``enabled`` are needed to
# give the examples a real jail to address.
JAIL_PATH = "/etc/fail2ban/jail.d/reemote-demo.conf"
JAIL_CONTENT = "[sshd]\nenabled = true\n"

# The notifying request name, so the reload pass can select exactly the hosts
# whose jail file changed. ``changed_hosts`` matches on the request name.
CONFIG_NAMES = ("Enable the sshd jail",)

# The unit both distributions' packages install; one process serves the client
# socket every fact and operation in this suite reads.
SERVICE_NAME = "fail2ban"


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
    ``epel-release`` transaction first (the same leading-enable shape the
    server, ufw and caddy helpers use), then the package transaction that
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


def configure_jail(host: Host) -> Generator[OperationRequest]:
    """Enable the ``sshd`` jail by installing the suite's own ``jail.d`` fragment.

    The examples address ``sshd`` by name, and nothing in either distribution
    guarantees it is enabled -- the upstream ``jail.conf`` disables every jail and
    the Enterprise Linux package installs no ``jail.d`` file at all.
    ``files.install`` is the spool-and-install half of that write: the content
    goes to a ``/tmp`` spool over scp and one elevated ``mkdir``/``cp``/``chmod``
    lands it at the root-owned destination, in a single deploy. Idempotence is on
    content, so a host that already carries these two lines yields no command;
    the request is named so the reload pass below can tell a real change from a
    no-op.
    """
    yield op(
        files.install,
        name="Enable the sshd jail",
        content=JAIL_CONTENT,
        dest=JAIL_PATH,
        user="root",
        group="root",
        mode="0644",
        sudo=True,
    )


def start_fail2ban(host: Host) -> Generator[OperationRequest]:
    """Enable and start the ``fail2ban`` unit the examples all talk to.

    The pass that has to follow the install, because its facts describe a service
    file the package creates. ``systemd.service`` compares the desired
    ``running``/``enabled`` state with the unit facts first, so a host whose
    install already brought the server up yields nothing; the request only closes
    the gap where the unit is stopped or disabled. Managing a system unit needs
    root, hence ``sudo=True``.
    """
    yield op(
        systemd.service,
        name="Start and enable fail2ban",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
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
            sudo=True,
        )


# Each supported inventory family's install deploy -- its package manager, its
# package set and its escalator, frozen into one request. A family with no entry
# here is left alone entirely.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_fail2ban_apt,
    "RedHat": install_fail2ban_dnf,
}


async def provision_fail2ban(inventory: list[dict[str, Any]]) -> None:
    """Install, configure and start fail2ban on every Ubuntu and RedHat host.

    The shared prerequisite every fail2ban example awaits before its own gather
    or deploy. Per family listed in :data:`PROVISIONERS` the matching entries are
    grouped from the static ``family`` key and driven through that family's
    install deploy; the jail fragment, the unit and the gated reload then run as
    three further ``run`` calls over both supported families at once, since those
    three steps are family-independent. An entry whose family has no table row --
    an Alpine host -- is never connected, never written to and never sent a
    ``fail2ban-client`` command. Each ``run`` owns the hosts it builds and closes
    them, which is also why the later steps are separate deploys rather than
    steps inside the first: their facts have to be read after the install
    commands have run.

    Returns nothing and prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output. An unreachable host or a
    rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed install, file write, ``systemctl`` step or ``fail2ban-client reload``
    raises ``CommandError`` naming the host and the command.
    """
    supported = [entry for entry in inventory if entry.get("family") in PROVISIONERS]
    if not supported:
        return

    for family, install in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, install)

    _, report, _ = await run(supported, configure_jail)
    assert report is not None
    await run(supported, start_fail2ban)

    notified = changed_hosts(report, CONFIG_NAMES)
    if notified:
        await run(supported, lambda host: reload_fail2ban(host, notified))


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
        print(f"== Provisioning fail2ban on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        await provision_fail2ban(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== fail2ban ready (sudo fail2ban-client status lists the sshd jail) ==")


if __name__ == "__main__":
    asyncio.run(main())
