# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision firewalld on RedHat hosts.

This is the wave form of ``examples/modules/firewalld/provision_firewalld.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`FirewalldProvisionVars` role variables and yields the RedHat package
and systemd requests. ``run_waves`` applies each request before pulling the
next, so the RPM lands before the service request plans its facts and the
daemon is stopped before its package is removed.

Provisioning installs the ``firewalld`` RPM with ``dnf.packages`` under
``sudo`` and then enables and starts the ``firewalld`` systemd unit with
``systemd.service`` under ``sudo``, both idempotent and fact-gated.

Deprovisioning reverses those steps in teardown order: stop and disable the
unit, read ``DnfPackages`` and -- only on hosts where firewalld is still
installed -- unload ``xt_set`` with ``server.modprobe`` so the Enterprise Linux
``ipset`` package's pre-uninstall scriptlet does not abort the dnf transaction,
then remove the RPM with ``dnf.packages``.

Target family is ``RedHat`` only: firewalld is packaged in the RedHat archives
and the reemote ``firewalld`` module supports no other family. A host outside
that family returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import dnf, server, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)

#: The firewalld RPM and systemd unit name. Module-level constants so the
#: request kwargs stay hashable.
FIREWALLD_PACKAGE = "firewalld"
FIREWALLD_PACKAGES = (FIREWALLD_PACKAGE,)
FIREWALLD_UNIT = "firewalld"

#: The module the ipset package's EL pre-uninstall scriptlet tries to unload.
#: It exits 1 after a successful rmmod when this module is loaded, so the
#: deprovisioner unloads it first while firewalld is still installed.
XT_SET_MODULE = "xt_set"


class FirewalldProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["firewalld.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether firewalld should be installed and running (``True``) or removed
    #: (``False``).
    present: bool = True


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def provision(v: VarsSet[FirewalldProvisionVars]) -> Deploy:
    """Install or remove firewalld on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`FirewalldProvisionVars`
            per host (``resolve_vars(FirewalldProvisionVars,
            "firewalld.provision", inventory)``).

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
                dnf.packages,
                name="Install firewalld",
                packages=FIREWALLD_PACKAGES,
                sudo=True,
            )
            yield op(
                systemd.service,
                name="Enable and start firewalld",
                service=FIREWALLD_UNIT,
                running=True,
                enabled=True,
                sudo=True,
            )
            return

        yield op(
            systemd.service,
            name="Stop and disable firewalld",
            service=FIREWALLD_UNIT,
            running=False,
            enabled=False,
            sudo=True,
        )
        packages = yield fact(
            dnf.DnfPackages,
            name="Read installed DNF packages",
        )
        if FIREWALLD_PACKAGE in _installed_names(packages):
            yield op(
                server.modprobe,
                name="Unload xt_set before removing ipset",
                module=XT_SET_MODULE,
                present=False,
                sudo=True,
            )
        yield op(
            dnf.packages,
            name="Remove firewalld",
            packages=FIREWALLD_PACKAGES,
            present=False,
            sudo=True,
        )

    return deploy


__all__ = ["FirewalldProvisionVars", "provision"]
