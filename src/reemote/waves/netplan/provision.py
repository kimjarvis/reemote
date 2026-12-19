# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Ubuntu's netplan generator on supported hosts.

This is the wave form of ``examples/modules/netplan/provision_netplan.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`NetplanProvisionVars` role variables and yields the one idempotent
``apt.packages`` request that ensures the ``netplan.io`` deb, or -- with the
base-image exception lifted -- its mirror purge. ``run_waves`` applies each
request before pulling the next.

``netplan.io`` is Ubuntu's own network configuration generator and a
base-image package on every Ubuntu host, so the install step is a fact-gated
no-op on a stock host and only installs the deb on a minimal image that lacks
it. The reemote ``netplan`` module drives the ``netplan`` command line and
manages ``/etc/netplan``; it deliberately does not install the tool, so this
wave is the shared prerequisite for that module's examples.

Removing ``netplan.io`` would strip a core distribution package that the
running network depends on rather than restore the pre-sweep state, so
deprovisioning is gated on the per-host ``remove_base_package`` flag, which
defaults to ``False`` and makes the teardown a no-op. With the flag lifted the
wave yields the mirror ``apt.packages`` purge (``present=False``,
``purge=True``) -- what a stripped host that genuinely lacks the generator
needs.

Target family is ``Ubuntu`` only: Reemote previously ran netplan on RedHat
through EPEL, but that support was dropped, and Alpine has no netplan package
at all. A host outside that family returns before its first yield and is never
contacted.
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

#: The Ubuntu deb that owns the ``netplan`` executable and ``/etc/netplan``.
UBUNTU_NETPLAN_PACKAGES = ("netplan.io",)

#: Default for the teardown gate: the base-image package is kept unless a host
#: explicitly opts into removing it.
REMOVE_BASE_PACKAGE = False


class NetplanProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["netplan.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether netplan should be present (``True``) or removed (``False``).
    present: bool = True

    #: Whether ``present=False`` actually purges the base-image deb. Left
    #: ``False`` (the source script's default) the teardown is a no-op, because
    #: ``netplan.io`` is image-owned and removing it strips the running
    #: network's generator.
    remove_base_package: bool = REMOVE_BASE_PACKAGE


def provision(v: VarsSet[NetplanProvisionVars]) -> Deploy:
    """Install or remove Ubuntu's netplan generator on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`NetplanProvisionVars`
            per host (``resolve_vars(NetplanProvisionVars,
            "netplan.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            yield op(
                apt.packages,
                name="Install netplan.io",
                packages=UBUNTU_NETPLAN_PACKAGES,
                sudo=True,
            )
            return

        if not hv.remove_base_package:
            return

        yield op(
            apt.packages,
            name="Remove netplan.io",
            packages=UBUNTU_NETPLAN_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )

    return deploy


__all__ = ["NetplanProvisionVars", "provision"]
