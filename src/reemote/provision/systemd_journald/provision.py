# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""No-op provisioning wave for the systemd_journald module.

This is the wave form of ``examples/modules/systemd_journald/provision_systemd_journald.py``.
The ``systemd-journald`` daemon plus the ``journalctl`` and ``systemd-analyze``
clients the module drives ship inside the baseline ``systemd`` package on Ubuntu
and RedHat, so there is no supporting package, runtime, tool or daemon to
install and nothing this wave installed to remove. Both directions are explicit
empty streams: a host in a supported family resolves its
:class:`SystemdJournaldProvisionVars` variables and the stream ends without
yielding, while a host outside the family returns before its first yield and is
never contacted.

The wave exists so systemd_journald has the same uniform provisioning interface
as every other module's wave and its examples can run the shared workflow. Target
families are ``Ubuntu`` and ``RedHat``, matching the module example's guard;
``Alpine`` runs OpenRC and has no systemd, so it is deliberately outside the
supported set.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.hosts import Host
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")


class SystemdJournaldProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["systemd_journald.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether systemd-journald should be present (``True``) or absent
    #: (``False``). Both directions are no-ops because Ubuntu and RedHat ship
    #: systemd-journald in their baseline ``systemd`` package.
    present: bool = True


def provision(v: VarsSet[SystemdJournaldProvisionVars]) -> Deploy:
    """No-op: systemd-journald ships in the baseline systemd package, nothing to install.

    Args:
        v: The wave's resolved variables, one
            :class:`SystemdJournaldProvisionVars` per host
            (``resolve_vars(SystemdJournaldProvisionVars,
            "systemd_journald.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves` whose per-host stream is empty
        for both ``present`` values.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if host.family not in SUPPORTED_FAMILIES:
            return
        # Resolve the host's variables so a missing entry still fails loudly,
        # then end the stream with nothing yielded: systemd-journald ships in
        # the baseline systemd package and there is no supporting software to
        # install or remove.
        v.for_host(host)
        return
        yield  # pragma: no cover - keeps this function an empty generator

    return deploy


__all__ = ["SystemdJournaldProvisionVars", "provision"]
