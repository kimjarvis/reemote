# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision OpenZFS and a ``tank`` pool on the Ubuntu and RedHat demo hosts before the zfs examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script under ``examples/modules/zfs/``: the reemote
``zfs`` namespace drives the ``zfs``/``zpool`` command line against a pool that
already exists and deliberately neither installs OpenZFS nor creates a pool, and
no demo host is handed over with either. On the AlmaLinux 10 host a bare
``zfs get -H all`` exits 127 -- there is no ``zfs`` binary, no ``zfs`` kernel
module loaded, and no pool named ``tank`` for the examples to make datasets
under. This module installs the tools, loads the module and brings up a
throwaway pool first, so the fact reads and operations the examples send have
something to talk to.

Provisioning is the reemote equivalent of these shell commands (OpenZFS is not
in EPEL or the Alma base repos -- it ships in the project's own repository)::

    sudo dnf -y install epel-release                                  # RedHat
    sudo dnf -y install "https://zfsonlinux.org/epel/zfs-release-3-0$(rpm --eval %{dist}).noarch.rpm"
    sudo dnf -y config-manager --set-disabled zfs                     # the default is DKMS
    sudo dnf -y config-manager --set-enabled  zfs-kmod                # use the stock-kernel kmod
    sudo dnf -y install zfs                                          # RedHat
    sudo apt-get install -y zfsutils-linux                           # Ubuntu
    sudo modprobe zfs                                               # both
    zpool list tank >/dev/null || { truncate -s 256M /var/tmp/reemote-zfs.img; \
        sudo zpool create -f tank "$(sudo losetup -f --show /var/tmp/reemote-zfs.img)"; }

The package installs are real operations: each family's deploy yields its
manager's request (``apt.packages`` / ``dnf.packages`` for ``zfs`` /
``zfsutils-linux``, ``sudo=True``) through ``run`` over the default
``Host.from_inventory`` factory, so they install over the real SSH transport and
are idempotent on that manager's installed-packages fact -- a host that already
has them plans no change and sends nothing.

Everything with no operation counterpart rides an elevated ``Shell`` *action*
through ``gather_action`` (actions act immediately and cannot run inside a
deploy, so the helper awaits each install barrier and re-opens the hosts before
fanning the shell steps out). The repository add-and-select step
(:data:`REDHAT_REPO_COMMAND`) installs the ``zfs-release`` RPM from the
``zfsonlinux.org`` tree -- its URL embeds ``$(rpm --eval %{dist})`` so it is
evaluated *on the host*, which is why it cannot be built control-side -- and
flips the repo set from the DKMS default to the kABI-tracking ``zfs-kmod``
repository (the OpenZFS project's recommendation for a stock kernel: it needs no
DKMS build against the running kernel). The step is self-guarding (a host with
``zfs-release`` already installed sends only the two idempotent
``config-manager`` lines).

A RedHat host that has the repository is then asked one read-only question before
any package is sent, because the prebuilt ``kmod-zfs`` it offers carries no
``kernel-core`` pin -- only ``kernel(<symbol>) = <crc>`` requires -- so the
resolver happily installs it on a kernel whose kABI differs and the mismatch only
surfaces when the module is loaded. :data:`REDHAT_CAPABILITY_COMMAND` compares the
symbols the repository's ``kmod-zfs`` needs against the ones
``kernel-core-$(uname -r)`` provides, and exits non-zero when they differ:
:func:`provision_zfs` then installs nothing on that host and hands the host back to
the caller as skipped, with the reason the host itself gave. The probe short-circuits
on a host that already loads ``zfs``, and writes no repository file and installs no
package; Ubuntu hosts are never probed, because their module ships with the generic
kernel rather than with ``zfsutils-linux`.

The module-load step (:data:`MODPROBE_COMMAND`) runs ``modprobe zfs`` -- a
no-op once the module is loaded and required before ``zpool create`` can talk to
it -- and the pool step (:data:`POOL_COMMAND`) creates a 256 MiB loopback-backed
pool named ``tank`` (the name every sibling example hard-codes as its dataset
prefix) only when one is not already present, so a rerun attaches nothing and
changes nothing. ``zpool create`` on a stateless host needs root, hence
``sudo=True`` on every action.

The ``"Alpine"`` family is deliberately absent from the tables. The demo Alpine
kernel ships no OpenZFS module and the examples guard themselves to Ubuntu and
RedHat (see :func:`is_supported`), so an Alpine host is contacted by neither the
installs nor the shell steps -- the family is capability-blocked for ZFS, which
is the reason for the guard rather than an environment caveat. RedHat is not
uniformly capable either: the two CentOS Stream 9 demo hosts run a kernel the
repository has no matching build for, so the probe answers for the host where the
family name cannot.

The module is importable (``from provision_zfs import drop_blocked,
provision_zfs``) and also runnable on its own to provision the hosts without
running an example::

    uv run python examples/modules/zfs/provision_zfs.py

The basename is deliberately ``provision_zfs`` rather than ``provision.py``: the
server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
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
    op,
    run,
    validate_inventory,
)

# The RedHat package that installs the OpenZFS userland and the stock-kernel
# kmod (selected by the repo step below). Module-level tuple so the request
# kwargs stay hashable and identical across the prepare and apply phases.
REDHAT_ZFS_PACKAGES = ("zfs",)

# The Ubuntu package -- the OpenZFS userland; the kernel module ships with the
# generic kernel (or openzfs-zfs-dkms) on a stock Ubuntu install.
UBUNTU_ZFS_PACKAGES = ("zfsutils-linux",)

# Add the zfsonlinux repository and switch it to the kBAI-tracking kmod build.
# The release RPM's URL embeds the host's own ``%{dist}`` macro (``.el9`` /
# ``.el10``), so the whole step is an elevated ``sh -c`` on the host rather than
# a control-side-built command. ``set -e`` surfaces any failure; the
# ``rpm -q`` guard makes the release-RPM download idempotent, and the two
# ``config-manager`` lines are harmless re-runs. Disabling the default ``zfs``
# (DKMS) repo and enabling ``zfs-kmod`` is what lets a stock altarch kernel take
# a prebuilt module instead of building one against the running kernel.
REDHAT_REPO_COMMAND = (
    "sh -c 'set -e; "
    "dnf -y install epel-release; "
    "rpm -q zfs-release >/dev/null 2>&1 || dnf -y install "
    '"https://zfsonlinux.org/epel/zfs-release-3-0$(rpm --eval %{dist}).noarch.rpm"; '
    "dnf -y config-manager --set-disabled zfs; "
    "dnf -y config-manager --set-enabled zfs-kmod'"
)

# Ask the host whether its running kernel can load the module the repository
# offers, before anything is installed (see the module docstring). Read-only: a
# host that already loads ``zfs`` answers immediately, and otherwise the probe
# intersects the ``kernel(<symbol>) = <crc>`` requires of the repository's
# ``kmod-zfs`` with the provides of the installed ``kernel-core`` for the running
# release -- the kABI check the package resolver itself does not make. A
# mismatching host is reported blocked with a one-line reason on stdout; the
# trailing ``kernel-devel`` query only says whether a DKMS build *would* be
# possible, which this example does not attempt, so it never rescues a host.
REDHAT_CAPABILITY_COMMAND = (
    "sh -c 'set +e; k=$(uname -r); "
    'modprobe zfs >/dev/null 2>&1 && { echo "the running kernel already loads the zfs module"; exit 0; }; '
    'need=$(mktemp); have=$(mktemp); '
    'dnf repoquery -q --disablerepo="*" --enablerepo=zfs-kmod --requires kmod-zfs 2>/dev/null '
    '| grep "^kernel(" | sort -u > "$need"; '
    'rpm -q --provides "kernel-core-$k" 2>/dev/null | grep "^kernel(" | sort -u > "$have"; '
    'if [ ! -s "$need" ]; then why="the zfs-kmod repository offers no kmod-zfs to inspect"; '
    'elif [ ! -s "$have" ]; then why="kernel-core-$k is not installed"; '
    'else m=$(comm -23 "$need" "$have" | grep -c .); '
    'if [ "$m" -eq 0 ]; then rm -f "$need" "$have"; echo "zfs-kmod matches kernel $k"; exit 0; fi; '
    'why="$m of $(grep -c . "$need") kmod-zfs kernel symbols are not provided by kernel $k"; '
    'fi; rm -f "$need" "$have"; '
    'if dnf repoquery -q "kernel-devel-$k" 2>/dev/null | grep -q .; '
    'then echo "$why (a matching kernel-devel exists, but this example installs the prebuilt kmod only)"; '
    'else echo "$why, and no matching kernel-devel exists"; '
    "fi; exit 1'"
)

# Load the module (a no-op once it is up) and create the loopback pool the
# examples address as ``tank/...``. Both self-guard on current state so a rerun
# sends no mutation.
MODPROBE_COMMAND = "sh -c 'modprobe zfs'"
POOL_IMAGE = "/var/tmp/reemote-zfs.img"
POOL_COMMAND = (
    f"sh -c 'set -e; zpool list tank >/dev/null 2>&1 && exit 0; "
    f"[ -s {POOL_IMAGE} ] || truncate -s 256M {POOL_IMAGE}; "
    f"LOOP=$(losetup -f --show {POOL_IMAGE}); zpool create -f tank $LOOP'"
)


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision and the determinism guard holds.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``. Enterprise Linux is the family that
    needs the zfsonlinux repository step before its package resolves.
    """
    return host.family == "RedHat"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host can run OpenZFS, i.e. is Ubuntu or RedHat.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. The Alpine demo host
    fails it -- its kernel ships no ZFS module -- which is what keeps a pool out
    of the host the examples skip.
    """
    return is_ubuntu(host) or is_redhat(host)


def install_zfs_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``zfsutils-linux`` with ``apt.packages``.

    Branch-free, so the request sequence is identical in both phases.
    ``apt.packages`` is idempotent on the ``AptPackages`` fact: a host that
    already has the deb plans no change and sends nothing. Installing writes the
    root-owned dpkg database, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install zfsutils-linux",
        packages=UBUNTU_ZFS_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )


def install_zfs_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the ``zfs`` package with ``dnf.packages``.

    The RedHat half of the same step. Reached only after :func:`provision_zfs`
    has run :data:`REDHAT_REPO_COMMAND` (the package does not exist in the base
    repos). ``dnf.packages`` is idempotent on the installed-packages fact, and
    the transaction writes the root-owned rpm database, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install zfs",
        packages=REDHAT_ZFS_PACKAGES,
        sudo=True,
        when=is_redhat,
    )


# Each inventory family's install deploy. ``"Alpine"`` has no entry: the zfs
# examples skip that family, so no package is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_zfs_apt,
    "RedHat": install_zfs_dnf,
}

# The per-family shell steps that run *before* the package install, because the
# package does not resolve until the repository exists. Ubuntu has none -- its
# package is already in an enabled component.
REPO_STEPS: dict[str, str] = {"RedHat": REDHAT_REPO_COMMAND}

# The per-family capability probes, run after the repository step and before the
# install: a host whose answer is "no" is skipped rather than given a module it
# cannot load. Ubuntu has none, so its hosts are installed unconditionally.
CAPABILITY_PROBES: dict[str, str] = {"RedHat": REDHAT_CAPABILITY_COMMAND}

# Stand-in reason for a blocked host that printed none: the exit status is the
# verdict, the text is only ever the detail.
BLOCKED_REASON = "no zfs-kmod build matches the running kernel"

# The shared post-install steps, in order: load the module, then create the pool
# the examples address. Both are gated on :func:`is_supported` by construction
# (the helper only fans them out to Ubuntu/RedHat entries).
POST_STEPS: tuple[str, ...] = (MODPROBE_COMMAND, POOL_COMMAND)


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the elevated command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )


async def _check_capability(
    entries: list[dict[str, Any]], command: str
) -> dict[str, str]:
    """Fan ``command`` out over ``entries`` and return the hosts that answered no.

    The counterpart of :func:`_run_shell` for a question rather than a
    mutation: a non-zero exit is the expected answer here, so nothing is raised
    for it. The exit status is the verdict and the probe's last stdout line is
    the reason, which is what the caller prints; an empty stdout falls back to
    :data:`BLOCKED_REASON`. Connection and privilege failures still raise, as
    they do for every ``gather_action``.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command, sudo=True)
    blocked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [line.strip() for line in result["stdout"].splitlines() if line.strip()]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


async def provision_zfs(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Install OpenZFS, load its module and create a ``tank`` pool on Ubuntu/RedHat.

    The shared prerequisite every zfs example awaits before its own logic. For
    each family present in the inventory it first runs the family's repository
    step (:data:`REPO_STEPS`, only RedHat has one), then the family's capability
    probe (:data:`CAPABILITY_PROBES`, again RedHat only) and only then the
    install deploy from :data:`PROVISIONERS`, so a host whose kernel cannot load
    the repository's module is never sent a package. Once any host is
    provisioned it fans the shared :data:`POST_STEPS` (``modprobe zfs``, then a
    self-guarded ``zpool create``) out over those hosts. The inventory is grouped
    by ``family`` so no host is contacted by a package manager it does not have,
    and an entry of an unknown family -- the Alpine host -- is left alone
    entirely.

    Returns a mapping of every RedHat host it skipped to the reason the host's own
    probe gave -- empty when nothing was blocked. Pass it straight to
    :func:`drop_blocked`, which prints the skip lines and hands back the entries
    the example may drive. Provisioning itself prints nothing; the caller owns the
    output.

    Await this *before* the example runs its own deploy: the whole point is to
    make ``zfs``/``zpool`` exist and a ``tank`` pool importable. An unreachable
    host or a rejected sudo credential raises ``HostConnectionError`` /
    ``PrivilegeError``; a failed install or a non-zero shell step raises
    ``CommandError`` naming the host and the command -- a failed *capability probe*
    raises nothing, it is a skip.
    """
    installed: list[dict[str, Any]] = []
    blocked: dict[str, str] = {}
    for family, deploy in PROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if not entries:
            continue
        # 0. The repository a family needs before its package resolves (RedHat
        #    only); idempotent, so a host with zfs-release sends the config-
        #    manager lines and little else.
        step = REPO_STEPS.get(family)
        if step:
            await _run_shell(entries, step)
        # 1. The capability probe: a host that cannot load the module the
        #    repository offers is set aside here, before any package is sent.
        probe = CAPABILITY_PROBES.get(family)
        if probe:
            answer = await _check_capability(entries, probe)
            blocked.update(answer)
            entries = [entry for entry in entries if entry["host"] not in answer]
            if not entries:
                continue
        # 2. The package install through that family's manager.
        await run(entries, deploy)
        installed.extend(entries)

    # 3. The shared tail: load the module, then create the pool. Only on hosts
    #    the installs actually ran on (Ubuntu or a capable RedHat host).
    if installed:
        for command in POST_STEPS:
            await _run_shell(installed, command)
    return blocked


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Return the entries an example may drive, naming each skipped host and why.

    ``blocked`` is what :func:`provision_zfs` returned. Each blocked host in
    ``inventory`` gets its own ``== Skipped (host): reason ==`` line -- the driver-
    side skip the family guard :func:`is_supported` already produces, for a
    capability the family name cannot speak for -- and the survivors keep their
    inventory order. An empty ``blocked`` prints nothing and copies the inventory
    through.
    """
    if not blocked:
        return list(inventory)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")
    return [entry for entry in inventory if entry["host"] not in blocked]


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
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
        print(f"== Provisioning OpenZFS on the {family} hosts: {', '.join(hosts)} ==")
    if not provisioned:
        print(
            "\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to provision =="
        )
        return

    try:
        blocked = await provision_zfs(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if blocked:
        # Name the hosts the capability probe set aside, in the same lines the
        # sibling examples print (see :func:`drop_blocked`).
        drop_blocked(inventory, blocked)

    print("== zfs ready (zpool list shows a 'tank' pool; zfs get runs) ==")


if __name__ == "__main__":
    asyncio.run(main())
