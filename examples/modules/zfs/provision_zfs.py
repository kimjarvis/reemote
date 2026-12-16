# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision OpenZFS and a ``tank`` pool on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``zfs`` namespace drives the ``zfs``/``zpool`` command line against
a pool that already exists and deliberately neither installs OpenZFS nor
creates a pool, and no demo host is handed over with either. On the AlmaLinux
10 host a bare ``zfs get -H all`` exits 127 -- there is no ``zfs`` binary, no
``zfs`` kernel module loaded, and no pool named ``tank`` for the examples to
make datasets under. This script installs the tools (or removes them), loads the
module and brings up a throwaway pool first, so the fact reads and operations
the examples send have something to talk to.

The other example scripts in this directory assume OpenZFS is already present
on their hosts and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser`, :func:`blocked_hosts`,
:func:`drop_blocked` and :data:`SUPPORTED_FAMILIES` from here. Run this script
separately to provision the hosts before the examples, or deprovision them
afterwards. It owns only the supporting software and the shared pool; each
operation example undoes its own datasets, snapshots, clones and volumes.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions
OpenZFS, loads its module and creates the loopback-backed ``tank`` pool;
``--present False`` (``-p False``, also accepted as ``-p=False``) destroys the
pool and its storage, tries to unload the module and uninstalls the packages,
returning the hosts to their previous state.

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
:func:`provision_zfs` then installs nothing on that host and hands the host back as
skipped, with the reason the host itself gave. The same probe is exposed as
:func:`blocked_hosts` for the example scripts, which use it with
:func:`drop_blocked` to skip those hosts on every run rather than fail on a
missing binary. The probe short-circuits on a host that already loads ``zfs``,
and writes no repository file and installs no package; Ubuntu hosts are never
probed, because their module ships with the generic kernel rather than with
``zfsutils-linux``.

The module-load step (:data:`MODPROBE_COMMAND`) runs ``modprobe zfs`` -- a
no-op once the module is loaded and required before ``zpool create`` can talk to
it -- and the pool step (:data:`POOL_COMMAND`) creates a 256 MiB loopback-backed
pool named ``tank`` (the name every sibling example hard-codes as its dataset
prefix) only when one is not already present, so a rerun attaches nothing and
changes nothing. ``zpool create`` on a stateless host needs root, hence
``sudo=True`` on every action.

Deprovisioning walks those steps back in the opposite order::

    zpool destroy -f tank                     # only if the pool is online
    losetup -d <loop>; rm -f /var/tmp/reemote-zfs.img
    modprobe -r zfs || report held            # only if the module is loaded
    sudo apt-get purge -y zfsutils-linux                       # Ubuntu
    sudo dnf -y remove zfs zfs-release epel-release            # RedHat

Everything except the package removals rides one guarded elevated ``Shell``
action, because none of it has an operation counterpart -- and every half must
tolerate a host where provisioning never ran or a reboot already dissolved the
state. The pool itself is destroyed, not exported: ``zpool create`` is the
action being reversed, so leaving the pool metadata in the backing image would
not return the host below it. The destroy is guarded on ``zpool`` existing
*and* answering for ``tank`` (after a reboot the pool simply is not imported),
the loop detach on ``losetup -j`` rows for the backing image, the image delete on
the file existing, and the module unload on ``zfs`` appearing in
``/proc/modules`` (``modprobe -r`` of an unloaded module errors) -- a never-
provisioned host walks the guards and exits 0 having changed nothing.

The unload is deliberately the *last* step and the only non-fatal one, and that
ordering is the whole point. Under ``set -e`` a step that fails takes the rest of
the chain with it, and OpenZFS is entitled to fail ``modprobe -r`` on a host that
has nothing left to hold: destroy the last pool and the module can keep a baseline
reference for as long as its own ``z_taskq`` threads exist, which no wait drains
and no dependency the sweep created explains. Unloading first would therefore let
a benign refusal hide the two things the sweep really allocated -- the loop
attachment and its 256 MiB root-owned backing file. Releasing those first and
demoting the unload to *reported* is what keeps ``set -e`` useful for the
destructive half (an abandoned live pool is a genuine failure) without turning a
retained module into a leak: the action prints ``MODULE HELD refcnt=<n>`` and
:func:`deprovision_zfs` returns those hosts so ``main`` reports them, exiting 0.
A module the kernel would not release is not sweep state, and saying so is the
honest signal.

Then the packages, keyed by family like the installs they reverse: Ubuntu
purges ``zfsutils-linux``; RedHat removes the union of the ``zfs`` meta, the
``zfs-release`` RPM whose repository pointed at it (the transaction's erase
takes ``/etc/yum.repos.d/zfs.repo`` with it) and ``epel-release`` -- the
repository step installed that first, and every other directory that needs
EPEL installs it at its own boundary, so removing it here cannot strand a
later sweep. A fact-gated re-run after teardown plans nothing anywhere. A
RedHat host the capability probe set aside is walked all the same, because every
half above is guarded -- where nothing was installed the guards simply find
nothing to undo.

The ``"Alpine"`` family is deliberately absent from :data:`SUPPORTED_FAMILIES`.
The demo Alpine kernel ships no OpenZFS module and the examples guard themselves
to Ubuntu and RedHat (see :func:`is_supported`), so an Alpine host is contacted
by neither the installs nor the shell steps -- the family is capability-blocked
for ZFS, which is the reason for the guard rather than an environment caveat.
RedHat is not uniformly capable either: the two CentOS Stream 9 demo hosts run a
kernel the repository has no matching build for, so the probe answers for the
host where the family name cannot.

The module is both importable (``from provision_zfs import inventory_parser``)
and a standalone program. Pass the inventory file with ``--inventory`` (``-i``)
and the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/zfs/provision_zfs.py --inventory inventory.json --present True
    uv run python examples/modules/zfs/provision_zfs.py --inventory inventory.json --present False

The basename is deliberately ``provision_zfs`` rather than ``provision.py``: the
server example directory owns that module name, and the offline example harness
imports every example in one process, where a reused basename would resolve
``from ... import`` against the wrong directory's cached helper.
"""

import argparse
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

# Families the zfs examples cover; an inventory entry of any other family is
# left alone entirely. The Alpine demo kernel ships no OpenZFS module.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

# The RedHat package that installs the OpenZFS userland and the stock-kernel
# kmod (selected by the repo step below). Module-level tuple so the request
# kwargs stay hashable and identical across the prepare and apply phases.
REDHAT_ZFS_PACKAGES = ("zfs",)

# The Ubuntu package -- the OpenZFS userland; the kernel module ships with the
# generic kernel (or openzfs-zfs-dkms) on a stock Ubuntu install.
UBUNTU_ZFS_PACKAGES = ("zfsutils-linux",)

# The release RPM the repo step installed by URL, and the EPEL release it ran
# first: both are named so the removal transaction erases their repository
# files along with the packages (zfs writes neither into /etc/dnf/modules.d).
REDHAT_REMOVED_PACKAGES = (*REDHAT_ZFS_PACKAGES, "zfs-release", "epel-release")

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

# The pool-side reversal as one guarded action (see the module docstring):
# destroy the online pool, release the storage the sweep allocated, then try the
# module unload. ``set -e`` so a real failure surfaces instead of hiding behind
# the trailing guards; each half first tests that it applies, and only the
# unload is allowed to fail -- it reports itself as ``MODULE HELD`` instead.
POOL_TEARDOWN_COMMAND = (
    "sh -c 'set -e; "
    "if command -v zpool >/dev/null 2>&1 && zpool list tank >/dev/null 2>&1; "
    "then zpool destroy -f tank; fi; "
    f'for L in $(losetup -j {POOL_IMAGE} | cut -d: -f1); do losetup -d "$L"; done; '
    f"if [ -f {POOL_IMAGE} ]; then rm -f {POOL_IMAGE}; fi; "
    "if grep -qw zfs /proc/modules; then modprobe -r zfs || "
    'echo "MODULE HELD refcnt=$(cat /sys/module/zfs/refcnt 2>/dev/null)"; fi\''
)

# What the guarded pool teardown prints for a host whose module the kernel would
# not release, and what :func:`_held_hosts` looks for in its stdout.
HELD_MARKER = "MODULE HELD"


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
    """Build the parser shared by the zfs examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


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

    Reads only static inventory data inside a stable module-level function. The
    Alpine demo host fails it -- its kernel ships no ZFS module -- which is what
    keeps a pool out of the host the examples skip.
    """
    return host.family in SUPPORTED_FAMILIES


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


def remove_zfs_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the userland deb the install named."""
    yield op(
        apt.packages,
        name="Remove zfsutils-linux",
        packages=UBUNTU_ZFS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_zfs_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the meta, its release RPM and EPEL in one transaction."""
    yield op(
        dnf.packages,
        name="Remove zfs, zfs-release and epel-release",
        packages=REDHAT_REMOVED_PACKAGES,
        present=False,
        sudo=True,
    )


# Each inventory family's install and removal deploy. ``"Alpine"`` has no entry:
# the zfs examples skip that family, so no package is installed on it.
PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_zfs_apt,
    "RedHat": install_zfs_dnf,
}

# Family package teardowns mirroring PROVISIONERS' key set; the pool teardown
# runs across both families as one shell barrier before them.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_zfs_apt,
    "RedHat": remove_zfs_dnf,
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


async def _run_shell(
    entries: list[dict[str, Any]], command: str
) -> dict[str, dict]:
    """Fan one elevated ``Shell`` command out over ``entries``, check it, return it.

    ``gather_action`` re-connects (each deploy closed its hosts) and closes them
    again when it finishes, so fresh ``Host`` objects are built here and closed
    in a ``finally``. An action's exit status is data, so a non-zero result is
    raised as a ``CommandError`` naming the host and the elevated command. The
    raw per-host results come back because the pool teardown also reads what the
    command printed (the ``MODULE HELD`` line).
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"sudo {command}",
                result["exit_status"],
                result["stderr"],
            )
    return results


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
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=True)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    blocked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] == 0:
            continue
        lines = [line.strip() for line in result["stdout"].splitlines() if line.strip()]
        blocked[name] = lines[-1] if lines else BLOCKED_REASON
    return blocked


def _held_hosts(results: dict[str, dict]) -> dict[str, str]:
    """Map each host that refused the unload to the reference it reported.

    A host whose ``modprobe -r zfs`` printed :data:`HELD_MARKER` still has the
    module loaded -- with no pool, no dataset and no mount left, which is OpenZFS
    holding its own taskq reference rather than state this sweep allocated. That
    is reported, not failed: the value carries the refcount the action read so the
    banner can name it.
    """
    held: dict[str, str] = {}
    for name, result in results.items():
        for line in (result["stdout"] or "").splitlines():
            if line.startswith(HELD_MARKER):
                held[name] = line.removeprefix(HELD_MARKER).strip() or "refcnt unknown"
    return held


async def blocked_hosts(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Ask each supported host whether its kernel can load the module.

    The read-only capability probe :func:`provision_zfs` runs before installing
    anything, exposed for the example scripts: after provisioning they use it
    with :func:`drop_blocked` to skip hosts whose kernel cannot load the
    repository's prebuilt kmod -- the CentOS Stream 9 demo hosts -- rather than
    fail on a missing binary. It runs only the probe commands in
    :data:`CAPABILITY_PROBES`, writes no repository file and installs no
    package; Ubuntu hosts are never probed. Returns host name -> reason, empty
    when nothing is blocked.
    """
    blocked: dict[str, str] = {}
    for family, probe in CAPABILITY_PROBES.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            answer = await _check_capability(entries, probe)
            blocked.update(answer)
    return blocked


async def provision_zfs(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Install OpenZFS, load its module and create a ``tank`` pool on Ubuntu/RedHat.

    Called by this script's ``--present True`` branch. For each family present
    in the inventory it first runs the family's repository step
    (:data:`REPO_STEPS`, only RedHat has one), then the family's capability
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

    An unreachable host or a rejected sudo credential raises
    ``HostConnectionError`` / ``PrivilegeError``; a failed install or a non-zero
    shell step raises ``CommandError`` naming the host and the command -- a
    failed *capability probe* raises nothing, it is a skip.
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


async def deprovision_zfs(inventory: list[dict[str, Any]]) -> dict[str, str]:
    """Tear the ``tank`` pool and OpenZFS back down on Ubuntu and RedHat.

    Called by this script's ``--present False`` branch. The mirror of
    :func:`provision_zfs` in reverse: pool/storage first (those steps need the
    tools still installed), then each family's package removal. Same error
    contract as the provisioner; other families are never contacted. Returns the
    hosts whose module the kernel kept, so ``main`` can say so.
    """
    eligible = [
        entry for entry in inventory if entry.get("family") in DEPROVISIONERS
    ]
    if not eligible:
        return {}

    pool_results = await _run_shell(eligible, POOL_TEARDOWN_COMMAND)
    held = _held_hosts(pool_results)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)
    return held


def drop_blocked(
    inventory: list[dict[str, Any]], blocked: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Return the entries an example may drive, naming each skipped host and why.

    ``blocked`` is what :func:`blocked_hosts` (or :func:`provision_zfs`)
    returned. Each blocked host in ``inventory`` gets its own
    ``== Skipped (host): reason ==`` line -- the driver-side skip the family
    guard :func:`is_supported` already produces, for a capability the family
    name cannot speak for -- and the survivors keep their inventory order. An
    empty ``blocked`` prints nothing and copies the inventory through.
    """
    if not blocked:
        return list(inventory)
    for entry in inventory:
        name = entry["host"]
        if name in blocked:
            print(f"== Skipped ({name}): {blocked[name]} ==")
    return [entry for entry in inventory if entry["host"] not in blocked]


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether OpenZFS should be present (True) or absent (False)",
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
            "\n== No host in the 'Ubuntu' or 'RedHat' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} OpenZFS on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            blocked = await provision_zfs(inventory)
        else:
            held = await deprovision_zfs(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        if blocked:
            # Name the hosts the capability probe set aside, in the same lines
            # the sibling examples print (see :func:`drop_blocked`).
            drop_blocked(inventory, blocked)
        print("== zfs ready (zpool list shows a 'tank' pool; zfs get runs) ==")
    else:
        if held:
            detail = ", ".join(
                f"{name} ({refcnt})" for name, refcnt in sorted(held.items())
            )
            print(f"== Held (zfs module retained, no pools left): {detail} ==")
        print("== zfs removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
