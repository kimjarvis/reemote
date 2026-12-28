# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Fluent Bit on supported Linux families.

This is the wave form of ``examples/modules/fluent_bit/provision_fluent_bit.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`FluentBitProvisionVars` role variables and yields the family's
repository, package and service requests.

Target families are ``Ubuntu`` and ``RedHat``. Fluent Bit publishes official
packages for Ubuntu and the Red Hat family (RHEL/CentOS Stream, alongside
AlmaLinux and Rocky Linux) and does not list Alpine: an Alpine package has only
appeared in Alpine's ``edge/testing`` community repository and Alpine uses musl
libc rather than glibc, so it is not a supported Linux package target. A host
outside those families returns before its first yield and is never contacted.

The two supported families reach Fluent Bit differently. On Enterprise Linux
the package lives in EPEL, so the RedHat deploy enables ``epel-release`` first
and then installs Fluent Bit through ``fluent_bit.install``. On Ubuntu no
Ubuntu archive carries ``fluent-bit`` and the vendor's own APT repository is
keyed by release codename, so the Ubuntu deploy opens with a
``server.LinuxDistribution`` barrier, writes the vendor deb822 file and keyring
with ``apt.sources_file``, and then installs Fluent Bit through
``fluent_bit.install``. ``run_waves`` applies each request before pulling the
next, so the repository steps land before the install.

Deprovisioning stops and disables the ``fluent-bit`` unit while the package
still owns it, removes the package through ``fluent_bit.install`` with
``present=False``, and then, on Ubuntu only, removes the vendor repository and
its ``signed_by`` keyring. The EPEL ``epel-release`` package installed on RedHat
is deliberately left in place: it is the distribution's own repository
configuration, not this wave's payload.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt, dnf, fluent_bit, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The EPEL repository-release package, enabled on Enterprise Linux before Fluent
#: Bit so the binary resolves there on a bare EL9/EL10 host.
EPEL_PACKAGES = ("epel-release",)

#: The vendor's APT repository, which no Ubuntu archive replaces: Fluent Bit
#: publishes its own deb tree per Ubuntu release under
#: ``packages.fluentbit.io/ubuntu/<codename>`` with the codename repeated as the
#: suite. ``apt.sources_file`` writes the deb822 file and, because its
#: ``signed_by`` is an ``https`` URL, fetches the vendor's armored key
#: control-side and installs it as the keyring the file references.
APT_REPO_FILENAME = "fluentbit"
APT_REPO_URI_TEMPLATE = "https://packages.fluentbit.io/ubuntu/{codename}"
APT_REPO_COMPONENTS = ("main",)
REPO_KEY_URL = "https://packages.fluentbit.io/fluentbit.key"

#: The systemd unit the package owns, stopped before removal.
SERVICE_NAME = "fluent-bit"


class FluentBitProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["fluent_bit.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Fluent Bit should be installed (``True``) or removed (``False``).
    present: bool = True


def _ubuntu_codename(info: dict[str, Any], host_name: str) -> str:
    """The release codename a host's ``LinuxDistribution`` read reports.

    ``server.LinuxDistribution`` parses ``/etc/os-release`` into
    ``release_meta``, where Ubuntu carries ``VERSION_CODENAME`` (``noble`` on
    24.04, ``resolute`` on 26.04) -- the same string the vendor's own
    ``add-apt-repository`` instruction asks a user to substitute. A missing
    codename is raised rather than passed on as the empty suite it would become:
    apt rejects a source file with no suite.
    """
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    if not codename:
        raise ValueError(
            f"{host_name}: no VERSION_CODENAME in the distribution facts "
            f"(release_meta={info.get('release_meta')!r}); the Fluent Bit "
            "vendor repository is keyed by Ubuntu release codename"
        )
    return str(codename)


def provision(v: VarsSet[FluentBitProvisionVars]) -> Deploy:
    """Install or remove Fluent Bit on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`FluentBitProvisionVars`
            per host (``resolve_vars(FluentBitProvisionVars,
            "fluent_bit.provision", inventory)``).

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
                info = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                codename = _ubuntu_codename(info, host.name)
                yield op(
                    apt.sources_file,
                    name="Add the Fluent Bit repository",
                    filename=APT_REPO_FILENAME,
                    types=("deb",),
                    uris=(APT_REPO_URI_TEMPLATE.format(codename=codename),),
                    suites=(codename,),
                    components=APT_REPO_COMPONENTS,
                    signed_by=REPO_KEY_URL,
                    update_cache=True,
                    sudo=True,
                )
                yield op(
                    fluent_bit.install,
                    name="Install Fluent Bit",
                    sudo=True,
                )
            else:
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                if not epel_repo_configured(repos):
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                yield op(
                    fluent_bit.install,
                    name="Install Fluent Bit",
                    sudo=True,
                )
            return

        yield op(
            fluent_bit.service,
            name="Stop and disable Fluent Bit",
            service=SERVICE_NAME,
            running=False,
            enabled=False,
            sudo=True,
        )
        yield op(
            fluent_bit.install,
            name="Remove Fluent Bit",
            present=False,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.sources_file,
                name="Remove the Fluent Bit repository",
                filename=APT_REPO_FILENAME,
                signed_by=REPO_KEY_URL,
                present=False,
                update_cache=True,
                sudo=True,
            )

    return deploy


__all__ = ["FluentBitProvisionVars", "provision"]
