# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision pam-u2f on supported Linux families.

This is the wave form of ``examples/modules/pam_u2f/provision_pam_u2f.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`PamU2fProvisionVars` role variables, gathers the family's
installed-packages or marker facts that gate the index refresh and the EPEL
marker, then yields the family's package and marker requests. ``run_waves``
applies each request before pulling the next, so the EPEL repository lands
before the marker is written and the packages are installed.

The two supported families fetch Yubico's ``pam_u2f.so`` PAM module and its
``pamu2fcfg`` registration utility differently. Ubuntu carries both in the
archive as ``libpam-u2f`` and ``pamu2fcfg``, so the single ``apt.packages``
request refreshes the index only when the preflight found the pair absent.
RedHat carries both in EPEL, so the wave enables ``epel-release`` first only
when no enabled ``epel`` repository is already configured (a host such as
AlmaLinux 10 may ship ``/etc/yum.repos.d/epel.repo`` without the bare RPM name),
and records a host marker only when that repository was missing; teardown
removes EPEL only where that marker exists, preserving an EPEL that pre-dated
provisioning.

Target families are ``Ubuntu`` and ``RedHat``. The pam_u2f examples guard
themselves to those two families, so the ``Alpine`` family is deliberately
absent even though the library's ``install_pam_u2f`` operation retains its
``apk`` branch; a host outside the supported families returns before its first
yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt, dnf, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The PAM module and registration utility packages, named per vendor's
#: repositories. Module-level tuples keep the request kwargs hashable and
#: identical in the prepare and apply phases.
UBUNTU_PACKAGES = ("libpam-u2f", "pamu2fcfg")
REDHAT_PACKAGES = ("pam-u2f", "pamu2fcfg")

#: On RedHat the packages live in EPEL, enabled via the epel-release package.
EPEL_PACKAGES = ("epel-release",)

#: Prefix identifying an installed EPEL release package. Standard RedHat hosts
#: install ``epel-release`` while AlmaLinux 10 altarch preinstalls
#: ``epel-release-almalinux-altarch`` (which provides the bare capability), so
#: the preflight matches the prefix rather than the exact name.
EPEL_RELEASE_PREFIX = "epel-release"

#: Marker dropped when this wave installed EPEL itself, so deprovisioning can
#: remove EPEL again while preserving an EPEL that pre-dated provisioning.
EPEL_STATE_PATH = "/var/lib/reemote-pam-u2f-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_pam_u2f\n"


class PamU2fProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["pam_u2f.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether pam-u2f and pamu2fcfg should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def _epel_release_installed(package_names: set[str]) -> bool:
    """Whether an installed package name identifies an EPEL release package.

    Standard RedHat hosts install ``epel-release``, while AlmaLinux 10 altarch
    preinstalls ``epel-release-almalinux-altarch`` (which provides the bare
    ``epel-release`` capability). Match the release-package prefix rather than
    the exact name so both forms count as EPEL.
    """
    return any(name.startswith(EPEL_RELEASE_PREFIX) for name in package_names)


def provision(v: VarsSet[PamU2fProvisionVars]) -> Deploy:
    """Install or remove pam-u2f and pamu2fcfg on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`PamU2fProvisionVars` per
            host (``resolve_vars(PamU2fProvisionVars, "pam_u2f.provision",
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
            if family == "Ubuntu":
                packages = yield fact(
                    apt.AptPackages,
                    name="Read installed APT packages",
                )
                installed = _installed_names(packages)
                refresh_index = not all(
                    package in installed for package in UBUNTU_PACKAGES
                )
                yield op(
                    apt.packages,
                    name="Install pam-u2f packages",
                    packages=UBUNTU_PACKAGES,
                    update=refresh_index,
                    sudo=True,
                )
            else:
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                epel_was_missing = not epel_repo_configured(repos)
                if epel_was_missing:
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                    yield op(
                        files.install,
                        name="Record the provisioning-installed EPEL repository",
                        content=EPEL_STATE_CONTENT,
                        dest=EPEL_STATE_PATH,
                        mode="0644",
                        sudo=True,
                    )
                yield op(
                    dnf.packages,
                    name="Install pam-u2f packages",
                    packages=REDHAT_PACKAGES,
                    sudo=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove pam-u2f packages",
                packages=UBUNTU_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            marker = yield fact(
                files.File,
                EPEL_STATE_PATH,
                name="Read the EPEL provisioning marker",
            )
            yield op(
                dnf.packages,
                name="Remove pam-u2f packages",
                packages=REDHAT_PACKAGES,
                present=False,
                sudo=True,
            )
            if isinstance(marker, dict):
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

    return deploy


__all__ = ["PamU2fProvisionVars", "provision"]
