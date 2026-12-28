# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision ufw on Ubuntu and Alpine hosts.

This is the wave form of ``examples/modules/ufw/provision_ufw.py``. The
reemote ``ufw`` module drives the ``ufw`` CLI and deliberately does not install
it, so this wave is the shared prerequisite for that module's examples. It
reads its per-host ``present`` flag from the resolved
:class:`UfwProvisionVars` role variables and yields the family's single package
request: ``apt.packages`` under ``sudo`` on Ubuntu and ``apk.packages`` under
passwordless ``doas`` on Alpine. There are no fact or shell barriers.

Installing ufw does not activate the firewall, so no service is started or
stopped here. Removing ufw passes ``present=False`` (with ``purge=True`` on the
Ubuntu APT half) without touching any saved ufw rules, defaults or logging
state -- each example owns its own restoration.

Target families are ``Ubuntu`` and ``Alpine``: ufw is packaged in both archives,
while RedHat hosts are left alone entirely because ufw is unsupported and not
recommended there. A host outside those families returns before its first yield
and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")

#: The package that provides the ufw CLI, under the same name in both the
#: Ubuntu archive and the Alpine community repository.
UFW_PACKAGES = ("ufw",)


class UfwProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["ufw.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ufw should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[UfwProvisionVars]) -> Deploy:
    """Install or remove ufw on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`UfwProvisionVars` per
            host (``resolve_vars(UfwProvisionVars, "ufw.provision",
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
                    name="Install ufw",
                    packages=UFW_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install ufw",
                    packages=UFW_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove ufw",
                packages=UFW_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove ufw",
                packages=UFW_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["UfwProvisionVars", "provision"]
