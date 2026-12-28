# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the sysctl_d module.

This is the wave form of ``examples/modules/sysctl_d/provision_sysctl_d.py``.
The ``sysctl`` client the module drives ships in the baseline ``procps`` package
on Ubuntu and in the baseline ``procps-ng`` package on RedHat, so there is no
supporting package, runtime, tool or daemon to install and nothing this wave
installed to remove. Both directions are explicit empty streams: a host in a
supported family resolves its :class:`SysctlDProvisionVars` variables and the
stream ends without yielding, while a host outside the family returns before
its first yield and is never contacted.

The wave exists so sysctl_d has the same uniform provisioning interface as
every other module's wave and its examples can run the shared workflow. Target
families are ``Ubuntu`` and ``RedHat``, matching the module example's guard;
``Alpine`` is deliberately outside the supported set even though its BusyBox
image carries a ``sysctl`` applet.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


class SysctlDProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["sysctl_d.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ``sysctl_d`` should be present (``True``) or absent (``False``).
    #: Both directions are no-ops because Ubuntu and RedHat ship ``sysctl`` in
    #: their baseline ``procps``/``procps-ng`` package.
    present: bool = True


def provision(v: VarsSet[SysctlDProvisionVars]) -> Deploy:
    """No-op: ``sysctl`` ships in the baseline procps package, nothing to install.

    Args:
        v: The wave's resolved variables, one :class:`SysctlDProvisionVars` per
            host (``resolve_vars(SysctlDProvisionVars, "sysctl_d.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: sysctl ships in procps and
        # there is no supporting software to install or remove.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["SysctlDProvisionVars", "provision"]
