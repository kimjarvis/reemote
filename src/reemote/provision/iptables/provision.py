# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision iptables and ipset on supported Linux families.

This is the wave form of ``examples/modules/iptables/provision_iptables.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`IptablesProvisionVars` role variables and yields that family's package
request. ``run_waves`` applies each request before pulling the next.

Target families are ``Ubuntu`` and ``RedHat``. The ``Alpine`` family has no
netfilter, so an Alpine host -- and any host outside the two supported families
-- returns before its first yield and is never contacted.

Provisioning installs the ``iptables`` and ``ipset`` packages on both families.
Teardown removes only ``ipset``: every demo image owns ``iptables`` to begin
with (the Ubuntu images ship the deb carrying ``/usr/sbin/iptables``, and the
AlmaLinux install-time evidence shows ``iptables`` predating the sweep while
``ipset`` arrived with it). Purging ``iptables`` would put a host below its
pre-provision state and break netavark's network setup and the firewalld
examples, so the removal tuple keeps it.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The packages every iptables example needs: the ``iptables``/``ip6tables``
#: binaries (and their ``-save``/``-restore`` wrappers) plus ``ipset`` for the
#: set operation and the ``match_set`` rule. One name on both families; only
#: the package manager differs below. A module-level tuple keeps the request
#: kwargs hashable and identical in the prepare and apply phases.
IPTABLES_PACKAGES = ("iptables", "ipset")

#: The install-set name every demo image owns, so no family's teardown names it
#: for removal.
KEEP_PACKAGES = ("iptables",)

#: What each family's teardown actually removes: the install set minus the
#: image-owned name, i.e. the ``ipset`` the provisioner really adds.
REMOVED_PACKAGES = tuple(
    name for name in IPTABLES_PACKAGES if name not in KEEP_PACKAGES
)


class IptablesProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["iptables.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether iptables and ipset should be installed (``True``) or the
    #: sweep-installed ``ipset`` removed (``False``).
    present: bool = True


def provision(v: VarsSet[IptablesProvisionVars]) -> Deploy:
    """Install or remove iptables and ipset on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`IptablesProvisionVars`
            per host (``resolve_vars(IptablesProvisionVars,
            "iptables.provision", inventory)``).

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
                    name="Install iptables and ipset",
                    packages=IPTABLES_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    dnf.packages,
                    name="Install iptables and ipset",
                    packages=IPTABLES_PACKAGES,
                    sudo=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove ipset",
                packages=REMOVED_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove ipset",
                packages=REMOVED_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["IptablesProvisionVars", "provision"]
