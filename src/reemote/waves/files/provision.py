# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the supporting tool for the files module examples.

This is the wave form of ``examples/modules/files/provision_files.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`FilesProvisionVars` role variables and yields the family's ``curl``
package request. The reemote ``files`` module drives files, transfers and
archives but deliberately does not install the external command-line tools
some of its operations shell out to: ``files.download`` lets the target fetch
a URL itself with ``curl`` (or ``wget``), so it needs an HTTP client on the
host. ``tar`` is not provisioned because every supported family ships it in
its base image.

RedHat is left untouched in both directions: ``rpm`` itself requires the
``curl`` package, so it ships in every RedHat-family base image and removing
it would break ``dnf``/``rpm``. An inventory entry of any other family is left
alone entirely.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``; the package is
installed and removed only on ``Ubuntu`` and ``Alpine``. Ubuntu escalates with
``sudo``; stock Alpine ships no ``sudo`` and uses passwordless ``doas``.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Families whose package managers provision/remove the supporting curl
#: package. RedHat is excluded: rpm requires curl, so it ships in the base
#: image and cannot be removed without breaking dnf/rpm.
PROVISIONED_FAMILIES = ("Ubuntu", "Alpine")

#: The supporting tool the examples rely on: an HTTP client for
#: ``files.download``. Module-level tuples keep the request kwargs hashable
#: and identical in the prepare and apply phases.
UBUNTU_PACKAGES = ("curl",)
ALPINE_PACKAGES = ("curl",)


class FilesProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["files.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether curl should be installed (``True``) or removed (``False``).
    present: bool = True


def provision(v: VarsSet[FilesProvisionVars]) -> Deploy:
    """Install or remove curl on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`FilesProvisionVars` per
            host (``resolve_vars(FilesProvisionVars, "files.provision",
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
                    name="Install curl",
                    packages=UBUNTU_PACKAGES,
                    sudo=True,
                )
            elif family == "Alpine":
                yield op(
                    apk.packages,
                    name="Install curl",
                    packages=ALPINE_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove curl",
                packages=UBUNTU_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "Alpine":
            yield op(
                apk.packages,
                name="Remove curl",
                packages=ALPINE_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["FilesProvisionVars", "provision"]
