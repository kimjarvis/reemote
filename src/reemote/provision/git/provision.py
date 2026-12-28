# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision git on supported Linux families.

This is the wave form of ``examples/modules/git/provision_git.py``. The wave
reads its per-host ``present`` flag from the resolved :class:`GitProvisionVars`
role variables and yields the family's package request. ``run_waves`` applies
each request before pulling the next, so nothing after it plans against a host
whose ``git`` is not yet installed.

Every distribution ships the ``git`` command under the same package name, so
one ``*.packages`` request per family covers the binary the module's commands
and facts need: ``git`` on Ubuntu's apt, RedHat's dnf and Alpine's apk.
Ubuntu and RedHat escalate with ``sudo``, which reaches the root-owned package
database. Stock Alpine ships no ``sudo`` at all -- ``sudo apk add`` would die
with ``sh: sudo: not found`` before reaching ``apk`` -- so its request is
flagged ``doas=True`` and the driver runs the passwordless ``doas -n`` that the
host's ``/etc/doas.conf`` allows.

Deprovisioning reverses exactly that installation: the same ``git`` package
with ``present=False`` (and ``purge=True`` on Ubuntu), fact-gated on the same
installed-packages fact the installer rode, so a host that never gained the
package plans no change. Repositories, checkouts, worktrees and local config
the examples created under ``/tmp`` are the examples' responsibility.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The Ubuntu deb that puts the ``git`` command on the PATH. A module-level
#: tuple, so the request kwargs stay hashable.
UBUNTU_GIT_PACKAGES = ("git",)

#: The Enterprise Linux RPM that owns ``/usr/bin/git``.
REDHAT_GIT_PACKAGES = ("git",)

#: The Alpine apk that owns ``/usr/bin/git``.
ALPINE_GIT_PACKAGES = ("git",)


class GitProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["git.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether git should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[GitProvisionVars]) -> Deploy:
    """Install or remove git on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`GitProvisionVars` per
            host (``resolve_vars(GitProvisionVars, "git.provision",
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
                yield op(
                    apt.packages,
                    name="Install git",
                    packages=UBUNTU_GIT_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install git",
                    packages=REDHAT_GIT_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install git",
                    packages=ALPINE_GIT_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove git",
                packages=UBUNTU_GIT_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove git",
                packages=REDHAT_GIT_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove git",
                packages=ALPINE_GIT_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["GitProvisionVars", "provision"]
