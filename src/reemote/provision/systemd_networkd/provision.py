# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the ``networkctl`` client on supported hosts.

This is the wave form of
``examples/modules/systemd_networkd/provision_systemd_networkd.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`SystemdNetworkdProvisionVars` role variables, but both directions are
deliberate no-ops that yield no stage items and contact no host: Ubuntu ships
``networkctl`` inside the ``systemd`` package every Ubuntu server installs, so
there is no supporting software to install, and removing ``systemd`` would
take the init system with it, so there is none to remove either. The reemote
``systemd_networkd`` module drives the ``networkctl`` client and deliberately
does not install it.

Target family is ``Ubuntu`` only: Enterprise Linux splits the client into a
separate ``systemd-networkd`` RPM that neither major's base image ships (EPEL
owns it) and renders networking with NetworkManager, while Alpine runs OpenRC
and has no networkd at all. A host outside that family returns before its
first yield and is never contacted; a supported host likewise yields nothing.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu",)


class SystemdNetworkdProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["systemd_networkd.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ``networkctl`` should be present (``True``) or absent (``False``).
    #: Both values are no-ops: the client ships in Ubuntu's ``systemd`` package
    #: and that package stays installed.
    present: bool = True


def provision(v: VarsSet[SystemdNetworkdProvisionVars]) -> Deploy:
    """Confirm the ``networkctl`` client on supported hosts without changing them.

    Args:
        v: The wave's resolved variables, one
            :class:`SystemdNetworkdProvisionVars` per host
            (``resolve_vars(SystemdNetworkdProvisionVars,
            "systemd_networkd.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        # Resolve the host's variables so an unknown host fails here, then
        # yield nothing: both directions are no-ops whether present is True or
        # False (``networkctl`` ships in Ubuntu's systemd package and systemd
        # stays installed).
        v.for_host(host)
        yield from ()

    return deploy


__all__ = ["SystemdNetworkdProvisionVars", "provision"]
