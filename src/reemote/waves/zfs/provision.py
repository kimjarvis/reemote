# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision OpenZFS and a ``tank`` pool on supported Linux families.

This is the wave form of ``examples/modules/zfs/provision_zfs.py``. The wave
reads its per-host ``present`` flag from the resolved :class:`ZfsProvisionVars`
role variables, then yields the family's package requests and the elevated
``Shell`` steps that add the RedHat repository, probe kernel support, load the
module and bring up the loopback-backed ``tank`` pool.

On RedHat the repository step runs first because OpenZFS is not in EPEL or the
base repositories; a read-only capability probe then asks whether the
repository's ``kmod-zfs`` matches the running kernel before any package is
installed. A non-zero probe exit is the skip verdict, not an error: the host
returns before its package request and reports the probe outcome.

Deprovisioning reverses the steps in dependency order: one guarded elevated
shell tears down the pool and its storage and attempts the non-fatal module
unload (reporting ``MODULE HELD`` when the kernel keeps it), then the family's
packages are removed. Every teardown half tolerates a host where provisioning
never ran or a reboot dissolved the state.

Target families are ``Ubuntu`` and ``RedHat``. Alpine is deliberately absent:
the demo kernel ships no OpenZFS module. A host outside the supported families
returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apt, dnf
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the zfs examples cover; Alpine is deliberately absent because its
#: demo kernel ships no OpenZFS module.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The RedHat package that installs the OpenZFS userland and the stock-kernel
#: kmod selected by the repository step.
REDHAT_ZFS_PACKAGES = ("zfs",)

#: The Ubuntu package -- the OpenZFS userland; the kernel module ships with the
#: generic kernel (or openzfs-zfs-dkms) on a stock Ubuntu install.
UBUNTU_ZFS_PACKAGES = ("zfsutils-linux",)

#: The release RPM the repository step installed by URL, and the EPEL release
#: it ran first: both are named so the removal transaction erases their
#: repository files along with the packages.
REDHAT_REMOVED_PACKAGES = (*REDHAT_ZFS_PACKAGES, "zfs-release", "epel-release")

#: Add the zfsonlinux repository and switch it to the kABI-tracking kmod build.
#: The release RPM's URL embeds the host's own ``%{dist}`` macro, so the whole
#: step runs as an elevated ``sh -c`` on the host. Self-guarding so a host with
#: ``zfs-release`` already installed sends only the idempotent repo flips.
REDHAT_REPO_COMMAND = (
    "sh -c 'set -e; "
    "dnf -y install epel-release; "
    "rpm -q zfs-release >/dev/null 2>&1 || dnf -y install "
    '"https://zfsonlinux.org/epel/zfs-release-3-0$(rpm --eval %{dist}).noarch.rpm"; '
    "dnf -y config-manager --set-disabled zfs; "
    "dnf -y config-manager --set-enabled zfs-kmod'"
)

#: Ask the host whether its running kernel can load the module the repository
#: offers, before anything is installed. Read-only: a host that already loads
#: ``zfs`` answers immediately, and otherwise the probe intersects the
#: ``kernel(<symbol>) = <crc>`` requires of the repository's ``kmod-zfs`` with
#: the provides of the installed ``kernel-core`` for the running release. A
#: mismatching host exits non-zero with a one-line reason on stdout.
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

#: Load the module (a no-op once it is up) and create the loopback pool the
#: examples address as ``tank/...``. Both self-guard on current state so a rerun
#: sends no mutation.
MODPROBE_COMMAND = "sh -c 'modprobe zfs'"
POOL_IMAGE = "/var/tmp/reemote-zfs.img"
POOL_COMMAND = (
    f"sh -c 'set -e; zpool list tank >/dev/null 2>&1 && exit 0; "
    f"[ -s {POOL_IMAGE} ] || truncate -s 256M {POOL_IMAGE}; "
    f"LOOP=$(losetup -f --show {POOL_IMAGE}); zpool create -f tank $LOOP'"
)

#: The pool-side reversal as one guarded action: destroy the online pool,
#: release the storage the sweep allocated, then try the module unload. Only
#: the unload is allowed to fail -- it reports itself as ``MODULE HELD``.
POOL_TEARDOWN_COMMAND = (
    "sh -c 'set -e; "
    "if command -v zpool >/dev/null 2>&1 && zpool list tank >/dev/null 2>&1; "
    "then zpool destroy -f tank; fi; "
    f'for L in $(losetup -j {POOL_IMAGE} | cut -d: -f1); do losetup -d "$L"; done; '
    f"if [ -f {POOL_IMAGE} ]; then rm -f {POOL_IMAGE}; fi; "
    "if grep -qw zfs /proc/modules; then modprobe -r zfs || "
    'echo "MODULE HELD refcnt=$(cat /sys/module/zfs/refcnt 2>/dev/null)"; fi\''
)

#: What the guarded pool teardown prints for a host whose module the kernel
#: would not release.
HELD_MARKER = "MODULE HELD"

#: Label of the RedHat capability-probe barrier in the wave report.
CAPABILITY_PROBE_NAME = "Probe kernel ZFS module support"

#: Label of the pool teardown barrier in the wave report.
POOL_TEARDOWN_NAME = "Tear down the tank pool and storage"

#: Stand-in reason for a blocked host that printed none.
BLOCKED_REASON = "no zfs-kmod build matches the running kernel"

#: The per-family capability probes, run after the repository step and before
#: the install: a host whose answer is "no" is skipped rather than given a
#: module it cannot load. Ubuntu has none.
CAPABILITY_PROBES: dict[str, str] = {"RedHat": REDHAT_CAPABILITY_COMMAND}


class ZfsProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["zfs.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether OpenZFS should be installed with its module and the ``tank``
    #: pool (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[ZfsProvisionVars]) -> Deploy:
    """Install or remove OpenZFS on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`ZfsProvisionVars` per
            host (``resolve_vars(ZfsProvisionVars, "zfs.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            if family == "RedHat":
                # The package does not exist in the base repos: add the
                # zfsonlinux repository and select the prebuilt kmod build
                # before its resolver is asked for anything.
                result = yield act(
                    Shell,
                    command=REDHAT_REPO_COMMAND,
                    name="Add the zfsonlinux repository",
                    sudo=True,
                )
                _check(host, REDHAT_REPO_COMMAND, result)
                # A kernel the repository has no matching kmod build for would
                # take the package happily and fail only when the module loads,
                # so it is asked before anything is installed. A non-zero exit
                # is the skip verdict, not an error.
                probe = yield act(
                    Shell,
                    command=CAPABILITY_PROBES[family],
                    name=CAPABILITY_PROBE_NAME,
                    sudo=True,
                )
                if probe["exit_status"] != 0:
                    return
                yield op(
                    dnf.packages,
                    name="Install zfs",
                    packages=REDHAT_ZFS_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apt.packages,
                    name="Install zfsutils-linux",
                    packages=UBUNTU_ZFS_PACKAGES,
                    sudo=True,
                )

            result = yield act(
                Shell,
                command=MODPROBE_COMMAND,
                name="Load the zfs kernel module",
                sudo=True,
            )
            _check(host, MODPROBE_COMMAND, result)
            result = yield act(
                Shell,
                command=POOL_COMMAND,
                name="Create the tank ZFS pool",
                sudo=True,
            )
            _check(host, POOL_COMMAND, result)
            return

        # Deprovision: tear down the pool and storage while the tools still
        # exist, then remove the family's packages.
        result = yield act(
            Shell,
            command=POOL_TEARDOWN_COMMAND,
            name=POOL_TEARDOWN_NAME,
            sudo=True,
        )
        _check(host, POOL_TEARDOWN_COMMAND, result)
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove zfsutils-linux",
                packages=UBUNTU_ZFS_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove zfs, zfs-release and epel-release",
                packages=REDHAT_REMOVED_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["ZfsProvisionVars", "provision"]
