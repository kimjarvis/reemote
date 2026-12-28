# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the hardware-inspection tools on supported families.

This is the wave form of ``examples/modules/hardware/provision_hardware.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`HardwareProvisionVars` role variables and yields the family's package
request. ``run_waves`` applies each request before pulling the next, so nothing
after it plans against a host whose tools are not yet installed.

``util-linux`` owns ``lscpu``, ``lsblk`` and ``swapon`` on all three families,
while ``vmstat`` belongs to ``procps`` (Debian/Alpine) and ``procps-ng``
(Enterprise Linux). Ubuntu and Enterprise Linux ship both packages in their
base install, so the step is a fact-gated no-op there and only Alpine does real
work -- BusyBox carries no ``lscpu``, ``lsblk`` or ``vmstat`` and its ``swapon``
applet rejects ``--show``.

Ubuntu and RedHat escalate with ``sudo``, which reaches the root-owned package
database. Stock Alpine ships no ``sudo`` at all, so its request is flagged
``doas=True`` and the driver runs the passwordless ``doas -n`` that the host's
``/etc/doas.conf`` allows.

Deprovisioning is gated on the per-host ``remove_base_tools`` flag, which
defaults to ``False`` to mirror the source script's ``REMOVE_BASE_TOOLS``
exception: ``util-linux`` and ``procps`` are image-owned on every demo host
(``util-linux`` carries ``mount``/``login``/``agetty`` and ``procps`` the
``ps``/``free`` the SSH stack leans on), so a converged host's honest teardown
is a no-op. With the flag lifted the wave yields the family's mirror removal
(``purge=True`` on Ubuntu) -- what a stripped host that genuinely lacks the
tools needs.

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

#: The Ubuntu debs that provide ``lscpu``/``lsblk``/``swapon`` and ``vmstat``.
UBUNTU_HARDWARE_PACKAGES = ("util-linux", "procps")

#: The Enterprise Linux RPMs; the procps package is named ``procps-ng`` there.
REDHAT_HARDWARE_PACKAGES = ("util-linux", "procps-ng")

#: The Alpine apks; BusyBox ships neither tool set, so both are real work.
ALPINE_HARDWARE_PACKAGES = ("util-linux", "procps")

#: Default for the teardown gate: the base-image tools are kept unless a host
#: explicitly opts into removing them.
REMOVE_BASE_TOOLS = False


class HardwareProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["hardware.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the hardware tools should be installed (``True``) or removed
    #: (``False``).
    present: bool = True

    #: Whether ``present=False`` actually removes the base-image tools. Left
    #: ``False`` (the source script's default) the teardown is a no-op, because
    #: ``util-linux`` and ``procps`` are image-owned and removing them drags the
    #: login/mount stack with them.
    remove_base_tools: bool = REMOVE_BASE_TOOLS


def provision(v: VarsSet[HardwareProvisionVars]) -> Deploy:
    """Install or remove the hardware tools on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`HardwareProvisionVars`
            per host (``resolve_vars(HardwareProvisionVars,
            "hardware.provision", inventory)``).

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
                    name="Install util-linux and procps",
                    packages=UBUNTU_HARDWARE_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install util-linux and procps-ng",
                    packages=REDHAT_HARDWARE_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install util-linux and procps",
                    packages=ALPINE_HARDWARE_PACKAGES,
                    doas=True,
                )
            return

        if not hv.remove_base_tools:
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove util-linux and procps",
                packages=UBUNTU_HARDWARE_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove util-linux and procps-ng",
                packages=REDHAT_HARDWARE_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove util-linux and procps",
                packages=ALPINE_HARDWARE_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["HardwareProvisionVars", "provision"]
