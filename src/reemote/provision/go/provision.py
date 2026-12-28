# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the Go toolchain on supported Linux families.

This is the wave form of ``examples/modules/go/provision_go.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`GoProvisionVars` role variables and yields the family's single
package request -- the same package manager, toolchain package and escalator
as the module's provisioning helper. There are no fact or shell barriers.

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

#: Ubuntu's ``golang-go`` deb, the package that owns ``/usr/bin/go``.
UBUNTU_GO_PACKAGES = ("golang-go",)

#: Enterprise Linux's ``golang`` RPM from AppStream.
REDHAT_GO_PACKAGES = ("golang",)

#: Alpine's ``go`` apk (Alpine names the package after the language).
ALPINE_GO_PACKAGES = ("go",)


class GoProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["go.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the Go toolchain should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def provision(v: VarsSet[GoProvisionVars]) -> Deploy:
    """Install or remove the Go toolchain on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`GoProvisionVars` per
            host (``resolve_vars(GoProvisionVars, "go.provision",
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
                    name="Install golang-go",
                    packages=UBUNTU_GO_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install golang",
                    packages=REDHAT_GO_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install go",
                    packages=ALPINE_GO_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove golang-go",
                packages=UBUNTU_GO_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove golang",
                packages=REDHAT_GO_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove go",
                packages=ALPINE_GO_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["GoProvisionVars", "provision"]
