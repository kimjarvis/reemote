# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision nftables on supported Linux families.

This is the wave form of ``examples/modules/nftables/provision_nftables.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`NftablesProvisionVars` role variables, gathers the family's
installed-packages fact to decide whether provisioning is adding the package,
and yields the package request plus a host-side marker when it installed
``nftables`` itself. ``run_waves`` applies each request before pulling the next,
so the package request lands before the marker is written.

Provisioning installs only the ``nftables`` package and deliberately does not
enable or start the distribution's ``nftables`` service: the shipped rulesets
can sever remote management, and the examples manage ephemeral tables in a
dedicated table. Teardown reads the marker file first and removes the package
(and the marker) only where provisioning installed it, leaving a pre-existing
package intact.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The package owning the ``nft`` binary on every supported family. A
#: module-level tuple keeps the request kwargs hashable and identical in the
#: prepare and apply phases.
NFTABLES_PACKAGES = ("nftables",)

#: The host-side marker left by a provisioning run that installed ``nftables``
#: itself. Teardown removes the package only when this marker exists, so a
#: base-image-owned or firewalld-owned package is preserved; the marker is
#: removed with the package.
MARKER_PATH = "/var/lib/reemote-nftables-installed"
MARKER_CONTENT = "nftables was installed by provision_nftables\n"


class NftablesProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["nftables.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether nftables should be installed (``True``) or removed (``False``).
    present: bool = True


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def provision(v: VarsSet[NftablesProvisionVars]) -> Deploy:
    """Install or remove nftables on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`NftablesProvisionVars`
            per host (``resolve_vars(NftablesProvisionVars,
            "nftables.provision", inventory)``).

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
                packages = yield fact(
                    apt.AptPackages,
                    name="Read installed APT packages",
                )
                was_missing = "nftables" not in _installed_names(packages)
                yield op(
                    apt.packages,
                    name="Install nftables",
                    packages=NFTABLES_PACKAGES,
                    sudo=True,
                )
                if was_missing:
                    yield op(
                        files.install,
                        name="Record provisioning-installed nftables",
                        content=MARKER_CONTENT,
                        dest=MARKER_PATH,
                        mode="0644",
                        sudo=True,
                    )
            elif family == "RedHat":
                packages = yield fact(
                    dnf.DnfPackages,
                    name="Read installed DNF packages",
                )
                was_missing = "nftables" not in _installed_names(packages)
                yield op(
                    dnf.packages,
                    name="Install nftables",
                    packages=NFTABLES_PACKAGES,
                    sudo=True,
                )
                if was_missing:
                    yield op(
                        files.install,
                        name="Record provisioning-installed nftables",
                        content=MARKER_CONTENT,
                        dest=MARKER_PATH,
                        mode="0644",
                        sudo=True,
                    )
            else:
                packages = yield fact(
                    apk.ApkInstalledPackages,
                    name="Read installed APK packages",
                )
                was_missing = "nftables" not in _installed_names(packages)
                yield op(
                    apk.packages,
                    name="Install nftables",
                    packages=NFTABLES_PACKAGES,
                    doas=True,
                )
                if was_missing:
                    yield op(
                        files.install,
                        name="Record provisioning-installed nftables",
                        content=MARKER_CONTENT,
                        dest=MARKER_PATH,
                        mode="0644",
                        doas=True,
                    )
            return

        marker = yield fact(
            files.File,
            MARKER_PATH,
            name="Read the nftables provisioning marker",
        )
        if not isinstance(marker, dict):
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove provisioning-installed nftables",
                packages=NFTABLES_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the nftables provisioning marker",
                path=MARKER_PATH,
                present=False,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove provisioning-installed nftables",
                packages=NFTABLES_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the nftables provisioning marker",
                path=MARKER_PATH,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove provisioning-installed nftables",
                packages=NFTABLES_PACKAGES,
                present=False,
                doas=True,
            )
            yield op(
                files.file,
                name="Remove the nftables provisioning marker",
                path=MARKER_PATH,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["NftablesProvisionVars", "provision"]
