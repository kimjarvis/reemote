# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision classic LXC on the demo hosts before the lxc examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/lxc/``: the
reemote ``lxc`` module drives the liblxc command-line tools against whatever
the host already has, and reports a missing one as ``CommandNotFoundError``
rather than inventing an empty container list -- so on a stock AlmaLinux 10 or
Ubuntu 24.04 host, where the demo user's PATH has no ``lxc-create`` at all,
every example in the directory dies with ``exit 127`` before it reads or writes
any LXC state. This module installs the tools, brings up the network the default
container configuration expects, and creates the one demo container the
examples read.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y lxc lxc-templates              # Ubuntu
    sudo dnf -y install epel-release                       # RedHat only
    sudo dnf -y install lxc lxc-templates dnsmasq          # RedHat only
    sudo systemctl enable --now lxc-net                    # Ubuntu and RedHat
    ip link show lxcbr0 || sudo /usr/libexec/lxc/lxc-net start
    sudo lxc-create -n web-01 -t download -- -d debian -r bookworm -a amd64
    sudo lxc-start -n web-01

The package names are the first thing the two families disagree about. Both ship
the tools as ``lxc``, and both separate them from the *templates*: Ubuntu's
``lxc`` deb owns no ``/usr/share/lxc/templates`` at all and splits them between
``liblxc-common`` (which owns ``lxc-download``, and is a hard dependency of
``lxc``) and ``lxc-templates`` (the legacy per-distro templates), and Enterprise
Linux keeps the same split inside EPEL, where ``lxc-libs`` owns the units and
``/etc/lxc/default.conf`` while ``lxc-templates`` owns ``lxc-download``. Every
tuple therefore carries the family's own spelling, and each install is
idempotent on its package manager's installed-packages fact, so a converged host
plans no change and a re-run sends nothing.

The ``"Alpine"`` family is deliberately absent, as it is from the lxd and mysql
helpers. Alpine does package liblxc -- an ``lxc`` plus ``lxc-templates`` and
``lxc-download`` split -- but the demo host runs a ``-virt`` kernel that ships no
``bridge`` module, so the ``ip link add dev lxcbr0 type bridge`` every lxc-net
bring-up runs fails with ``Unknown device type`` and there is no bridge for a
container to start into. Installing a different kernel and rebooting is not a
step an example may take, so classic LXC is scoped to the two systemd families
and :data:`PROVISIONERS` is the only route to a connection: an inventory entry
whose ``family`` has no entry there is never materialized, never contacted and
never sent an ``lxc`` command.

Enterprise Linux needs a repository before it needs a package: neither the EL10
base repositories nor AppStream carry liblxc, so the RedHat half installs
``epel-release`` first and only then resolves ``lxc`` through EPEL. ``dnsmasq``
is asked for by name there, because EPEL's ``lxc`` only recommends the server
Ubuntu pulls in as ``dnsmasq-base``: it is the bridge's DHCP. Where a host also
runs firewalld, as the Enterprise Linux demo host does, its default zone drops a
guest's DISCOVER before dnsmasq answers it, so the ``IPV4`` column an example
prints can read empty there -- nothing in this suite needs the address, only the
running container.

Some Enterprise Linux kernels cannot carry that bridge at all, and the helper
asks before it installs anything. ``/usr/libexec/lxc/lxc-net`` programs the
bridge through the *legacy* x_tables front end -- ``MASQUERADE``, ``udp``,
``tcp``, ``CHECKSUM`` -- and the trimmed ``_v2`` kernel build on the AlmaLinux 10
demo host ships no ``xt_*`` module and no ``iptable_nat``, so the unit fails with
``iptables: Bad rule (does a matching rule exist in that chain?)`` and leaves no
``lxcbr0`` behind it. No container can start into a bridge that cannot exist, so
installing the tools there would only produce thirteen failures that name a
kernel. One read-only ``modprobe`` probe therefore runs per RedHat host first, and
a host whose kernel answers no is set aside before a package is sent to it: the
helper returns it in a *blocked* mapping, and :func:`drop_blocked` prints
``== Skipped (host): reason ==`` and hands the caller the entries it may drive.
That is the shape the zfs and docker_compose_v2 helpers already use for the same
class of host gap, and it keeps one host's kernel from costing every other column
of a run.

The service step rides a *second* deploy because a deploy gathers its facts
before any of its commands run, and ``lxc-net.service`` is only on the host once
the package manager has put it there. Both families ship the unit as a
``Type=oneshot`` with ``RemainAfterExit``, so "running" means the bridge it
created is still up.

That step is the other half of why the helper exists. ``/etc/lxc/default.conf``
on both families configures every new container with
``lxc.net.0.link = lxcbr0``, and ``lxc-start`` fails outright when that bridge
is missing -- so provisioning is not finished when the packages are installed,
only when ``lxcbr0`` exists. The unit above has normally created it by then; the
step probes ``ip link show lxcbr0`` on every host and sends
``/usr/libexec/lxc/lxc-net start`` -- the same script the unit's ``ExecStart``
runs -- to the hosts where the probe still says no. The probe is what makes it
idempotent, and it is also a self-check: a RedHat host whose operator set
``USE_LXC_BRIDGE="false"`` gets its bridge back rather than a confusing start
failure three steps later.

The last pass creates the fixture the examples read. Four of them gather facts
about one specific container -- ``LxcContainerInfo``, ``LxcConfig``,
``LxcConfigFile`` and ``LxcSnapshots`` each target it by name -- and five more
attach to, create, configure, snapshot or stop it, while every fact in this
module raises rather than returning empty when its container is absent. The
fixture is built with the library's own ``lxc.container`` operation, with the
same name the creation example demonstrates, so the helper shows the operation
and the operation's own idempotence keeps the fixture cheap: a host that already
has a running ``web-01`` sends no command at all. The container is deliberately
created *without* the config entries ``lxc_config.py`` and
``lxc_container.py`` write, so those examples keep something to demonstrate.
Because every example awaits this helper first, an earlier example that stops
the container (``lxc_state.py``) is healed by the next one's provisioning pass.

Every step is flagged ``sudo=True``: the package transaction writes a
root-owned database, and creating and starting a system container needs root.
Both families in :data:`LXC_FAMILIES` carry the sudoers rule the other systemd
suites rely on, so the requests simply ask for it -- the run-as user and any
password stay in the inventory ``privilege`` section, never in the request.

The module is importable (``from provision_lxc import provision_lxc``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/lxc/provision_lxc.py

The basename is deliberately ``provision_lxc.py`` rather than ``install.py``
or ``provision.py``: the flatpak, server, lxd and incus example directories
already own those module names, and the offline example harness imports every
example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator, Mapping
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
    apt,
    dnf,
    gather_action,
    lxc,
    op,
    run,
    systemd,
    validate_inventory,
)

# The families classic LXC reaches on the demo inventory: the packages named
# below exist in both, and both can build the bridge those packages configure.
# Any other family is left alone.
LXC_FAMILIES = ("Ubuntu", "RedHat")

# Ubuntu's tools plus the legacy template package. ``lxc-download`` -- the
# template every example here uses -- arrives with ``liblxc-common``, which the
# ``lxc`` deb depends on, so it needs naming no more than its libraries do.
UBUNTU_PACKAGES = ("lxc", "lxc-templates")

# The EPEL release package, installed on Enterprise Linux first because neither
# the EL base repositories nor AppStream carry liblxc at all.
EPEL_PACKAGES = ("epel-release",)

# The tools, the templates and the bridge's DHCP server, from EPEL. ``lxc-libs``
# (the units, ``/etc/lxc/default.conf`` and ``/usr/libexec/lxc/lxc-net``) comes
# with as a dependency.
REDHAT_PACKAGES = ("lxc", "lxc-templates", "dnsmasq")

# The unit the Ubuntu deb and the EPEL RPM ship. Starting it is what creates
# lxcbr0 and runs dnsmasq on it; it is Type=oneshot + RemainAfterExit, so an
# enabled unit re-creates the bridge at boot and reads as active afterwards.
BRIDGE_UNIT = "lxc-net"

# The bridge the default container config names, and the two shell commands that
# check for it and create it. ``lxc-net start`` is the script the systemd unit's
# own ExecStart runs, so the belt-and-braces step below asks the host's package
# for the bridge rather than for a hand-built one.
BRIDGE_NAME = "lxcbr0"
BRIDGE_PROBE_COMMAND = f"ip link show {BRIDGE_NAME}"
BRIDGE_SETUP_COMMAND = "/usr/libexec/lxc/lxc-net start"

# The one question the EL10 kernel gap makes worth asking before anything is
# installed, and the read the bridge script's own failure answers: a bare
# ``modprobe`` per module, chained so the exit status *is* the verdict. Nothing
# masks it with an ``|| echo``, and loading a module a kernel already has loaded
# (or carries built in) costs nothing.
LXC_NET_PROBE = "modprobe iptable_nat && modprobe xt_MASQUERADE"

# The per-family capability probes, run before that family's install deploy.
# Ubuntu has none: the missing-module gap is an EL10 altarch kernel one, and
# probing a family that cannot fail would only add a connection and the chance of
# a false skip.
CAPABILITY_PROBES: dict[str, str] = {"RedHat": LXC_NET_PROBE}

# Stand-in reason for a blocked host that printed none: the exit status is the
# verdict, the text is only ever the detail. modprobe does write a ``FATAL`` line,
# but it writes it to stderr, so :func:`_check_capability` reads that first.
BLOCKED_REASON = (
    "the running kernel cannot load iptable_nat/xt_MASQUERADE, which lxc-net "
    f"needs to bring up the {BRIDGE_NAME} bridge containers attach to"
)

# The demo container the examples share. The name and template arguments match
# ``lxc_container.py`` so the helper provisions with the very operation that
# script demonstrates; the config entries are left to that script and to
# ``lxc_config.py``, which keep their demonstration on a provisioned host.
FIXTURE_CONTAINER = "web-01"
FIXTURE_TEMPLATE = "download"
FIXTURE_TEMPLATE_ARGS = ("-d", "debian", "-r", "bookworm", "-a", "amd64")


def is_ubuntu(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``. Enterprise Linux is the family that
    needs EPEL before liblxc can be resolved at all.
    """
    return host.family == "RedHat"


def is_lxc_host(host: Host) -> bool:
    """``when`` guard: the host runs a family :data:`LXC_FAMILIES` covers.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. It matches
    :data:`PROVISIONERS` exactly: a host this predicate rejects is never
    provisioned, so it must not be asked to run ``lxc`` either.
    """
    return is_ubuntu(host) or is_redhat(host)


def install_lxc_apt(host: Host) -> Generator[OperationRequest]:
    """Install the liblxc tools and the template packages with ``apt``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already carries both debs plans no change.
    The transaction writes the root-owned dpkg database, hence ``sudo=True``.
    ``lxc``'s postinst also debconf-asks about the bridge, which is why the
    request rides the driver's non-interactive environment rather than a
    preseed.
    """
    yield op(
        apt.packages,
        name="Install classic LXC",
        packages=UBUNTU_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def install_lxc_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable EPEL, then install the tools, the templates and dnsmasq.

    The RedHat half. Two requests in dependency order, both idempotent and both
    elevated: ``epel-release`` enables the repository liblxc only exists in, and
    ``dnf.packages`` then resolves ``lxc`` (which pulls ``lxc-libs``, owner of
    the units, of ``/etc/lxc/default.conf`` and of the ``lxc-net`` script) and
    ``lxc-templates`` (owner of ``lxc-download``) through it. ``dnsmasq`` is
    included because the bridge's DHCP is what gives a container its ``IPV4``,
    and EPEL's ``lxc`` only recommends it. The order matters inside the apply
    phase, where each step re-reads its facts after the previous one's commands
    ran: the install sees the repository the step before it enabled.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Install classic LXC",
        packages=REDHAT_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


def start_lxc_net(host: Host) -> Generator[OperationRequest]:
    """Enable and start ``lxc-net`` -- the bridge step.

    The second pass for both families, and the request that actually creates
    ``lxcbr0`` -- the unit the pass before installed the package for.
    ``systemd.service`` reads the unit state before it acts, so a host whose
    package already enabled the unit (the Ubuntu default) yields no command, and
    the oneshot's ``RemainAfterExit`` is what lets "running" mean "the bridge is
    still up" between boots.
    """
    yield op(
        systemd.service,
        name="Start the LXC bridge",
        service=BRIDGE_UNIT,
        running=True,
        enabled=True,
        sudo=True,
        when=is_lxc_host,
    )


# Each supported inventory family's install deploy, plus the service deploy that
# brings its bridge up. A family with no entry in PROVISIONERS is left alone
# entirely, which is what keeps the Alpine host -- no kernel bridge module, so no
# lxcbr0 -- from ever being connected.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_lxc_apt,
    "RedHat": install_lxc_dnf,
}

STARTERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": start_lxc_net,
    "RedHat": start_lxc_net,
}


def ensure_lxc_container(host: Host) -> Generator[OperationRequest]:
    """Create and start the demo container the examples read.

    The fixture pass, and the same operation ``lxc_container.py`` demonstrates:
    ``lxc.container`` reads ``LxcContainers`` first, so a host that already has a
    running ``web-01`` plans no change and sends nothing. The container is a
    system one, so the request runs as root. No ``config`` entries are requested
    here: writing them would consume the demonstration of ``lxc_container.py``
    and ``lxc_config.py``, which is exactly what the mysql helper does with the
    fixture schema and what this suite cannot afford.
    """
    yield op(
        lxc.container,
        name=f"Ensure {FIXTURE_CONTAINER}",
        container_name=FIXTURE_CONTAINER,
        template=FIXTURE_TEMPLATE,
        template_args=FIXTURE_TEMPLATE_ARGS,
        running=True,
        sudo=True,
        when=is_lxc_host,
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated shell command out over ``entries`` and check it.

    ``gather_action`` connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here, and the
    command is elevated with ``sudo`` just as the deploys elevate. An action's
    exit status is data, so a non-zero result is raised as a ``CommandError``
    naming the host and the command; an unreachable host or a rejected
    credential still raises ``HostConnectionError`` / ``PrivilegeError`` from the
    fan-out itself.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _start_bridge(entries: list[dict[str, Any]]) -> None:
    """Create ``lxcbr0`` on the hosts where the probe still finds none.

    The step that makes provisioning finish rather than merely install: every
    container created from ``/etc/lxc/default.conf`` names ``lxcbr0`` as its
    link, and ``lxc-start`` cannot attach a veth to a bridge that does not
    exist. :func:`start_lxc_net` has already run the script by now, so the probe
    normally answers "yes" and nothing is sent; the command only reaches a host
    whose unit was masked, failed or turned off by an operator. It is the unit's
    own ``ExecStart``, so the host's package supplies the bridge address,
    netmask and DHCP range rather than this helper.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    probes = await gather_action(hosts, Shell, command=BRIDGE_PROBE_COMMAND, sudo=True)
    missing = [entry for entry in entries if probes[entry["host"]]["exit_status"] != 0]
    if missing:
        await _run_shell(missing, BRIDGE_SETUP_COMMAND)


async def _check_capability(
    entries: list[dict[str, Any]], command: str
) -> dict[str, str]:
    """Fan ``command`` out over ``entries`` and return the hosts that answered no.

    A question about the booted kernel rather than a mutation, so a non-zero exit
    is the expected answer and nothing is raised for it: each blocked host maps to
    the last non-empty line of its own stderr -- what ``modprobe`` writes as its
    ``FATAL`` reason -- falling back to :data:`BLOCKED_REASON` when the host failed
    silently. Fresh ``Host`` objects, every connection closed in the ``finally`` so
    the probe never leaks a session; connection and privilege failures still raise,
    as they do for the other ``gather_action`` calls here.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    blocked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [
            line.strip()
            for line in (result["stderr"] or "").splitlines()
            if line.strip()
        ]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Return the entries an example may drive, naming each skipped host and why.

    ``blocked`` is what :func:`provision_lxc` returned. Each blocked host in
    ``inventory`` gets its own ``== Skipped (host): reason ==`` line -- the
    driver-side skip :func:`is_lxc_host` cannot produce, because a family name
    cannot speak for one host's kernel -- and the survivors keep their inventory
    order. An empty ``blocked`` prints nothing and copies the inventory through.
    """
    if not blocked:
        return list(inventory)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")
    return [entry for entry in inventory if entry["host"] not in blocked]


async def provision_lxc(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Install classic LXC, bring up its bridge and create the demo container.

    The shared prerequisite every lxc example awaits before its own gather or
    deploy. Scoped to :data:`LXC_FAMILIES`: the inventory is split by family
    before anything is contacted, so a host of another family is never
    materialized. Per supported family the barriers, in order, are:

    1. the read-only kernel capability probe (:data:`CAPABILITY_PROBES`, RedHat
       only), whose hosts answer no being set aside before anything is installed;
    2. the install deploy (``apt``/``dnf``; the RedHat one carries the
       EPEL step first), driven to completion by ``run``;
    3. the service deploy (:data:`STARTERS`), a separate ``run`` because a
       deploy's facts are read before any of its commands execute;
    4. the probe-gated ``lxc-net start`` shell step, which only sends anything to
       a host whose unit did not bring the bridge up on its own;
    5. the fixture deploy (:func:`ensure_lxc_container`), last within the same
       family group, because a container cannot start into a bridge that does
       not exist yet.

    Returns a mapping of every host the capability probe blocked to the reason its
    own probe gave -- empty when nothing was blocked. Pass it straight to
    :func:`drop_blocked`, which prints the skip lines and hands back the entries an
    example may drive; awaiting the helper alone, as the read-only examples do, is
    still correct, since a blocked host is never installed and never contacted
    again.

    Prints nothing -- it is a pure helper; the caller (an
    example's ``main`` or this module's) owns the output. With no supported host
    in the inventory this is a no-op. The fixture pass downloads a rootfs on the
    host's first run, so the first call is the slow one; every later call reads
    ``LxcContainers`` and sends nothing. A non-zero shell exit or a failed
    transaction raises ``CommandError`` naming the host; an unreachable host or
    a rejected credential raises ``HostConnectionError`` / ``PrivilegeError``. A
    failed *capability probe* raises nothing -- it is a skip.
    """
    blocked: dict[str, str] = {}
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        # The capability probe goes first: a kernel that cannot load the modules
        # the bridge script reaches for takes the packages happily and then fails
        # to start the unit, so it is asked before anything is installed.
        probe = CAPABILITY_PROBES.get(family)
        if probe:
            answers = await _check_capability(entries, probe)
            blocked.update(answers)
            entries = [entry for entry in entries if entry["host"] not in answers]
            if not entries:
                continue
        await run(entries, deploy)
        starter = STARTERS.get(family)
        if starter is not None:
            await run(entries, starter)
        await _start_bridge(entries)
        # Inside the family group: the container of this family's hosts needs
        # this family's bridge, which the two steps above just made.
        await run(entries, ensure_lxc_container)
    return blocked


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
            f"== Provisioning classic LXC on the {family} hosts: {', '.join(hosts)} =="
        )
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        blocked = await provision_lxc(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if blocked:
        # Name the hosts the kernel probe set aside, in the same lines the
        # sibling examples print (see :func:`drop_blocked`).
        drop_blocked(inventory, blocked)

    print(
        f"== classic LXC ready (the tools are installed, {BRIDGE_NAME} is up "
        f"and {FIXTURE_CONTAINER} is running) =="
    )


if __name__ == "__main__":
    asyncio.run(main())
