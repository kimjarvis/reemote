# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the openrc module.

This is the wave form of ``examples/modules/openrc/provision_openrc.py``. The
``rc-service``, ``rc-status``, ``rc-update`` and ``openrc`` commands the module
drives ship with every Alpine system, so there is no supporting package,
runtime, tool or daemon to install and nothing this wave installed to remove.
Both directions are explicit empty streams: a host in a supported family
resolves its :class:`OpenrcProvisionVars` variables and the stream ends
without yielding, while a host outside the family returns before its first
yield and is never contacted.

The wave exists so openrc has the same uniform provisioning interface as every
other module's wave and its examples can run the shared workflow. Target
families are just ``Alpine``, matching the module example's guard.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Alpine",)


class OpenrcProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["openrc.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether OpenRC should be present (``True``) or absent (``False``).
    #: Both directions are no-ops because Alpine ships OpenRC in its base
    #: system.
    present: bool = True


def provision(v: VarsSet[OpenrcProvisionVars]) -> Deploy:
    """No-op: OpenRC ships with Alpine, so there is no supporting software.

    Args:
        v: The wave's resolved variables, one :class:`OpenrcProvisionVars` per
            host (``resolve_vars(OpenrcProvisionVars, "openrc.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: OpenRC is part of Alpine
        # and there is no supporting software to install or remove.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["OpenrcProvisionVars", "provision"]
