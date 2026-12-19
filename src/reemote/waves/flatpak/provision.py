# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision flatpak and the flathub remote on supported hosts.

This is the wave form of ``examples/modules/flatpak/provision_flatpak.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`FlatpakProvisionVars` role variables and yields the family's package
request followed by the elevated ``flatpak remote-add`` shell action (or, when
deprovisioning, the elevated ``flatpak remote-delete`` action followed by the
package removal request). ``run_waves`` applies each request before pulling the
next, so the tool lands before the remote is added, and the remote is removed
while flatpak is still installed and able to run the command.

Ubuntu and RedHat ship flatpak under the same package name. Only the RedHat
install carries ``allowerasing=True``, because the Enterprise Linux closure
pulls both ``pulseaudio-daemon`` and ``pipewire-pulseaudio``, which declare
each other conflicting, so dnf aborts unless it may replace one with the other.

Target families are ``Ubuntu`` and ``RedHat``. The flatpak examples guard
themselves to those two families and the Alpine hosts need no flatpak; a host
outside them returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apt, dnf
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The package that provides the flatpak tool itself, under the same name on
#: both supported families (the Ubuntu deb and the Enterprise Linux RPM).
FLATPAK_PACKAGES = ("flatpak",)

#: The remote the flatpak examples resolve their application IDs against, and
#: the URL ``flatpak remote-add`` fetches its configuration from.
FLATHUB_REMOTE = "flathub"
FLATHUB_URL = "https://flathub.org/repo/flathub.flatpakrepo"

#: ``--if-not-exists`` keeps the add idempotent: a host that already carries the
#: remote is left untouched. Elevated, because a system remote is root-owned.
REMOTE_ADD_COMMAND = (
    f"flatpak remote-add --if-not-exists {FLATHUB_REMOTE} {FLATHUB_URL}"
)

#: The teardown counterpart, run while flatpak is still installed so it can
#: remove the system remote. The ``2>/dev/null || true`` keeps a host that
#: never had the tool or the remote a clean no-op; ``--force`` removes the
#: remote even if applications still reference it.
REMOTE_DELETE_COMMAND = (
    f"sh -c 'flatpak remote-delete --system --force {FLATHUB_REMOTE} "
    ">/dev/null 2>&1 || true'"
)


class FlatpakProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["flatpak.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether flatpak and the flathub remote should be installed (``True``) or
    #: removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[FlatpakProvisionVars]) -> Deploy:
    """Install or remove flatpak and the flathub remote on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`FlatpakProvisionVars` per
            host (``resolve_vars(FlatpakProvisionVars, "flatpak.provision",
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
                    name="Install flatpak",
                    packages=FLATPAK_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    dnf.packages,
                    name="Install flatpak",
                    packages=FLATPAK_PACKAGES,
                    allowerasing=True,
                    sudo=True,
                )
            result = yield act(
                Shell,
                command=REMOTE_ADD_COMMAND,
                name="Add the flathub remote",
                sudo=True,
            )
            _check(host, REMOTE_ADD_COMMAND, result)
            return

        result = yield act(
            Shell,
            command=REMOTE_DELETE_COMMAND,
            name="Remove the flathub remote",
            sudo=True,
        )
        _check(host, REMOTE_DELETE_COMMAND, result)
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove flatpak",
                packages=FLATPAK_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove flatpak",
                packages=FLATPAK_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["FlatpakProvisionVars", "provision"]
