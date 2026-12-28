# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the sysctl module.

``sysctl`` is a universal Linux interface: Ubuntu and RedHat ship it in the
baseline ``procps``/``procps-ng`` package and Alpine's BusyBox carries its own
``sysctl`` applet. There is no supporting package, runtime, tool or daemon to
install, so the provisioning boundary the module's examples need is empty in
both directions and nothing this wave installed to remove.

The wave mirrors the explicit no-op provisioning boundary of
``examples/modules/sysctl_d/provision_sysctl_d.py`` -- the ``sysctl`` example
directory has no ``provision_sysctl.py`` because its examples run unguarded on
every host and have no prerequisite to install. Both directions are explicit
empty streams: a host in a supported family resolves its
:class:`SysctlProvisionVars` variables and the stream ends without yielding,
while a host outside them returns before its first yield and is never
contacted.

The wave exists so sysctl has the same uniform provisioning interface as every
other module's wave and its examples can run the shared workflow. Target
families are ``Ubuntu``, ``RedHat`` and ``Alpine``, matching the module's
universal Linux scope.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")


class SysctlProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["sysctl.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ``sysctl`` should be present (``True``) or absent (``False``).
    #: Both directions are no-ops because ``sysctl`` ships in Ubuntu's and
    #: RedHat's baseline ``procps``/``procps-ng`` packages and as a BusyBox
    #: applet on Alpine.
    present: bool = True


def provision(v: VarsSet[SysctlProvisionVars]) -> Deploy:
    """No-op: ``sysctl`` ships in the baseline images on every family.

    Args:
        v: The wave's resolved variables, one :class:`SysctlProvisionVars` per
            host (``resolve_vars(SysctlProvisionVars, "sysctl.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: sysctl ships in
        # procps/procps-ng (Ubuntu, RedHat) and BusyBox (Alpine), so there is
        # no supporting software to install or remove.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["SysctlProvisionVars", "provision"]
