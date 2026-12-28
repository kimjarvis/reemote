# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Caddy on supported Linux families.

This is the wave form of ``examples/modules/caddy/provision_caddy.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`CaddyProvisionVars` role variables, gathers the package-fact
preflights that gate the index refresh and the EPEL marker, then yields the
family's package, repository, key, file and systemd requests.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted. Ubuntu releases
from 24.04 up install Caddy straight from the archive; older releases get the
vendor Cloudsmith APT repository first. RedHat installs ``epel-release`` first
only when no enabled ``epel`` repository is already configured, and records a
host marker when that repository was missing, so teardown removes only an EPEL
the wave added. A non-default listen port writes the wave's
Caddyfile and records a marker; on RedHat with SELinux enabled it also labels
that tcp port ``http_port_t`` before the Caddyfile reload so Caddy can bind it,
recording a marker only when the wave added the label. Returning to the
default port converges that marker-owned Caddyfile back to port 80 (and drops
a wave-added port label), and teardown removes both, while a packaged or
operator-owned Caddyfile or pre-existing port label is never touched. Alpine
installs through ``apk.packages`` because ``caddy.packages`` rejects
non-apt/dnf families.
"""

import io
from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.core import op
from reemote.hosts import Host
from reemote.modules import (
    apk,
    apt,
    caddy,
    dnf,
    files,
    openrc,
    selinux,
    server,
    systemd,
)
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The EPEL repository-release package, enabled on Enterprise Linux before Caddy
#: so the binary resolves on a bare EL9/EL10 host.
EPEL_PACKAGES = ("epel-release",)

#: Host-side record left when provisioning installed ``epel-release`` itself.
#: Teardown removes EPEL only when this marker exists, so a pre-existing EPEL is
#: preserved.
EPEL_STATE_PATH = "/var/lib/reemote-caddy-epel"
EPEL_STATE_CONTENT = "epel-release was installed by provision_caddy\n"

#: The Alpine community apk that owns the ``caddy`` executable.
CADDY_PACKAGES = ("caddy",)

#: The default listen port; at the default the packaged Caddyfile is left
#: untouched and only the unit's running/enabled state is converged.
DEFAULT_LISTEN_PORT = 80

#: The packaged Caddyfile the wave rewrites for a non-default listen port.
CADDYFILE_PATH = "/etc/caddy/Caddyfile"

#: Host-side record left when provisioning wrote its own Caddyfile. Default-
#: port convergence and teardown touch the Caddyfile only when this marker
#: exists, so a packaged or operator-owned Caddyfile is preserved.
CADDYFILE_STATE_PATH = "/var/lib/reemote-caddy-caddyfile"
CADDYFILE_STATE_CONTENT = "Caddyfile was written by provision_caddy\n"

#: The validator template ``files.install`` runs on the staged Caddyfile for
#: Alpine, matching the check ``caddy.config`` performs on the systemd
#: families. ``files.install`` substitutes the quoted spool path for
#: ``{spool}``.
CADDYFILE_VALIDATE = "caddy validate --config {spool} --adapter caddyfile"

#: The SELinux port type Caddy's domain may bind on RedHat, and the marker
#: recording a ``http_port_t`` tcp port label the wave itself added (its line
#: is the port number). Without the label an enforcing SELinux blocks Caddy
#: from binding a non-default port such as ``:8085`` (``bind: permission denied``).
SELINUX_PORT_TYPE = "http_port_t"
SELINUX_PORT_STATE_PATH = "/var/lib/reemote-caddy-selinux-port"

#: The first Ubuntu release whose own archive carries ``caddy``; older releases
#: get the vendor Cloudsmith repository instead.
UBUNTU_ARCHIVE_MAJOR = 24

# Snapshot of https://dl.cloudsmith.io/public/caddy/stable/gpg.key. ``apt.key``
# takes controller-side bytes, so keep one module-level stream for both
# execution phases. Update this snapshot if Caddy rotates its signing key.
_CADDY_KEY_ARMOR = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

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
=wl92
-----END PGP PUBLIC KEY BLOCK-----
"""
CADDY_KEY = io.BytesIO(_CADDY_KEY_ARMOR.encode("ascii"))

#: The key's long id, making the install idempotent through ``AptKeys``.
CADDY_KEYID = "155B6D79CA56EA34"

#: The vendor repository artifacts; teardown must match the install line
#: character-for-character because ``apt.repo`` identifies a repository by its
#: parsed ``src``.
CADDY_KEY_DEST = "caddy-stable.gpg"
CADDY_KEYRING_PATH = f"/etc/apt/keyrings/{CADDY_KEY_DEST}"
CADDY_REPO_SRC = (
    "deb [signed-by=/etc/apt/keyrings/caddy-stable.gpg] "
    "https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main"
)
CADDY_REPO_FILENAME = "caddy-stable"


class CaddyProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["caddy.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Caddy should be installed (``True``) or removed (``False``).
    present: bool = True

    #: TCP port a non-default deployment listens on; ``80`` leaves the
    #: packaged Caddyfile untouched.
    listen_port: int = DEFAULT_LISTEN_PORT


def _caddyfile_content(port: int) -> str:
    """The plain-HTTP Caddyfile the wave writes for a non-default port."""
    return f':{port} {{\n\trespond "Caddy provisioned by reemote"\n}}\n'


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` read.

    ``major`` arrives as ``"22.04"``-style text; an unreadable value returns
    ``0`` so the host lands in the vendor-repository group, which serves every
    release.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def _installed_names(packages: list[dict[str, Any]]) -> set[str]:
    """The package names from an installed-packages fact read."""
    return {package["name"] for package in packages}


def _parse_selinux_port(text: str | None) -> int | None:
    """The port number recorded in the SELinux label marker, or ``None``."""
    if text is None or not text.strip().isdigit():
        return None
    return int(text.strip())


def provision(v: VarsSet[CaddyProvisionVars]) -> Deploy:
    """Install or remove Caddy on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`CaddyProvisionVars` per
            host (``resolve_vars(CaddyProvisionVars, "caddy.provision",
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
                distro = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                packages = yield fact(
                    apt.AptPackages,
                    name="Read installed APT packages",
                )
                installed = _installed_names(packages)
                refresh_caddy_index = "caddy" not in installed
                if _ubuntu_major(distro) >= UBUNTU_ARCHIVE_MAJOR:
                    yield op(
                        caddy.packages,
                        name="Install Caddy",
                        update=refresh_caddy_index,
                        sudo=True,
                    )
                else:
                    yield op(
                        apt.key,
                        name="Add Caddy signing key",
                        src=CADDY_KEY,
                        dest=CADDY_KEY_DEST,
                        keyid=CADDY_KEYID,
                        sudo=True,
                    )
                    yield op(
                        apt.repo,
                        name="Add Caddy APT repository",
                        src=CADDY_REPO_SRC,
                        filename=CADDY_REPO_FILENAME,
                        sudo=True,
                    )
                    yield op(
                        caddy.packages,
                        name="Install Caddy",
                        update=refresh_caddy_index,
                        sudo=True,
                    )
                if hv.listen_port != DEFAULT_LISTEN_PORT:
                    yield op(
                        caddy.config,
                        name="Write the Caddyfile",
                        content=_caddyfile_content(hv.listen_port),
                        reload=True,
                        sudo=True,
                    )
                    yield op(
                        files.install,
                        name="Record the wave-managed Caddyfile",
                        content=CADDYFILE_STATE_CONTENT,
                        dest=CADDYFILE_STATE_PATH,
                        mode="0644",
                        sudo=True,
                    )
                else:
                    marker = yield fact(
                        files.File,
                        CADDYFILE_STATE_PATH,
                        name="Read the Caddyfile provisioning marker",
                    )
                    if isinstance(marker, dict):
                        yield op(
                            caddy.config,
                            name="Write the Caddyfile",
                            content=_caddyfile_content(DEFAULT_LISTEN_PORT),
                            reload=True,
                            sudo=True,
                        )
                yield op(
                    systemd.service,
                    name="Start and enable Caddy",
                    service="caddy",
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            elif family == "RedHat":
                packages = yield fact(
                    dnf.DnfPackages,
                    name="Read installed DNF packages",
                )
                installed = _installed_names(packages)
                refresh_caddy_index = "caddy" not in installed
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                epel_was_missing = not epel_repo_configured(repos)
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
                    caddy.packages,
                    name="Install Caddy",
                    update=refresh_caddy_index,
                    sudo=True,
                )
                port_marker_text = yield fact(
                    files.FileContents,
                    SELINUX_PORT_STATE_PATH,
                    name="Read the SELinux port provisioning marker",
                )
                recorded_port = _parse_selinux_port(port_marker_text)
                if hv.listen_port != DEFAULT_LISTEN_PORT:
                    mode = yield fact(
                        selinux.Mode,
                        name="Read the SELinux mode",
                    )
                    if mode["mode"] != "disabled":
                        if (
                            recorded_port is not None
                            and recorded_port != hv.listen_port
                        ):
                            yield op(
                                selinux.port,
                                name="Remove the previous SELinux port label",
                                protocol="tcp",
                                port_num=recorded_port,
                                present=False,
                                sudo=True,
                            )
                            recorded_port = None
                        port_labels = yield fact(
                            selinux.SEPorts,
                            name="Read the SELinux port labels",
                        )
                        current_label = port_labels.get("tcp", {}).get(
                            hv.listen_port, ""
                        )
                        # Label before ``caddy.config`` reloads/starts Caddy.
                        yield op(
                            selinux.port,
                            name="Label the Caddy listen port for SELinux",
                            protocol="tcp",
                            port_num=hv.listen_port,
                            se_type=SELINUX_PORT_TYPE,
                            sudo=True,
                        )
                        if (
                            recorded_port is None
                            and current_label != SELINUX_PORT_TYPE
                        ):
                            yield op(
                                files.install,
                                name="Record the wave-managed SELinux port label",
                                content=f"{hv.listen_port}\n",
                                dest=SELINUX_PORT_STATE_PATH,
                                mode="0644",
                                sudo=True,
                            )
                elif recorded_port is not None:
                    yield op(
                        selinux.port,
                        name="Remove the previous SELinux port label",
                        protocol="tcp",
                        port_num=recorded_port,
                        present=False,
                        sudo=True,
                    )
                    yield op(
                        files.file,
                        name="Remove the SELinux port provisioning marker",
                        path=SELINUX_PORT_STATE_PATH,
                        present=False,
                        sudo=True,
                    )
                if hv.listen_port != DEFAULT_LISTEN_PORT:
                    yield op(
                        caddy.config,
                        name="Write the Caddyfile",
                        content=_caddyfile_content(hv.listen_port),
                        reload=True,
                        sudo=True,
                    )
                    yield op(
                        files.install,
                        name="Record the wave-managed Caddyfile",
                        content=CADDYFILE_STATE_CONTENT,
                        dest=CADDYFILE_STATE_PATH,
                        mode="0644",
                        sudo=True,
                    )
                else:
                    marker = yield fact(
                        files.File,
                        CADDYFILE_STATE_PATH,
                        name="Read the Caddyfile provisioning marker",
                    )
                    if isinstance(marker, dict):
                        yield op(
                            caddy.config,
                            name="Write the Caddyfile",
                            content=_caddyfile_content(DEFAULT_LISTEN_PORT),
                            reload=True,
                            sudo=True,
                        )
                yield op(
                    systemd.service,
                    name="Start and enable Caddy",
                    service="caddy",
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install Caddy",
                    packages=CADDY_PACKAGES,
                    doas=True,
                )
                changed = False
                if hv.listen_port != DEFAULT_LISTEN_PORT:
                    content = _caddyfile_content(hv.listen_port)
                    current = yield fact(
                        files.FileContents,
                        CADDYFILE_PATH,
                        name="Read the Caddyfile",
                    )
                    changed = current != content
                    if changed:
                        yield op(
                            files.install,
                            name="Write the Caddyfile",
                            content=content,
                            dest=CADDYFILE_PATH,
                            mode="0644",
                            validate=CADDYFILE_VALIDATE,
                            doas=True,
                        )
                    yield op(
                        files.install,
                        name="Record the wave-managed Caddyfile",
                        content=CADDYFILE_STATE_CONTENT,
                        dest=CADDYFILE_STATE_PATH,
                        mode="0644",
                        doas=True,
                    )
                else:
                    marker = yield fact(
                        files.File,
                        CADDYFILE_STATE_PATH,
                        name="Read the Caddyfile provisioning marker",
                    )
                    if isinstance(marker, dict):
                        content = _caddyfile_content(DEFAULT_LISTEN_PORT)
                        current = yield fact(
                            files.FileContents,
                            CADDYFILE_PATH,
                            name="Read the Caddyfile",
                        )
                        changed = current != content
                        if changed:
                            yield op(
                                files.install,
                                name="Write the Caddyfile",
                                content=content,
                                dest=CADDYFILE_PATH,
                                mode="0644",
                                validate=CADDYFILE_VALIDATE,
                                doas=True,
                            )
                service_kwargs = {"restarted": True} if changed else {}
                yield op(
                    openrc.service,
                    name="Start and enable Caddy",
                    service="caddy",
                    running=True,
                    enabled=True,
                    doas=True,
                    **service_kwargs,
                )
            return

        if family == "Ubuntu":
            marker = yield fact(
                files.File,
                CADDYFILE_STATE_PATH,
                name="Read the Caddyfile provisioning marker",
            )
            yield op(
                systemd.service,
                name="Stop and disable caddy",
                service="caddy",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                caddy.packages,
                name="Remove Caddy",
                present=False,
                sudo=True,
            )
            if isinstance(marker, dict):
                yield op(
                    files.file,
                    name="Remove the Caddyfile",
                    path=CADDYFILE_PATH,
                    present=False,
                    sudo=True,
                )
                yield op(
                    files.file,
                    name="Remove the Caddyfile provisioning marker",
                    path=CADDYFILE_STATE_PATH,
                    present=False,
                    sudo=True,
                )
            yield op(
                apt.repo,
                name="Remove the Caddy APT repository",
                src=CADDY_REPO_SRC,
                filename=CADDY_REPO_FILENAME,
                present=False,
                sudo=True,
            )
            yield op(
                files.file,
                name="Remove the Caddy signing keyring",
                path=CADDY_KEYRING_PATH,
                present=False,
                sudo=True,
            )
        elif family == "RedHat":
            marker = yield fact(
                files.File,
                EPEL_STATE_PATH,
                name="Read the EPEL provisioning marker",
            )
            caddyfile_marker = yield fact(
                files.File,
                CADDYFILE_STATE_PATH,
                name="Read the Caddyfile provisioning marker",
            )
            port_marker_text = yield fact(
                files.FileContents,
                SELINUX_PORT_STATE_PATH,
                name="Read the SELinux port provisioning marker",
            )
            recorded_port = _parse_selinux_port(port_marker_text)
            yield op(
                systemd.service,
                name="Stop and disable caddy",
                service="caddy",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                caddy.packages,
                name="Remove Caddy",
                present=False,
                sudo=True,
            )
            if recorded_port is not None:
                yield op(
                    selinux.port,
                    name="Remove the wave-managed SELinux port label",
                    protocol="tcp",
                    port_num=recorded_port,
                    present=False,
                    sudo=True,
                )
                yield op(
                    files.file,
                    name="Remove the SELinux port provisioning marker",
                    path=SELINUX_PORT_STATE_PATH,
                    present=False,
                    sudo=True,
                )
            if isinstance(caddyfile_marker, dict):
                yield op(
                    files.file,
                    name="Remove the Caddyfile",
                    path=CADDYFILE_PATH,
                    present=False,
                    sudo=True,
                )
                yield op(
                    files.file,
                    name="Remove the Caddyfile provisioning marker",
                    path=CADDYFILE_STATE_PATH,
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
        else:
            marker = yield fact(
                files.File,
                CADDYFILE_STATE_PATH,
                name="Read the Caddyfile provisioning marker",
            )
            yield op(
                apk.packages,
                name="Remove Caddy",
                packages=CADDY_PACKAGES,
                present=False,
                doas=True,
            )
            if isinstance(marker, dict):
                yield op(
                    files.file,
                    name="Remove the Caddyfile",
                    path=CADDYFILE_PATH,
                    present=False,
                    doas=True,
                )
                yield op(
                    files.file,
                    name="Remove the Caddyfile provisioning marker",
                    path=CADDYFILE_STATE_PATH,
                    present=False,
                    doas=True,
                )

    return deploy


__all__ = ["CaddyProvisionVars", "provision"]
