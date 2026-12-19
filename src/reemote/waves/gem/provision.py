# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Ruby and RubyGems on supported Linux families.

This is the wave form of ``examples/modules/gem/provision_gem.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`GemProvisionVars` role variables and yields the family's package
request. ``run_waves`` applies each request before pulling the next, so nothing
after it plans against a host whose ``gem`` is not yet installed.

Every distribution ships the ``gem`` client inside its Ruby package set, but
under a different name and with a different split. Ubuntu's deb is
``ruby-rubygems`` (the historical ``rubygems`` name has no installation
candidate on ``noble``), Enterprise Linux's RPM is ``rubygems``, and Alpine has
no separate rubygems package at all -- there the ``ruby`` apk itself owns
``/usr/bin/gem``. Each name depends on (or is) the ``ruby`` interpreter, so the
one ``*.packages`` request brings both the runtime and the client the module's
commands and facts need. The examples install pure-Ruby gems with no native
extensions, so the lightweight runtime is sufficient and no compiler toolchain
is installed here.

Deprovisioning reverses exactly that installation: the same package set with
``present=False`` (and ``purge=True`` on Ubuntu), fact-gated on the same
installed-packages fact the installer rode, so a host that never gained the
package plans no change. Gems the examples installed into the system gem tree
disappear with the package's own payload directories; user-scoped and
relocated trees are the examples' responsibility.

Ubuntu and RedHat escalate with ``sudo``, which reaches the root-owned package
database. Stock Alpine ships no ``sudo`` at all -- ``sudo apk add`` would die
with ``sh: sudo: not found`` before reaching ``apk`` -- so its request is
flagged ``doas=True`` and the driver runs the passwordless ``doas -n`` that the
host's ``/etc/doas.conf`` allows.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apk, apt, dnf
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The Ubuntu deb that puts ``gem`` (and the ``ruby`` interpreter it depends
#: on) on the PATH. A module-level tuple, so the request kwargs stay hashable.
UBUNTU_GEM_PACKAGES = ("ruby-rubygems",)

#: The Enterprise Linux RPM that owns ``/usr/bin/gem`` and pulls
#: ``ruby``/``ruby-libs`` from AppStream.
REDHAT_GEM_PACKAGES = ("rubygems",)

#: The Alpine apk that ships ``/usr/bin/gem``: Alpine folds RubyGems into the
#: interpreter package, so a ``ruby-rubygems`` name does not exist there.
ALPINE_GEM_PACKAGES = ("ruby",)


class GemProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["gem.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Ruby and RubyGems should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def provision(v: VarsSet[GemProvisionVars]) -> Deploy:
    """Install or remove Ruby and RubyGems on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`GemProvisionVars` per
            host (``resolve_vars(GemProvisionVars, "gem.provision",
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
                    name="Install ruby-rubygems",
                    packages=UBUNTU_GEM_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install rubygems",
                    packages=REDHAT_GEM_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install ruby",
                    packages=ALPINE_GEM_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove ruby-rubygems",
                packages=UBUNTU_GEM_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove rubygems",
                packages=REDHAT_GEM_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove ruby",
                packages=ALPINE_GEM_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["GemProvisionVars", "provision"]