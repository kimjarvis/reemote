# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the dnf module.

This is the wave form of ``examples/modules/dnf/provision_dnf.py``. Every
RedHat-family host ships ``dnf`` and ``rpm`` in its baseline image, so there is
no supporting package, runtime, tool or daemon to install and nothing this
wave installed to remove. Both directions are explicit empty streams: a host
in a supported family resolves its :class:`DnfProvisionVars` variables and the
stream ends without yielding, while a host outside the family returns before
its first yield and is never contacted.

The wave exists so dnf has the same uniform provisioning interface as every
other module's wave and its examples can run the shared workflow. Target
families are just ``RedHat``, matching the module example's guard.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)


class DnfProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["dnf.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether ``dnf`` should be present (``True``) or absent (``False``).
    #: Both directions are no-ops because RedHat ships ``dnf`` and ``rpm`` in
    #: its baseline image.
    present: bool = True


def provision(v: VarsSet[DnfProvisionVars]) -> Deploy:
    """No-op: ``dnf`` and ``rpm`` ship in RedHat's baseline image.

    Args:
        v: The wave's resolved variables, one :class:`DnfProvisionVars` per
            host (``resolve_vars(DnfProvisionVars, "dnf.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: dnf and rpm are part of
        # RedHat's baseline and there is no supporting software to manage.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["DnfProvisionVars", "provision"]
