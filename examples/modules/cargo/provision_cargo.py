# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the cargo toolchain on the demo hosts before the cargo examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for ``cargo_packages.py``, ``cargo_cache_clean.py`` and
``cargo_cargo_packages.py``: the reemote ``cargo`` module installs and reads the
globally installed crates through the ``cargo`` client and deliberately does not
install it. Unlike the go module's self-guarded command -- where a missing ``go``
reads as an empty ``[]`` -- the fact command here is bare, so on a host without
cargo it exits 127 and the gather raises ``CommandNotFoundError``. The module
reports a missing toolchain as an error on purpose; this helper makes the error
go away by installing the toolchain, so the examples demonstrate the real
``cargo install --list`` listing path (and any crates already installed). It
provisions on every host family the shared inventory holds, because every
sibling example runs on all three of them.

Provisioning is the reemote equivalent of these shell commands::

    sudo apt-get install -y rustup gcc            # Ubuntu
    rustup set auto-self-update disable           # Ubuntu
    rustup default stable                         # Ubuntu
    sudo dnf -y install cargo gcc                 # RedHat
    doas apk add cargo gcc musl-dev               # Alpine

The package step is a real operation: each family's deploy yields its own
``*.packages`` request (``packages`` set to that family's name above, elevated),
driven by ``run`` over the default ``Host.from_inventory`` factory, so it
installs over the real SSH transport and is idempotent on that manager's
installed-packages fact -- a host that already has the package plans no change
and sends nothing. Enterprise Linux and Alpine both ship a plain ``cargo`` RPM
and apk which owns ``/usr/bin/cargo`` and pulls the ``rust`` compiler with it,
so one name gives ``cargo install`` its client and its toolchain. Ubuntu is the
odd one out: its ``cargo`` deb declares ``Conflicts: rustup``, and ``rustup`` is
what the rustup examples install (and what this example's own family needs), so
the Ubuntu half installs the ``rustup`` deb instead -- the package that owns
``/usr/bin/cargo`` as a *proxy* into a downloaded toolchain.

That proxy is why Ubuntu gets two unprivileged follow-up steps. A freshly
installed ``rustup`` has downloaded no toolchain, so ``cargo`` on the deb's shim
has nothing to run and fails; ``rustup default stable`` fetches and selects one,
and the ``if rustup default ...; then exit 0; fi`` test in front of it makes the
whole step a no-op on the host that already carries a toolchain. The
``rustup set auto-self-update disable`` step runs before it for the same reason
as in the sibling ``provision_rustup.py``: rustup's own build self-updates after
installing a toolchain unless told otherwise, and that self-update refuses with
``error: rustup is not installed at '~/.cargo'`` and exit 1 when the connecting
user's cargo home holds no ``bin/rustup`` -- which is the normal state for a
distro-packaged rustup. The two shell steps are unprivileged because both write
the *connecting user's* ``~/.rustup`` and ``~/.cargo`` trees, the same trees the
facts read and ``cargo install`` later writes; elevating them would provision
root's toolchain instead. ``cargo`` compiles every crate from source and links the
result through the system C toolchain, so each family's package list above carries
a compiler too -- ``gcc`` on the glibc families, ``gcc`` plus ``musl-dev`` for the
headers the linker needs on Alpine. The demo hosts happen to already ship one, but
a fresh minimal machine does not, and a ``cargo install`` without a linker dies in
its first ``rustc`` invocation rather than in this helper.

The three family steps carry no ``when`` guard: the family is selected *before*
the step runs, because each one needs its own package manager, its own package
name and (for Ubuntu) steps the other two do not. ``provision_cargo`` groups the
inventory by ``family`` and drives only the matching step, so a host is contacted
exactly once and by the tools that exist on it, and an entry of an unknown family
is left alone entirely.

The module is importable (``from provision_cargo import provision_cargo``) and
also runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/cargo/provision_cargo.py

The basename is deliberately ``provision_cargo.py`` rather than ``install.py``
or ``provision.py``: the flatpak, gem, lxd, go, rustup and server example
directories already own those module names, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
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

# The Ubuntu deb behind ``cargo`` on that family: the ``cargo`` client is the
# ``rustup`` deb's ``/usr/bin/cargo`` proxy, because Ubuntu's own ``cargo`` deb
# declares ``Conflicts: rustup`` and the two cannot coexist (see the module
# docstring). ``gcc`` rides along: it is the linker ``cargo install`` shells out to
# when it builds a crate. A module-level tuple, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
UBUNTU_CARGO_PACKAGES = ("rustup", "gcc")

# The Enterprise Linux RPM that owns ``/usr/bin/cargo`` and depends on ``rust``,
# plus the ``gcc`` RPM the crate builds link through.
REDHAT_CARGO_PACKAGES = ("cargo", "gcc")

# The Alpine apks of the same two jobs: ``cargo`` owns ``/usr/bin/cargo`` and
# brings the compiler with it, ``gcc`` provides ``/usr/bin/cc`` and ``musl-dev``
# the C headers that link a musl binary.
ALPINE_CARGO_PACKAGES = ("cargo", "gcc", "musl-dev")

# Turns rustup's post-install self-update off for the connecting user, so the
# toolchain step below exits 0 on a distro-packaged rustup (see the module
# docstring). Unprivileged: it writes ``~/.rustup/settings.toml``.
SELF_UPDATE_COMMAND = "rustup set auto-self-update disable"

# Gives the ``rustup`` deb's ``/usr/bin/cargo`` proxy a toolchain to run.
# ``rustup default`` with no argument answers the current default and exits 0
# when one exists, so the ``if`` test makes a re-run a no-op; where none exists
# the same command installs and selects ``stable``. Unprivileged like the
# setting above: a toolchain lives in the login user's ``~/.rustup``.
DEFAULT_TOOLCHAIN_COMMAND = (
    "sh -c 'if rustup default >/dev/null 2>&1; then exit 0; fi; rustup default stable'"
)


def install_cargo_apt(host: Host) -> Generator[OperationRequest]:
    """Install the deb whose ``/usr/bin/cargo`` proxy the examples run.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact: a host that already has the deb plans no change.
    Installing writes system state, so the request is flagged ``sudo=True`` and
    the driver elevates the rendered ``apt-get -y ... install rustup gcc``.
    """
    yield op(
        apt.packages,
        name="Install rustup",
        packages=UBUNTU_CARGO_PACKAGES,
        sudo=True,
    )


def install_cargo_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the cargo client with ``dnf.packages``.

    The RedHat half of the same step: ``dnf.packages`` is idempotent on the
    installed-packages fact, and the ``cargo`` RPM resolves from AppStream on
    Enterprise Linux, pulling ``rust`` (and therefore a usable toolchain) with
    it. The transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install cargo",
        packages=REDHAT_CARGO_PACKAGES,
        sudo=True,
    )


def install_cargo_apk(host: Host) -> Generator[OperationRequest]:
    """Install the cargo client with ``apk.packages``.

    Alpine's half of the step asks for ``cargo``, the apk that owns
    ``/usr/bin/cargo`` and depends on ``rust``; ``apk.packages`` is idempotent on
    ``ApkInstalledPackages``. The request is flagged ``doas=True`` rather than
    ``sudo=True``: the Alpine host has no ``sudo``, and the driver runs the
    passwordless ``doas -n apk add cargo gcc musl-dev`` that its
    ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install cargo",
        packages=ALPINE_CARGO_PACKAGES,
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

    The two unprivileged Ubuntu steps share this shape with the sibling
    ``provision_rustup.py``. ``gather_action`` re-connects (each deploy closed
    its hosts) and closes them again when it finishes, so fresh ``Host`` objects
    are built here. An action's exit status is data, so a non-zero result is
    raised as a ``CommandError`` naming the host and the command as sent; an
    unreachable host or a rejected escalation still raises
    ``HostConnectionError`` / ``PrivilegeError`` from the fan-out itself. Left
    unflagged, as both steps below are, the command runs as the connecting user.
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
    """Ubuntu: the ``rustup`` deb, the self-update setting, then a toolchain."""
    await run(entries, install_cargo_apt)
    await _run_shell(entries, SELF_UPDATE_COMMAND)
    await _run_shell(entries, DEFAULT_TOOLCHAIN_COMMAND)


async def _provision_redhat(entries: list[dict[str, Any]]) -> None:
    """RedHat: the ``cargo`` RPM, whose dependency on ``rust`` is the toolchain."""
    await run(entries, install_cargo_dnf)


async def _provision_alpine(entries: list[dict[str, Any]]) -> None:
    """Alpine: the ``cargo`` apk, which likewise brings ``rust`` with it."""
    await run(entries, install_cargo_apk)


# Each inventory family's provisioning step -- its package manager, the package
# that provides ``cargo`` through it and any bring-up the name alone needs -- as
# one awaitable sequence.
PROVISIONERS: dict[str, Callable[[list[dict[str, Any]]], Coroutine[Any, Any, None]]] = {
    "Ubuntu": _provision_ubuntu,
    "RedHat": _provision_redhat,
    "Alpine": _provision_alpine,
}


async def provision_cargo(inventory: list[dict[str, Any]]) -> None:
    """Install the cargo toolchain on every host of the three supported families.

    The shared prerequisite the cargo examples await before their own logic. One
    step per family, driven by :data:`PROVISIONERS`: the inventory is grouped by
    ``family`` first, so no host is contacted by a package manager it does not
    have, and an entry of an unknown family is left alone entirely. Returns
    nothing and prints nothing -- it is a pure helper; the caller (an example's
    ``main`` or this module's) owns the output.

    Each step's ``run`` drives its deploy to completion over the real SSH
    transport and closes the hosts it opened, and each ``Shell`` step runs only
    after the deploy barrier before it -- an action cannot run inside a deploy,
    because prepare must never send. An unreachable host or a rejected escalation
    raises ``HostConnectionError`` / ``PrivilegeError``; a failed install or
    ``rustup`` step raises ``CommandError`` naming the host and the command. With
    no host of a family in the inventory that family's step is skipped.

    ``cargo_cargo_config.py`` deliberately does *not* await this helper: its fact
    chain only tests and cats two files, so no host can answer 127 there and
    nothing needs installing for the read to be honest.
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
        print(f"== Provisioning cargo on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to provision =="
        )
        return

    try:
        await provision_cargo(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== cargo ready (cargo install --list runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
