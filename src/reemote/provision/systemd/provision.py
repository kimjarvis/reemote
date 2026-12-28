# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the systemd module.

This is the wave form of ``examples/modules/systemd/provision_systemd.py``. The
``systemctl`` command and the systemd unit-file layouts the module drives are
provided by the distribution: Ubuntu and RedHat ship systemd as their baseline
init system, so there is no supporting package, runtime, tool or daemon to
install and nothing this wave installed to remove. Both directions are explicit
empty streams: a host in a supported family resolves its
:class:`SystemdProvisionVars` variables and the stream ends without yielding,
while a host outside them returns before its first yield and is never
contacted.

The wave exists so systemd has the same uniform provisioning interface as every
other module's wave and its examples can run the shared workflow. Target
families are just ``Ubuntu`` and ``RedHat``, matching the module example's
guard; Alpine runs OpenRC and has no systemd.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


class SystemdProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["systemd.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether systemd should be present (``True``) or absent (``False``).
    #: Both directions are no-ops because Ubuntu and RedHat ship systemd as
    #: their baseline init system.
    present: bool = True


def provision(v: VarsSet[SystemdProvisionVars]) -> Deploy:
    """No-op: systemd ships with Ubuntu and RedHat, so there is no supporting software.

    Args:
        v: The wave's resolved variables, one :class:`SystemdProvisionVars` per
            host (``resolve_vars(SystemdProvisionVars, "systemd.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: systemd is Ubuntu's and
        # RedHat's baseline init system, so there is no supporting software to
        # install or remove.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["SystemdProvisionVars", "provision"]
