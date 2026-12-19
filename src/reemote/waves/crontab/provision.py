# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the cron daemon on supported Linux families.

This is the wave form of ``examples/modules/crontab/provision_crontab.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`CrontabProvisionVars` role variables and yields each family's package
request followed by the service enable/start request (or, when deprovisioning,
the service stop/disable request followed by the package removal request).
``run_waves`` applies each request before pulling the next, so the package
lands before the service request plans its facts and the daemon is down before
its package is removed.

The ``crontab`` command comes from the distribution's cron package on Ubuntu
and RedHat and from BusyBox's setuid wrapper on Alpine, and the daemon itself
is ``cron`` under systemd on Ubuntu and ``crond`` under systemd on RedHat or
OpenRC on Alpine. Ubuntu and RedHat escalate with ``sudo``; stock Alpine ships
no ``sudo`` and uses passwordless ``doas``.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Per-family cron package names: Ubuntu's cron deb, RedHat's cronie RPM and
#: Alpine's busybox-suid (the setuid crontab wrapper for the base image's crond).
UBUNTU_CRON_PACKAGES = ("cron",)
REDHAT_CRON_PACKAGES = ("cronie",)
ALPINE_CRON_PACKAGES = ("busybox-suid",)

#: Per-family daemon names: systemd units on Ubuntu and RedHat, the OpenRC
#: service name on Alpine.
UBUNTU_CRON_UNIT = "cron"
REDHAT_CRON_UNIT = "crond"
ALPINE_CRON_SERVICE = "crond"


class CrontabProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["crontab.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether cron should be installed and running (``True``) or removed
    #: (``False``).
    present: bool = True


def provision(v: VarsSet[CrontabProvisionVars]) -> Deploy:
    """Install or remove the cron daemon on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`CrontabProvisionVars` per
            host (``resolve_vars(CrontabProvisionVars, "crontab.provision",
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
                    name="Install cron",
                    packages=UBUNTU_CRON_PACKAGES,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Enable and start cron",
                    service=UBUNTU_CRON_UNIT,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install cronie",
                    packages=REDHAT_CRON_PACKAGES,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Enable and start crond",
                    service=REDHAT_CRON_UNIT,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install busybox-suid",
                    packages=ALPINE_CRON_PACKAGES,
                    doas=True,
                )
                yield op(
                    openrc.service,
                    name="Enable and start crond",
                    service=ALPINE_CRON_SERVICE,
                    running=True,
                    enabled=True,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                systemd.service,
                name="Stop and disable cron",
                service=UBUNTU_CRON_UNIT,
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                apt.packages,
                name="Remove cron",
                packages=UBUNTU_CRON_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                systemd.service,
                name="Stop and disable crond",
                service=REDHAT_CRON_UNIT,
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Remove cronie",
                packages=REDHAT_CRON_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                openrc.service,
                name="Stop and disable crond",
                service=ALPINE_CRON_SERVICE,
                running=False,
                enabled=False,
                doas=True,
            )
            yield op(
                apk.packages,
                name="Remove busybox-suid",
                packages=ALPINE_CRON_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["CrontabProvisionVars", "provision"]
