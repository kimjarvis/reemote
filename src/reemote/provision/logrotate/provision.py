# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision logrotate on supported Linux families.

This is the wave form of ``examples/modules/logrotate/provision_logrotate.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`LogrotateProvisionVars` role variables and yields the family's package
request, so ``run_waves`` applies that request before pulling the next item --
the package carries not only the binary but the main ``/etc/logrotate.conf``
the module's examples target, and on systemd families the ``logrotate.timer``
unit they reconcile.

The ``logrotate`` package name is identical on every family: Ubuntu's deb,
Enterprise Linux's RPM and Alpine's community apk. Ubuntu and RedHat escalate
with ``sudo``, which reaches the root-owned package database. Stock Alpine
ships no ``sudo`` at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its request is flagged ``doas=True`` and
the driver runs the passwordless ``doas -n`` that the host's
``/etc/doas.conf`` allows.

Each request is a real, idempotent ``*.packages`` operation on its family's
installed-packages fact, so a host that already carries logrotate plans no
change and sends nothing. Deprovisioning mirrors the install with
``present=False``; Ubuntu also passes ``purge=True`` so the deb's config tree
goes with the binary.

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

#: The logrotate package name, identical on all three families.
LOGROTATE_PACKAGES = ("logrotate",)


class LogrotateProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["logrotate.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether logrotate should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[LogrotateProvisionVars]) -> Deploy:
    """Install or remove logrotate on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`LogrotateProvisionVars`
            per host (``resolve_vars(LogrotateProvisionVars,
            "logrotate.provision", inventory)``).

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
                    name="Install logrotate",
                    packages=LOGROTATE_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install logrotate",
                    packages=LOGROTATE_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install logrotate",
                    packages=LOGROTATE_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove logrotate",
                packages=LOGROTATE_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove logrotate",
                packages=LOGROTATE_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove logrotate",
                packages=LOGROTATE_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["LogrotateProvisionVars", "provision"]
