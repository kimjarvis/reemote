# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Tailscale on supported Linux families.

This is the wave form of ``examples/modules/tailscale/provision_tailscale.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`TailscaleProvisionVars` role variables and installs the client with the
family's own route. On Ubuntu and RedHat it stages Tailscale's official Linux
install script with ``files.download`` (the target fetches it itself, with no
elevation), runs it with an elevated ``Shell`` action only when the ``tailscale``
and ``tailscaled`` commands are still missing, and then enables and starts the
systemd ``tailscaled`` unit. On Alpine it installs the ``tailscale`` and
``tailscale-openrc`` packages with ``apk.packages`` and starts the package's
OpenRC service, whose name is ``tailscale`` rather than the systemd unit's
``tailscaled``. ``run_waves`` applies each request before pulling the next, so
the staged installer lands before the installer runs and the shell action lands
before the service request plans its facts.

Deprovisioning reverses the installation per family, leaving unrelated host
state alone: it stops and disables the daemon, removes the packages (with
``purge=True`` on APT), removes the repository files the Ubuntu and RedHat
install script wrote, and runs one guarded elevated ``Shell`` action that
removes the daemon's state trees, the Alpine log file and the staged installer.
Every package and file step is fact-gated, so a converged host plans no change
and a second run is idempotent.

Escalation is spelled per family because stock Alpine ships no ``sudo``:
``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine. Target families
are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those families
returns before its first yield and is never contacted.
"""

import shlex
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The two families that install Tailscale with the official install script and
#: run the daemon under systemd; Alpine uses apk and OpenRC instead.
SYSTEMD_FAMILIES = ("Ubuntu", "RedHat")

#: Tailscale's client package, the Ubuntu pair the official installer also puts
#: on the host, and the Alpine pair adding the OpenRC service script.
TAILSCALE_PACKAGES = ("tailscale",)
APT_TAILSCALE_PACKAGES = ("tailscale", "tailscale-archive-keyring")
ALPINE_TAILSCALE_PACKAGES = ("tailscale", "tailscale-openrc")

#: Tailscale's official Linux install script and the unprivileged staging path
#: the deploy writes it to.
TAILSCALE_INSTALL_URL = "https://tailscale.com/install.sh"
TAILSCALE_INSTALL_SCRIPT = "/tmp/reemote-tailscale-install.sh"

#: The repository files Tailscale's official install script writes on the two
#: sudo families; deprovisioning removes them again.
APT_SOURCES_PATH = "/etc/apt/sources.list.d/tailscale.list"
APT_KEYRING_PATH = "/usr/share/keyrings/tailscale-archive-keyring.gpg"
DNF_REPO_PATH = "/etc/yum.repos.d/tailscale.repo"

#: The daemon unit: systemd names it ``tailscaled``, while the Alpine OpenRC
#: script the package installs is named ``tailscale``.
SYSTEMD_UNIT = "tailscaled"
OPENRC_UNIT = "tailscale"

# Run the staged installer only when the client and daemon are still missing, so
# a second provisioning run is a no-op. Elevated sudo/doas execute their command
# directly, hence the explicit ``sh -c`` wrapper.
_INSTALL_SCRIPT_BODY = (
    "if command -v tailscale >/dev/null 2>&1 && "
    "command -v tailscaled >/dev/null 2>&1; then :; else "
    f'sh "{TAILSCALE_INSTALL_SCRIPT}"; fi'
)
TAILSCALE_INSTALL_COMMAND = f"sh -c {shlex.quote(_INSTALL_SCRIPT_BODY)}"

# The daemon's own trees, which no package owns: the state directory and the
# socket directory under ``/run``, plus the Alpine init script's log and the
# staged installer. Every removal is guarded or ``rm -f`` so a host that never
# ran the daemon stays a clean no-op.
_STATE_CLEANUP_BODY = (
    "if [ -d /var/lib/tailscale ]; then rm -rf /var/lib/tailscale; fi; "
    "if [ -d /var/run/tailscale ]; then rm -rf /var/run/tailscale; fi; "
    "rm -f /var/log/tailscaled.log; "
    f"rm -f {shlex.quote(TAILSCALE_INSTALL_SCRIPT)}"
)
STATE_CLEANUP_COMMAND = f"sh -c {shlex.quote(_STATE_CLEANUP_BODY)}"


class TailscaleProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["tailscale.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Tailscale should be installed and running (``True``) or removed
    #: (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[TailscaleProvisionVars]) -> Deploy:
    """Install or remove Tailscale on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`TailscaleProvisionVars`
            per host (``resolve_vars(TailscaleProvisionVars,
            "tailscale.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            if family in SYSTEMD_FAMILIES:
                yield op(
                    files.download,
                    name="Download Tailscale installer",
                    src=TAILSCALE_INSTALL_URL,
                    dest=TAILSCALE_INSTALL_SCRIPT,
                    mode="0644",
                )
                result = yield act(
                    Shell,
                    command=TAILSCALE_INSTALL_COMMAND,
                    name="Install Tailscale",
                    sudo=True,
                )
                _check(host, TAILSCALE_INSTALL_COMMAND, result)
                yield op(
                    systemd.service,
                    name="Start the Tailscale daemon",
                    service=SYSTEMD_UNIT,
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install tailscale",
                    packages=ALPINE_TAILSCALE_PACKAGES,
                    doas=True,
                )
                yield op(
                    openrc.service,
                    name="Start the Tailscale daemon",
                    service=OPENRC_UNIT,
                    running=True,
                    enabled=True,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                systemd.service,
                name="Stop the Tailscale daemon",
                service=SYSTEMD_UNIT,
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                apt.packages,
                name="Remove tailscale",
                packages=APT_TAILSCALE_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the Tailscale apt source list",
                path=APT_SOURCES_PATH,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the Tailscale apt keyring",
                path=APT_KEYRING_PATH,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=STATE_CLEANUP_COMMAND,
                name="Remove Tailscale state and staged installer",
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                systemd.service,
                name="Stop the Tailscale daemon",
                service=SYSTEMD_UNIT,
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Remove tailscale",
                packages=TAILSCALE_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the Tailscale dnf repository",
                path=DNF_REPO_PATH,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=STATE_CLEANUP_COMMAND,
                name="Remove Tailscale state and staged installer",
                sudo=True,
            )
        else:
            yield op(
                openrc.service,
                name="Stop the Tailscale daemon",
                service=OPENRC_UNIT,
                running=False,
                enabled=False,
                doas=True,
            )
            yield op(
                apk.packages,
                name="Remove tailscale",
                packages=ALPINE_TAILSCALE_PACKAGES,
                present=False,
                doas=True,
            )
            result = yield act(
                Shell,
                command=STATE_CLEANUP_COMMAND,
                name="Remove Tailscale state and staged installer",
                doas=True,
            )
        _check(host, STATE_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["TailscaleProvisionVars", "provision"]
