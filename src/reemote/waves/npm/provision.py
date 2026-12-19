# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Node.js and npm on supported Linux families.

This is the wave form of ``examples/modules/npm/provision_npm.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`NpmProvisionVars` role variables and yields the family's package
requests. ``run_waves`` applies each request before pulling the next, so the
Ubuntu runtime lands before the probe runs and the client deb lands only on
hosts the probe found without an ``npm``.

The two families split the client differently. Enterprise Linux ships the
runtime and the client as two AppStream RPMs (``nodejs`` and ``npm``), so the
RedHat branch asks for both in one ``dnf.packages`` request. Ubuntu's own
``nodejs`` deb ships the ``node`` binary only while the NodeSource build owns
``/usr/bin/npm`` and conflicts with the distro ``npm`` deb, so the Ubuntu
branch installs ``nodejs`` first, then yields an unprivileged
``command -v npm || true`` shell probe and asks for the separate ``npm`` deb
only when the probe prints nothing.

Deprovisioning reverses the installation with ``present=False`` (and
``purge=True`` on Ubuntu): the Ubuntu removal set is the union of both Ubuntu
install sets, so no probe is needed -- removing a name the host never had is a
fact-gated no-op on the installed-packages fact.

Target families are ``Ubuntu`` and ``RedHat``. The npm examples guard
themselves to those two families, so the ``Alpine`` family is deliberately
absent and needs no npm installed; a host outside the supported families
returns before its first yield and is never contacted.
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

#: The Ubuntu package that puts ``node`` on the PATH. Whether that also brings
#: ``npm`` depends on which build the host resolves, so the probe decides.
UBUNTU_NPM_PACKAGES = ("nodejs",)

#: Ubuntu's own client deb, for hosts whose runtime build does not carry it.
UBUNTU_NPM_CLIENT_PACKAGES = ("npm",)

#: The two Enterprise Linux AppStream RPMs, asked for together in one request.
REDHAT_NPM_PACKAGES = ("nodejs", "npm")

#: Union of everything the Ubuntu branches can install; removing a name the
#: host never had is a fact-gated no-op, so teardown needs no probe.
UBUNTU_REMOVED_PACKAGES = UBUNTU_NPM_PACKAGES + UBUNTU_NPM_CLIENT_PACKAGES

#: Ask the host whether it already has an ``npm``. Run unprivileged through an
#: ``act(Shell, ...)`` barrier; ``|| true`` makes a missing client report as
#: exit 0 with empty stdout rather than a failed action.
NPM_PROBE_COMMAND = "sh -c 'command -v npm || true'"


class NpmProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["npm.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Node.js and npm should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[NpmProvisionVars]) -> Deploy:
    """Install or remove Node.js and npm on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`NpmProvisionVars` per
            host (``resolve_vars(NpmProvisionVars, "npm.provision",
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
                    name="Install nodejs",
                    packages=UBUNTU_NPM_PACKAGES,
                    sudo=True,
                )
                result = yield act(
                    Shell,
                    command=NPM_PROBE_COMMAND,
                    name="Probe for npm",
                )
                _check(host, NPM_PROBE_COMMAND, result)
                if not result["stdout"].strip():
                    yield op(
                        apt.packages,
                        name="Install npm",
                        packages=UBUNTU_NPM_CLIENT_PACKAGES,
                        sudo=True,
                    )
            else:
                yield op(
                    dnf.packages,
                    name="Install nodejs and npm",
                    packages=REDHAT_NPM_PACKAGES,
                    sudo=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove nodejs and npm",
                packages=UBUNTU_REMOVED_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove nodejs and npm",
                packages=REDHAT_NPM_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["NpmProvisionVars", "provision"]
