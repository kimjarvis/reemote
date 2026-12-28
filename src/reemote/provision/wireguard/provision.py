# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision WireGuard on supported Linux families.

This is the wave form of ``examples/modules/wireguard/provision_wireguard.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`WireguardProvisionVars` role variables and yields that family's package
requests. ``run_waves`` applies each request before pulling the next, so the
RedHat ``epel-release`` transaction lands before the ``wireguard-tools``
transaction that reads the now-enabled repository.

Provisioning installs the user-space ``wg`` and ``wg-quick`` tools, since modern
Ubuntu and Enterprise Linux kernels already carry the WireGuard module:

* Ubuntu installs ``wireguard`` and ``wireguard-tools`` with ``apt.packages``
  under ``sudo``.
* RedHat enables EPEL first with a leading ``epel-release`` request, then
  installs ``wireguard-tools`` from the enabled repository, both with
  ``dnf.packages`` under ``sudo``.
* Alpine installs ``wireguard-tools`` plus ``wireguard-tools-openrc`` (the
  ``/etc/init.d/wg-quick`` service script) with ``apk.packages`` under
  passwordless ``doas``.

Deprovisioning mirrors those installations in reverse order: Ubuntu purges
``wireguard`` and ``wireguard-tools``, RedHat removes ``wireguard-tools`` then
``epel-release``, and Alpine removes ``wireguard-tools-openrc`` and
``wireguard-tools``. Every request is fact-gated, so a converged host plans no
change and a second run is idempotent.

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

#: The Ubuntu package set: the meta-package plus its user-space tools.
WIREGUARD_UBUNTU_PACKAGES = ("wireguard", "wireguard-tools")

#: The EPEL repository-release package, enabled on Enterprise Linux before the
#: wireguard-tools transaction.
EPEL_PACKAGES = ("epel-release",)

#: The RedHat WireGuard tools package, served from EPEL.
WIREGUARD_REDHAT_PACKAGES = ("wireguard-tools",)

#: The Alpine package set: the user-space tools plus the OpenRC service script
#: (available since Alpine 3.20) the Alpine service examples use.
WIREGUARD_ALPINE_PACKAGES = ("wireguard-tools", "wireguard-tools-openrc")


class WireguardProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["wireguard.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether WireGuard should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[WireguardProvisionVars]) -> Deploy:
    """Install or remove WireGuard on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`WireguardProvisionVars`
            per host (``resolve_vars(WireguardProvisionVars,
            "wireguard.provision", inventory)``).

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
                    name="Install WireGuard",
                    packages=WIREGUARD_UBUNTU_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Enable EPEL repository",
                    packages=EPEL_PACKAGES,
                    sudo=True,
                )
                yield op(
                    dnf.packages,
                    name="Install WireGuard tools",
                    packages=WIREGUARD_REDHAT_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install WireGuard",
                    packages=WIREGUARD_ALPINE_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove WireGuard",
                packages=WIREGUARD_UBUNTU_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove WireGuard tools",
                packages=WIREGUARD_REDHAT_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Remove EPEL repository",
                packages=EPEL_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove WireGuard",
                packages=WIREGUARD_ALPINE_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["WireguardProvisionVars", "provision"]
