# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision GnuPG on supported Linux families.

This is the wave form of ``examples/modules/gpg/provision_gpg.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`GpgProvisionVars` role variables and yields the family's package
request, so ``run_waves`` applies that request before pulling the next item.

Every distribution ships the ``gpg`` client under its own name: Ubuntu's deb
is ``gnupg``, Enterprise Linux's RPM is ``gnupg2``, and Alpine's apk is
``gnupg``. Deprovisioning removes only Alpine's package -- Ubuntu and RedHat
base images ship GnuPG as part of their package-management toolchain
(``apt``/``dpkg`` and ``rpm`` use it for signature verification), so those
hosts are left as found and the deploy yields nothing for them.

Ubuntu and RedHat escalate with ``sudo``, which reaches the root-owned package
database. Stock Alpine ships no ``sudo`` at all -- ``sudo apk add`` would die
with ``sh: sudo: not found`` before reaching ``apk`` -- so its request is
flagged ``doas=True`` and the driver runs the passwordless ``doas -n`` that
the host's ``/etc/doas.conf`` allows.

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

#: The Ubuntu deb that puts ``gpg`` on the PATH.
UBUNTU_GPG_PACKAGES = ("gnupg",)

#: The Enterprise Linux RPM that owns ``/usr/bin/gpg`` (the ``gnupg2`` name
#: the distro uses; the base image already carries it for rpm's own signature
#: checks, so the request no-ops there).
REDHAT_GPG_PACKAGES = ("gnupg2",)

#: The Alpine apk that ships ``/usr/bin/gpg``.
ALPINE_GPG_PACKAGES = ("gnupg",)


class GpgProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["gpg.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether GnuPG should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[GpgProvisionVars]) -> Deploy:
    """Install or remove GnuPG on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`GpgProvisionVars` per
            host (``resolve_vars(GpgProvisionVars, "gpg.provision",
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
                    name="Install gnupg",
                    packages=UBUNTU_GPG_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install gnupg2",
                    packages=REDHAT_GPG_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install gnupg",
                    packages=ALPINE_GPG_PACKAGES,
                    doas=True,
                )
            return

        # Only Alpine's package is removed: Ubuntu and RedHat ship GnuPG with
        # their base system and are left as found.
        if family == "Alpine":
            yield op(
                apk.packages,
                name="Remove gnupg",
                packages=ALPINE_GPG_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["GpgProvisionVars", "provision"]
