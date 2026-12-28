# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision CrowdSec on supported Linux families.

This is the wave form of ``examples/modules/crowdsec/provision_crowdsec.py``.
The wave reads its per-host ``present`` flag and ``lapi_listen`` address from
the resolved :class:`CrowdSecProvisionVars` role variables, yields the
family's repository and package requests, then converges the wave-owned LAPI
drop-in ``/etc/crowdsec/config.yaml.d/reemote-lapi.yaml`` and the systemd
unit. ``run_waves`` applies each request before pulling the next, so the
repository steps land before the install and the package install lands before
the drop-in write and service start.

A non-default ``lapi_listen`` writes the drop-in and restarts the unit only
when its content changes; at the default a stale wave-owned drop-in is removed
and the unit restarted, while a host without one is left untouched. Teardown
always removes the drop-in, whatever ``lapi_listen`` resolves to.

Target families are ``Ubuntu`` and ``RedHat``. CrowdSec publishes packages for
deb and rpm systems through packagecloud and documents no Alpine repository, so
Alpine is excluded; a host outside the supported families returns before its
first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import apt, dnf, files, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The Security Engine package, named identically in both vendors' repositories.
CROWDSEC_PACKAGES = ("crowdsec",)

#: The vendor's repository-signing key, served ASCII-armored for the apt side.
REPO_KEY_URL = "https://packagecloud.io/crowdsec/crowdsec/gpgkey"

#: packagecloud's package-signing keys, needed by dnf's RPM signature check.
PACKAGE_KEY_URLS = (
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-C822EDD6B39954A1.pub.gpg",
    "https://packagecloud.io/crowdsec/crowdsec/gpgkey/crowdsec-crowdsec-FED78314A2468CCF.pub.gpg",
)

#: The deb822 repository's identity, shared by install and removal.
APT_REPO_FILENAME = "crowdsec-crowdsec"
APT_REPO_URI = "https://packagecloud.io/crowdsec/crowdsec/any"
APT_REPO_SUITE = "any"
APT_REPO_COMPONENTS = ("main",)

#: The repo-named keyring the URL ``signed_by`` installs under /etc/apt/keyrings.
APT_KEYRING_PATH = f"/etc/apt/keyrings/{APT_REPO_FILENAME}.asc"

#: The same repository in dnf's grammar; the metadata key and both
#: package-signing keys travel together in the single ``gpgkey`` string.
DNF_REPO_ID = "crowdsec_crowdsec"
DNF_REPO_BASEURL = "https://packagecloud.io/crowdsec/crowdsec/rpm_any/rpm_any/$basearch"
DNF_REPO_GPGKEY = " ".join((REPO_KEY_URL, *PACKAGE_KEY_URLS))

#: The unit the package installs; the Local API and log processor share it.
SERVICE_NAME = "crowdsec"

#: The packaged LAPI listen address; at the default a stale wave-owned drop-in
#: is removed rather than written.
DEFAULT_LAPI_LISTEN = "127.0.0.1:8080"

#: The CrowdSec config drop-in that overrides ``api.server.listen_uri``.
LAPI_DROPIN_PATH = "/etc/crowdsec/config.yaml.d/reemote-lapi.yaml"


class CrowdSecProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["crowdsec.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether CrowdSec should be installed (``True``) or removed (``False``).
    present: bool = True

    #: The Local API listen address; the default converges the packaged
    #: configuration by removing any stale wave-owned drop-in.
    lapi_listen: str = DEFAULT_LAPI_LISTEN


def provision(v: VarsSet[CrowdSecProvisionVars]) -> Deploy:
    """Install or remove CrowdSec on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`CrowdSecProvisionVars` per
            host (``resolve_vars(CrowdSecProvisionVars, "crowdsec.provision",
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
                    apt.sources_file,
                    name="Add the CrowdSec repository",
                    filename=APT_REPO_FILENAME,
                    types="deb",
                    uris=APT_REPO_URI,
                    suites=APT_REPO_SUITE,
                    components=APT_REPO_COMPONENTS,
                    signed_by=REPO_KEY_URL,
                    update_cache=True,
                    sudo=True,
                )
                yield op(
                    apt.packages,
                    name="Install crowdsec",
                    packages=CROWDSEC_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    dnf.repo,
                    name="Add the CrowdSec repository",
                    src=DNF_REPO_ID,
                    baseurl=DNF_REPO_BASEURL,
                    description="CrowdSec repository",
                    gpgkey=DNF_REPO_GPGKEY,
                    repo_gpgcheck=True,
                    sudo=True,
                )
                yield op(
                    dnf.packages,
                    name="Install crowdsec",
                    packages=CROWDSEC_PACKAGES,
                    sudo=True,
                )
            content = None
            if hv.lapi_listen != DEFAULT_LAPI_LISTEN:
                content = (
                    "api:\n"
                    "  server:\n"
                    f"    listen_uri: {hv.lapi_listen}\n"
                )
            current = yield fact(
                files.FileContents,
                LAPI_DROPIN_PATH,
                name="Read the CrowdSec LAPI drop-in",
            )
            restart = False
            if content is None:
                if current is not None:
                    yield op(
                        files.file,
                        name="Remove the CrowdSec LAPI drop-in",
                        path=LAPI_DROPIN_PATH,
                        present=False,
                        sudo=True,
                    )
                    restart = True
            elif current != content:
                yield op(
                    files.install,
                    name="Write the CrowdSec LAPI drop-in",
                    content=content,
                    dest=LAPI_DROPIN_PATH,
                    mode="0644",
                    sudo=True,
                )
                restart = True
            yield op(
                systemd.service,
                name="Start the CrowdSec service",
                service=SERVICE_NAME,
                running=True,
                enabled=True,
                sudo=True,
                **({"restarted": True} if restart else {}),
            )
            return

        yield op(
            systemd.service,
            name="Stop and disable CrowdSec",
            service=SERVICE_NAME,
            running=False,
            enabled=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the CrowdSec LAPI drop-in",
            path=LAPI_DROPIN_PATH,
            present=False,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove crowdsec",
                packages=CROWDSEC_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            yield op(
                apt.sources_file,
                name="Remove the CrowdSec repository",
                filename=APT_REPO_FILENAME,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the CrowdSec keyring",
                path=APT_KEYRING_PATH,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove crowdsec",
                packages=CROWDSEC_PACKAGES,
                present=False,
                sudo=True,
            )
            yield op(
                dnf.repo,
                name="Remove the CrowdSec repository",
                src=DNF_REPO_ID,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["CrowdSecProvisionVars", "provision"]
