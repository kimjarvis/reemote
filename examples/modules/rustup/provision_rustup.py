# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the rustup toolchain manager on the demo hosts before the rustup examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``rustup_toolchains.py``, ``rustup_targets.py``,
``rustup_components.py`` and the four ``rustup_rustup_*.py`` gathers: the
reemote ``rustup`` module reads and mutates Rust toolchains through the
``rustup`` toolchain manager and deliberately does not install it. The module
also drops the design note's ``requires_command`` gating, so -- because the fact
commands are bare -- a host without rustup exits 127 and the gather raises
``CommandNotFoundError``. The module reports a missing toolchain as an error on
purpose; this helper makes the error go away by installing the toolchain, so the
examples demonstrate the real ``rustup toolchain list`` /
``target list --installed`` / ``component list --installed`` reading paths. It
provisions on every host family the shared inventory holds, because every
sibling example runs on all three of them.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y rustup                    # Ubuntu 24.04+
    sudo curl -fsSL <static.rust-lang.org>/.../rustup-init -o /usr/local/bin/rustup
    sudo chmod 755 /usr/local/bin/rustup              # RedHat, Ubuntu < 24.04
    doas apk add rustup                               # Alpine
    doas ln -s /usr/bin/rustup-init /usr/local/bin/rustup   # Alpine
    rustup set auto-self-update disable               # Ubuntu and RedHat

The package step is a real operation: ``install_rustup_apt`` yields an
``apt.packages`` request and ``install_rustup_apk`` an ``apk.packages`` one
(``packages`` set to that family's name above, elevated), driven by ``run`` over
the default ``Host.from_inventory`` factory, so it installs over the real SSH
transport and is idempotent on that manager's installed-packages fact -- a host
that already has the package plans no change and sends nothing. Debian and
Ubuntu from 24.04 up ship the toolchain manager as the ``rustup`` deb, which owns
``/usr/bin/rustup`` (and the ``cargo``/``rustc`` proxy symlinks); Alpine ships
the apk of the same name. The issue #121 sweep measured the Ubuntu caveat:
``E: Unable to locate package rustup`` on the 22.04 (jammy) host, because the
deb only entered the archive with noble, so the helper gathers
``LinuxDistribution`` over the Ubuntu entries and sends the older releases down
the download route below. Elevation differs by family the same way: ``apt``
writes a root-owned package database that ``sudo`` reaches, while the Alpine
host has no ``sudo`` installed at all -- ``sudo apk add`` would die with
``sh: sudo: not found`` before reaching ``apk`` -- so its request is flagged
``doas=True`` and the driver runs passwordless ``doas -n``.

Neither of those two names is usable on its own, which is why each family also
gets one elevated ``Shell`` step. Enterprise Linux has no rustup RPM at all: the
name resolves in no CentOS Stream 9 repository, EPEL included, and pre-noble
Ubuntu has no ``rustup`` deb either, so those halves download upstream's own
static installer and install it as
``/usr/local/bin/rustup`` -- a directory every demo host's ``PATH`` already
carries, which is what the bare ``rustup`` commands of the facts and operations
need. Alpine's apk is a partial one: the package owns only
``/usr/bin/rustup-init``, never a ``rustup``, but the binary dispatches on its
invoked name, so the symlink hands out the same toolchain manager. Both steps
begin with an ``if [ -x ... ]; then exit 0; fi`` test, so a re-run sends nothing
that changes the host, and both are carried by an explicit ``sh -c`` because
``sudo``/``doas`` exec their command directly rather than through a shell.

The last step is unprivileged and only fixes rustup's own behavior. rustup's
upstream build self-updates after a toolchain install unless told otherwise, and
that self-update refuses with ``error: rustup is not installed at
'~/.cargo'`` and exit 1 whenever the connecting user's cargo home belongs to a
distro ``cargo`` package and so holds no ``bin/rustup`` -- precisely the state on
the Enterprise Linux demo hosts, where ``cargo`` arrives from AppStream. Writing
``auto_self_update = "disable"`` into ``~/.rustup/settings.toml`` up front turns
the failure off, so ``rustup toolchain install`` reports the change it made
instead of an error. Ubuntu's deb behaves the same way once its ``/usr/bin/cargo``
shim has a cargo home of its own, so the step runs there too; Alpine's apk is
built with the self-update code compiled out (``self-update is disabled for this
build of rustup``) and needs no step at all.

Everything rustup installs afterwards -- every toolchain, target and component
the examples add -- lands in the *connecting user's* ``~/.rustup`` tree, which is
the tree the facts read, so only the placement of the ``rustup`` binary itself is
ever elevated.

The three family steps carry no ``when`` guard: the family is selected *before*
the step runs, because each one needs its own package manager, its own escalator
and (for RedHat) no package manager at all. ``provision_rustup`` groups the
inventory by ``family`` and drives only the matching step, so a host is contacted
exactly once and by the tools that exist on it, and an entry of an unknown family
is left alone entirely.

The module is importable (``from provision_rustup import provision_rustup``)
and also runnable on its own to provision the hosts without running an
example::

    uv run python examples/modules/rustup/provision_rustup.py

Note that installing the toolchain manager is not installing Rust: a freshly
provisioned host has no toolchain downloaded yet (fetching one is a network
operation nothing here performs), so the facts honestly answer their empty
shapes -- ``{}`` and ``None`` and ``[]`` -- until an example asks for one, and
every rustup example says so in its own docstring.

The basename is deliberately ``provision_rustup.py`` rather than
``install.py`` or ``provision.py``: the flatpak, gem, lxd, go, cargo and
server example directories already own those module names, and the offline
example harness imports every example in one process, where a reused basename
would resolve ``from ... import`` against the wrong directory's cached helper.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Coroutine, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    LinuxDistribution,
    OperationRequest,
    PrivilegeError,
    Shell,
    apk,
    apt,
    gather_action,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The Ubuntu deb that puts ``rustup`` (the toolchain manager every rustup fact
# command relies on, plus its ``cargo``/``rustc`` proxies) on the PATH. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# prepare and apply phases.
UBUNTU_RUSTUP_PACKAGES = ("rustup",)

# The first Ubuntu release whose archive carries that deb (the issue #121 sweep
# measured jammy's ``apt-cache policy rustup`` answering nothing at all; noble
# carries 1.26). Older releases take the RedHat download route instead.
UBUNTU_RUSTUP_DEB_MAJOR = 24

# The Alpine apk of the same name. It is *not* a mirror of the deb: the package
# ships ``/usr/bin/rustup-init`` only, which is why the family's step below also
# links it into place.
ALPINE_RUSTUP_PACKAGES = ("rustup",)

# Upstream's own static installer for the demo hosts' architecture. Enterprise
# Linux carries no rustup RPM in any repository and Ubuntu below 24.04 carries
# no deb, so this is the route to ``rustup`` there too; every demo host is
# x86_64.
RUSTUP_INIT_URL = (
    "https://static.rust-lang.org/rustup/dist/x86_64-unknown-linux-gnu/rustup-init"
)

# Where the RedHat and older-Ubuntu downloads and the Alpine symlink both put
# the binary: a
# directory on every demo host's default ``PATH``, so the bare ``rustup`` the
# facts and operations run resolves without a profile change.
RUSTUP_BIN = "/usr/local/bin/rustup"

# The RedHat and pre-noble Ubuntu step: upstream's installer, downloaded once
# and named ``rustup``.
# The ``if`` test makes a re-run a no-op, ``set -e`` reports the first failure,
# and the ``sh -c`` carrier is what lets ``sudo`` run a compound command.
RUSTUP_DOWNLOAD_COMMAND = (
    "sh -c 'set -e; "
    f"if [ -x {RUSTUP_BIN} ]; then exit 0; fi; "
    f"curl -fsSL {RUSTUP_INIT_URL} -o {RUSTUP_BIN}; "
    f"chmod 755 {RUSTUP_BIN}'"
)

# The Alpine step: the apk's ``rustup-init`` becomes a ``rustup``. rustup
# dispatches on ``argv[0]``, so the symlink is the whole bring-up; the test
# again keeps a re-run from touching the host.
RUSTUP_LINK_COMMAND = (
    "sh -c 'set -e; "
    f"if [ -x {RUSTUP_BIN} ]; then exit 0; fi; "
    "test -x /usr/bin/rustup-init; "
    f"ln -s /usr/bin/rustup-init {RUSTUP_BIN}'"
)

# Turns rustup's post-install self-update off for the connecting user (see the
# module docstring). Unprivileged: it writes ``~/.rustup/settings.toml``.
SELF_UPDATE_COMMAND = "rustup set auto-self-update disable"


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` fact read.

    ``major`` arrives as ``"22.04"``-style text; only the leading integer decides
    the route, and an unreadable value returns ``0`` so the host takes the
    static download, which works on every release.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def install_rustup_apt(host: Host) -> Generator[OperationRequest]:
    """Install the rustup toolchain manager with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install rustup``.
    """
    yield op(
        apt.packages,
        name="Install rustup",
        packages=UBUNTU_RUSTUP_PACKAGES,
        sudo=True,
    )


def install_rustup_apk(host: Host) -> Generator[OperationRequest]:
    """Install the rustup toolchain manager with ``apk.packages``.

    The Alpine half of the package step; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``, so a host with the apk plans no change. The request
    is flagged ``doas=True`` rather than ``sudo=True``: the Alpine host has no
    ``sudo``, and the driver runs the passwordless ``doas -n apk add rustup``
    that its ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install rustup",
        packages=ALPINE_RUSTUP_PACKAGES,
        doas=True,
    )


async def _run_shell(
    entries: list[dict[str, Any]],
    command: str,
    *,
    sudo: bool = False,
    doas: bool = False,
) -> None:
    """Fan one ``Shell`` command out over ``entries`` and check its exit status.

    The three non-operation steps share this shape. ``gather_action``
    re-connects (each deploy closed its hosts) and closes them again when it
    finishes, so fresh ``Host`` objects are built here. An action's exit status
    is data, so a non-zero result is raised as a ``CommandError`` naming the
    host and the command as sent; an unreachable host or a rejected escalation
    still raises ``HostConnectionError`` / ``PrivilegeError`` from the fan-out
    itself. Left unflagged, the command runs as the connecting user.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=sudo, doas=doas)
    prefix = "sudo " if sudo else "doas " if doas else ""
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"{prefix}{command}",
                result["exit_status"],
                result["stderr"],
            )


async def _provision_ubuntu(entries: list[dict[str, Any]]) -> None:
    """Ubuntu: the ``rustup`` deb where the archive carries it, else the download.

    ``LinuxDistribution`` is gathered over the entries first -- the same
    control-side snapshot the cargo provisioner uses, with the hosts closed in a
    ``finally`` -- and the major read against :data:`UBUNTU_RUSTUP_DEB_MAJOR`
    splits them: the deb-carrying group installs ``rustup`` through apt, the
    older group takes the RedHat route's static download. Both ends of the
    family still need the unprivileged self-update setting, so it fans out over
    every entry once either route has placed the binary.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        distributions = await gather_fact(hosts, LinuxDistribution)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    modern = [
        entry
        for entry in entries
        if _ubuntu_major(distributions[entry["host"]]) >= UBUNTU_RUSTUP_DEB_MAJOR
    ]
    legacy = [
        entry
        for entry in entries
        if _ubuntu_major(distributions[entry["host"]]) < UBUNTU_RUSTUP_DEB_MAJOR
    ]
    if modern:
        await run(modern, install_rustup_apt)
    if legacy:
        await _run_shell(legacy, RUSTUP_DOWNLOAD_COMMAND, sudo=True)
    await _run_shell(entries, SELF_UPDATE_COMMAND)


async def _provision_redhat(entries: list[dict[str, Any]]) -> None:
    """RedHat: the upstream installer into ``/usr/local/bin``, then the setting."""
    await _run_shell(entries, RUSTUP_DOWNLOAD_COMMAND, sudo=True)
    await _run_shell(entries, SELF_UPDATE_COMMAND)


async def _provision_alpine(entries: list[dict[str, Any]]) -> None:
    """Alpine: the ``rustup`` apk, then the ``rustup-init`` symlink."""
    await run(entries, install_rustup_apk)
    await _run_shell(entries, RUSTUP_LINK_COMMAND, doas=True)


# Each inventory family's provisioning step -- its package (if any), its
# bring-up shell command and its escalator -- as one awaitable sequence.
PROVISIONERS: dict[str, Callable[[list[dict[str, Any]]], Coroutine[Any, Any, None]]] = {
    "Ubuntu": _provision_ubuntu,
    "RedHat": _provision_redhat,
    "Alpine": _provision_alpine,
}


async def provision_rustup(inventory: list[dict[str, Any]]) -> None:
    """Install the rustup toolchain manager on every host of the three families.

    The shared prerequisite the rustup examples await before their own logic. One
    step per family, driven by :data:`PROVISIONERS`: the inventory is grouped by
    ``family`` first, so no host is contacted by a package manager it does not
    have, and an entry of an unknown family is left alone entirely. Ubuntu is
    additionally split by its gathered release, the deb route from
    :data:`UBUNTU_RUSTUP_DEB_MAJOR` up and the static download below it.
    Returns
    nothing and prints nothing -- it is a pure helper; the caller (an example's
    ``main`` or this module's) owns the output.

    Each step's ``run`` drives its deploy to completion over the real SSH
    transport and closes the hosts it opened, and each ``Shell`` step runs only
    after the deploy barrier before it -- an action cannot run inside a deploy,
    because prepare must never send. An unreachable host or a rejected
    escalation raises ``HostConnectionError`` / ``PrivilegeError``; a failed
    install, download or ``rustup set`` raises ``CommandError`` naming the host
    and the command. With no host of a family in the inventory that family's
    step is skipped.
    """
    for family, step in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await step(entries)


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
        print(f"== Provisioning rustup on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_rustup(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== rustup ready (rustup toolchain list runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
