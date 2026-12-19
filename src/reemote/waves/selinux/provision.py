# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision SELinux tooling on RedHat hosts.

This is the wave form of ``examples/modules/selinux/provision_selinux.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`SelinuxProvisionVars` role variables, gathers the host's installed
``dnf`` packages to find which tooling packages it is adding, and yields
``dnf.packages`` plus a host-side marker when it installed any package itself.
``run_waves`` applies each request before pulling the next, so the package
request lands before the marker is written.

Provisioning installs the distribution's SELinux administration set with
``dnf.packages`` under ``sudo``: ``policycoreutils``, ``libselinux-utils``,
``policycoreutils-python-utils``, ``policycoreutils-devel``, ``checkpolicy``
and ``grub2-tools``. The marker file records only the packages that were
missing before the run, so teardown can remove exactly that delta and preserve
a package the demo image already carried. The module does not enable, disable
or relabel SELinux itself; the examples read and restore the host's mode and
configuration themselves.

Deprovisioning reads the marker text first, removes only the recorded packages
with ``dnf.packages(present=False)``, and then deletes the marker. A host with
no marker (or an empty one) is left untouched.

Target family is ``RedHat`` only: Ubuntu and Alpine images ship SELinux disabled
and without the policy tooling. A host outside that family returns before its
first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import dnf, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("RedHat",)

#: The packages providing every SELinux command the examples drive. A
#: module-level tuple, so the request kwargs stay hashable and identical in the
#: two deploy phases.
SELINUX_PACKAGES = (
    "checkpolicy",
    "grub2-tools",
    "libselinux-utils",
    "policycoreutils",
    "policycoreutils-devel",
    "policycoreutils-python-utils",
)

#: The host-side marker left by a provisioning run that installed packages
#: itself. Its content lists the packages that were missing before the run, so
#: teardown removes exactly that delta and preserves pre-existing packages.
MARKER_PATH = "/var/lib/reemote-selinux-installed"


class SelinuxProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["selinux.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the SELinux tooling should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def _marker_content(packages: tuple[str, ...]) -> str:
    """Render the package list written to :data:`MARKER_PATH`."""
    return "".join(f"{name}\n" for name in packages)


def _parse_marker(text: Any) -> tuple[str, ...]:
    """Parse the package list written to :data:`MARKER_PATH`.

    An absent or empty marker (or one that is not text) reads as no recorded
    packages, so teardown leaves the host untouched.
    """
    if not isinstance(text, str) or not text:
        return ()
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def provision(v: VarsSet[SelinuxProvisionVars]) -> Deploy:
    """Install or remove the SELinux tooling on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`SelinuxProvisionVars`
            per host (``resolve_vars(SelinuxProvisionVars,
            "selinux.provision", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            packages = yield fact(
                dnf.DnfPackages,
                name="Read installed DNF packages",
            )
            installed = _installed_names(packages)
            missing = tuple(
                name for name in SELINUX_PACKAGES if name not in installed
            )
            yield op(
                dnf.packages,
                name="Install SELinux tooling",
                packages=SELINUX_PACKAGES,
                sudo=True,
            )
            if missing:
                yield op(
                    files.install,
                    name="Record provisioning-installed SELinux tooling",
                    content=_marker_content(missing),
                    dest=MARKER_PATH,
                    mode="0644",
                    sudo=True,
                )
            return

        marker = yield fact(
            files.FileContents,
            MARKER_PATH,
            name="Read the SELinux tooling provisioning marker",
        )
        recorded = _parse_marker(marker)
        if not recorded:
            return
        yield op(
            dnf.packages,
            name="Remove provisioning-installed SELinux tooling",
            packages=recorded,
            present=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the SELinux tooling provisioning marker",
            path=MARKER_PATH,
            present=False,
            sudo=True,
        )

    return deploy


__all__ = ["SelinuxProvisionVars", "provision"]
