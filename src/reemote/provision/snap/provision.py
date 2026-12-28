# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision snapd on supported Linux families.

This is the wave form of ``examples/modules/snap/provision_snap.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`SnapProvisionVars` role variables, gathers the installed DNF packages
on RedHat where the package route depends on them, then yields the ownership
markers, package requests and the elevated ``snap`` bring-up shell action.
Deprovisioning reads both provisioning markers first, removes only what the
marker files say this wave installed, and then cleans up the ``/snap``
symlink. ``run_waves`` applies each request before pulling the next, so the
marker lands before its package install and the package install lands before
the follow-up shell action.

Target families are ``Ubuntu`` and ``RedHat``. Ubuntu is the primary home of
Canonical's snap ecosystem and ships ``snapd`` in its base image, so the wave
deliberately provisions nothing there and never contacts a host of that
family; a stock Ubuntu image already carries the client, service and socket
and deprovisioning must not purge base-image software. Enterprise Linux
(RHEL, CentOS Stream, AlmaLinux) is supported via EPEL -- snapd is packaged
there rather than in the base repositories. Alpine Linux is not supported at
all: snapd requires systemd and glibc whereas Alpine uses OpenRC and musl, so
hosts in that family return before their first yield and are never contacted.
"""

from collections.abc import Generator, Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import dnf, files, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact
from reemote.utilities import epel_repo_configured

#: Families the snap examples cover; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: Families this wave actually provisions. Ubuntu ships snapd in its base
#: image (see the module docstring), so only RedHat has a provisioning route.
PROVISIONED_FAMILIES = ("RedHat",)

#: The EPEL repository-release package, enabled on Enterprise Linux before
#: ``snapd`` so the client resolves there on a bare EL9/EL10 host.
EPEL_PACKAGES = ("epel-release",)

#: The EPEL package that puts the ``snap`` client the snap module drives on
#: the PATH.
SNAPD_PACKAGES = ("snapd",)

#: The bring-up the snapd RPM leaves to the operator, in one elevated shell so
#: a single round-trip does both jobs and ``set -e`` reports the first failure.
#: The units ship disabled and ``/snap`` is not linked by the package; each
#: step is self-guarding, so a re-run changes nothing.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap'"
)

#: Marker files dropped when this wave installed a package itself, so
#: deprovisioning removes only what it added and preserves pre-existing EPEL or
#: snapd installations.
EPEL_STATE_PATH = "/var/lib/reemote-snap-epel"
EPEL_STATE_CONTENT = "epel-release is managed by provision_snap\n"
SNAPD_STATE_PATH = "/var/lib/reemote-snap-snapd"
SNAPD_STATE_CONTENT = "snapd is managed by provision_snap\n"

#: The bring-up's ``ln -s /var/lib/snapd/snap /snap`` side effect, guarded on
#: the symlink existing so a host that never ran it answers exit 0 having
#: changed nothing. ``rm`` (not ``rm -rf``): removing a link must never recurse
#: into the directory it points at.
SNAP_LINK_CLEANUP_COMMAND = "sh -c 'if [ -L /snap ]; then rm /snap; fi'"


class SnapProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["snap.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether snapd should be installed (``True``) or removed (``False``).
    present: bool = True


def epel_release_installed(package_names: Iterable[str]) -> bool:
    """Whether an installed package name identifies an EPEL release package.

    Standard RedHat hosts install ``epel-release``, while AlmaLinux 10 altarch
    preinstalls ``epel-release-almalinux-altarch`` (which provides the bare
    ``epel-release`` capability). Match the release-package prefix rather than
    the exact name so both forms count as EPEL.
    """
    return any(name.startswith("epel-release") for name in package_names)


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[SnapProvisionVars]) -> Deploy:
    """Install or remove snapd on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`SnapProvisionVars` per
            host (``resolve_vars(SnapProvisionVars, "snap.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return
        if family not in PROVISIONED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            packages = yield fact(
                dnf.DnfPackages,
                name="Read installed DNF packages",
            )
            installed = _installed_names(packages)
            repos = yield fact(
                dnf.DnfRepositories,
                name="Read configured DNF repositories",
            )
            epel_was_missing = not epel_repo_configured(repos)
            snapd_was_missing = "snapd" not in installed
            if epel_was_missing:
                yield op(
                    files.install,
                    name="Record ownership of the EPEL repository",
                    content=EPEL_STATE_CONTENT,
                    dest=EPEL_STATE_PATH,
                    mode="0644",
                    sudo=True,
                )
                yield op(
                    dnf.packages,
                    name="Install EPEL repository",
                    packages=EPEL_PACKAGES,
                    sudo=True,
                )
            if snapd_was_missing:
                yield op(
                    files.install,
                    name="Record ownership of the snapd package",
                    content=SNAPD_STATE_CONTENT,
                    dest=SNAPD_STATE_PATH,
                    mode="0644",
                    sudo=True,
                )
                yield op(
                    dnf.packages,
                    name="Install snapd",
                    packages=SNAPD_PACKAGES,
                    sudo=True,
                )
                result = yield act(
                    Shell,
                    command=SNAP_SETUP_COMMAND,
                    name="Enable and start snapd",
                    sudo=True,
                )
                _check(host, SNAP_SETUP_COMMAND, result)
            return

        epel_marker = yield fact(
            files.File,
            EPEL_STATE_PATH,
            name="Read the EPEL provisioning marker",
        )
        snapd_marker = yield fact(
            files.File,
            SNAPD_STATE_PATH,
            name="Read the snapd provisioning marker",
        )
        snapd_marked = isinstance(snapd_marker, dict)
        epel_marked = isinstance(epel_marker, dict)
        if snapd_marked:
            yield op(
                systemd.service,
                name="Stop and disable snapd.socket",
                service="snapd.socket",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                systemd.service,
                name="Stop and disable snapd",
                service="snapd",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Remove snapd",
                packages=SNAPD_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the snapd provisioning marker",
                path=SNAPD_STATE_PATH,
                present=False,
                sudo=True,
            )
        if epel_marked:
            yield op(
                dnf.packages,
                name="Remove the provisioning-installed EPEL repository",
                packages=EPEL_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the EPEL provisioning marker",
                path=EPEL_STATE_PATH,
                present=False,
                sudo=True,
            )
        if snapd_marked:
            result = yield act(
                Shell,
                command=SNAP_LINK_CLEANUP_COMMAND,
                name="Remove the /snap symlink",
                sudo=True,
            )
            _check(host, SNAP_LINK_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["SnapProvisionVars", "provision"]
