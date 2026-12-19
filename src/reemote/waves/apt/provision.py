# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the apt module's supporting software on Ubuntu hosts.

This is the wave form of ``examples/modules/apt/provision_apt.py``. The apt
module drives the system package manager and its ``apt.ppa`` operation shells
out to ``apt-add-repository``, which is provided by the
``software-properties-common`` package -- and the module deliberately does not
install it (the missing binary surfaces as ``CommandNotFoundError``, mirroring
Ansible's implicit ``apt_repository`` dependency). The wave reads its per-host
``present`` flag from the resolved :class:`AptProvisionVars` role variables
and yields the family's package request, installing or removing that
supporting package on Ubuntu 26.04 where it is not present by default.

Target families are just ``Ubuntu``: apt and dpkg do not exist on the RedHat
and Alpine demo hosts. A host outside that family returns before its first
yield and is never contacted. Ubuntu installs escalate with ``sudo``, and the
removal passes ``purge=True`` so the supporting package is fully removed.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)

#: The package owning ``apt-add-repository``, which ``apt.ppa`` runs and never
#: installs. Installed by ``present=True`` and removed by ``present=False``.
SUPPORTING_PACKAGES = ("software-properties-common",)


class AptProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["apt.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ``software-properties-common`` should be installed (``True``) or
    #: removed (``False``).
    present: bool = True


def provision(v: VarsSet[AptProvisionVars]) -> Deploy:
    """Install or remove ``software-properties-common`` on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`AptProvisionVars` per
            host (``resolve_vars(AptProvisionVars, "apt.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            yield op(
                apt.packages,
                name="Install software-properties-common (apt-add-repository)",
                packages=SUPPORTING_PACKAGES,
                sudo=True,
            )
            return

        yield op(
            apt.packages,
            name="Remove software-properties-common (apt-add-repository)",
            packages=SUPPORTING_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )

    return deploy


__all__ = ["AptProvisionVars", "provision"]
