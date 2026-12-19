# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision pip's virtualenv tooling on supported Linux families.

This is the wave form of ``examples/modules/pip/provision_pip.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`PipProvisionVars` role variables, then yields the family's package
requests. ``run_waves`` applies each request before pulling the next, so the
``DnfPackages`` preflight on Enterprise Linux settles whether EPEL is missing
before the EPEL request, the marker write and the tools transaction are
yielded.

Target families are ``Ubuntu`` and ``RedHat``. The pip examples guard
themselves to those two families, so the ``Alpine`` family is deliberately
absent and needs no pip tooling; a host outside the supported families returns
before its first yield and is never contacted.

RedHat enables EPEL only when no installed package name starts with
``epel-release`` (AlmaLinux 10 altarch preinstalls
``epel-release-almalinux-altarch`` and has no ``epel-release`` candidate), and
drops ``/var/lib/reemote-pip-epel`` when it installed EPEL itself. Teardown
removes ``python3-virtualenv`` and removes EPEL plus the marker only when the
marker preflight found the record this wave wrote, so a pre-existing EPEL is
preserved; ``python3-pip-wheel`` is deliberately kept installed because it is
the base interpreter's wheel package.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt, dnf, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The Ubuntu packages: the stdlib ensurepip wheel and the standalone
#: virtualenv tool.
UBUNTU_PACKAGES = ("python3-venv", "python3-virtualenv")

#: The RedHat packages: the base-repository ensurepip wheel and the EPEL
#: virtualenv tool, whose build needs ``python3-wheel-wheel`` from the disabled
#: crb repo, enabled additively through ``enable_repos``.
REDHAT_PACKAGES = ("python3-pip-wheel", "python3-virtualenv")
REDHAT_REPOS = ("crb",)

#: The RedHat package this wave removes again on teardown. ``python3-pip-wheel``
#: is deliberately kept installed even when the wave installed it, because it
#: is the base interpreter's wheel package.
REDHAT_REMOVE_PACKAGES = ("python3-virtualenv",)

#: On RedHat the virtualenv tool lives in EPEL, enabled via ``epel-release``.
EPEL_PACKAGES = ("epel-release",)

#: Marker dropped when this wave installed EPEL itself, so deprovisioning can
#: remove EPEL again while preserving an EPEL that pre-dated provisioning.
EPEL_STATE_PATH = "/var/lib/reemote-pip-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_pip\n"


class PipProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["pip.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether pip's virtualenv tooling should be installed (``True``) or
    #: removed (``False``).
    present: bool = True


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def provision(v: VarsSet[PipProvisionVars]) -> Deploy:
    """Install or remove pip's virtualenv tooling on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`PipProvisionVars` per
            host (``resolve_vars(PipProvisionVars, "pip.provision",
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
                    name="Install python3-venv and python3-virtualenv",
                    packages=UBUNTU_PACKAGES,
                    sudo=True,
                )
            else:
                packages = yield fact(
                    dnf.DnfPackages,
                    name="Read installed DNF packages",
                )
                installed = _installed_names(packages)
                epel_was_missing = not any(
                    name.startswith("epel-release") for name in installed
                )
                if epel_was_missing:
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                    yield op(
                        files.install,
                        name="Record the provisioning-installed EPEL repository",
                        content=EPEL_STATE_CONTENT,
                        dest=EPEL_STATE_PATH,
                        mode="0644",
                        sudo=True,
                    )
                yield op(
                    dnf.packages,
                    name="Install python3-pip-wheel and python3-virtualenv",
                    packages=REDHAT_PACKAGES,
                    enable_repos=REDHAT_REPOS,
                    sudo=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove python3-venv and python3-virtualenv",
                packages=UBUNTU_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            marker = yield fact(
                files.File,
                EPEL_STATE_PATH,
                name="Read the EPEL provisioning marker",
            )
            yield op(
                dnf.packages,
                name="Remove python3-virtualenv",
                packages=REDHAT_REMOVE_PACKAGES,
                present=False,
                sudo=True,
            )
            if isinstance(marker, dict):
                yield op(
                    dnf.packages,
                    name="Remove the provisioning-installed EPEL repository",
                    packages=EPEL_PACKAGES,
                    present=False,
                    sudo=True,
                )
                yield op(
                    files.file,
                    name="Remove the EPEL provisioning marker",
                    path=EPEL_STATE_PATH,
                    present=False,
                    sudo=True,
                )

    return deploy


__all__ = ["PipProvisionVars", "provision"]
