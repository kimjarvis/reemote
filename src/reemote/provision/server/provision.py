# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the supporting software the server examples drive.

This is the wave form of ``examples/modules/server/provision_server.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`ServerProvisionVars` role variables and drives the whole prerequisite
from one per-host generator: a preflight reads the family's installed-packages
fact, any existing marker and the locale/mount paths; a marker deploy writes
:data:`MARKER_PATH` with the provisioning delta before any install runs; and
the prerequisite then follows in dependency order -- mount points, util-linux
``losetup`` on Alpine, the loop-backed device, the tool packages (EPEL, probe
and install on RedHat; one request on Ubuntu/Alpine), ``kmod``, the
``/etc/locale.gen`` seed and the family web server. ``run_waves`` applies
each request before pulling the next, so each step lands before the
following barrier.

``present=False`` reverses only the delta recorded in the marker: it reads the
marker first, runs the marker-gated mount storage teardown, removes marked
mount-point directories, the recorded locale seed and the recorded packages,
and deletes the marker last. Packages, files and mounts the image already
carried are left alone, and a host with no marker has nothing to reverse.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted. The Alpine host
has no ``sudo``, so every elevated step on it rides ``doas``; the other two
families ride ``sudo``.
"""

import shlex
from collections.abc import Generator, Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files, openrc, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Ubuntu's tool debs: ``lsb-release`` owns ``/usr/bin/lsb_release``,
#: ``locales`` owns ``/etc/locale.gen`` and ``locale-gen``, and ``curl`` is what
#: ``server.wait_url`` polls with.
UBUNTU_SERVER_PACKAGES = ("lsb-release", "locales", "curl")

#: The Enterprise Linux tool packages other than the lsb RPM:
#: ``glibc-langpack-fr`` puts ``fr_FR.UTF-8`` in ``locale -a`` (glibc itself
#: provides the command) and ``curl`` is named so the step is complete on a
#: bare host.
REDHAT_TOOL_TAIL = ("glibc-langpack-fr", "curl")

#: The names an Enterprise Linux repository has used for the RPM owning
#: ``/usr/bin/lsb_release``, in the order the probe prefers them. EPEL spells
#: it ``lsb_release`` on EL9 and EL10; ``redhat-lsb-core`` is the older Fedora
#: spelling, kept so a repository carrying only that name still works.
LSB_PACKAGE_CANDIDATES = ("lsb_release", "redhat-lsb-core")

#: The spelling used when the probe could not answer, so a failed probe leaves
#: the failure in dnf's own report instead of silently skipping the tool.
LSB_DEFAULT_PACKAGE = "lsb_release"

#: The RedHat tool packages on the default spelling: the lsb RPM first, then
#: the two base-repository ones.
REDHAT_SERVER_PACKAGES = (LSB_DEFAULT_PACKAGE, *REDHAT_TOOL_TAIL)

#: Asks the host which candidate names its enabled repositories offer, one name
#: per line. Read-only; unavailable names simply print nothing, so the command
#: exits zero whether or not either candidate exists.
LSB_PROBE_COMMAND = (
    "dnf -q repoquery " + " ".join(LSB_PACKAGE_CANDIDATES) + " --queryformat '%{name}\\n'"
)

#: The EPEL repository-release package. Both Enterprise Linux majors ship the
#: lsb RPM only from EPEL, so it is its own ``dnf.packages`` request ahead of
#: the tool request.
EPEL_PACKAGES = ("epel-release",)

#: The util-linux ``losetup`` apk. Alpine's base image links ``losetup`` to
#: BusyBox's applet, which has neither ``-j`` nor ``--show``; the loop setup
#: and mount teardown below need util-linux's binary. Installed ahead of the
#: loop step because that step runs before the tool packages.
ALPINE_LOOP_PACKAGES = ("losetup",)

#: The Alpine apks: BusyBox carries no ``locale`` applet and no ``lsb_release``,
#: so ``musl-locales`` and ``lsb-release-minimal`` are real work on the base
#: image, next to ``curl``.
ALPINE_SERVER_PACKAGES = ("lsb-release-minimal", "musl-locales", "curl")

#: The package that provides the ``modprobe`` binary the modprobe example
#: drives.
KMOD_PACKAGES = ("kmod",)

#: The ``/etc/locale.gen`` seed for the two families that ship no such file.
#: musl spells a locale without a charset (``locale -a`` prints ``fr_FR``),
#: where glibc prints ``fr_FR.UTF-8``.
ALPINE_LOCALE_GEN = "fr_FR UTF-8\n"
REDHAT_LOCALE_GEN = "fr_FR.UTF-8 UTF-8\n"
LOCALE_GEN_PATH = "/etc/locale.gen"

#: The web server each family ships and whose default site the wait examples
#: poll. On Alpine the init script is a separate apk.
UBUNTU_WEB_PACKAGES = ("nginx",)
REDHAT_WEB_PACKAGES = ("httpd",)
ALPINE_WEB_PACKAGES = ("nginx", "nginx-openrc", "curl")

#: The mount points the mount example manages: ``/data`` is mounted,
#: ``/scratch`` is ensured unmounted.
MOUNT_POINTS = ("/data", "/scratch")

#: The loop-backed stand-in for the spare disk the demo hosts lack: a 512M
#: image attached to a free loop device, formatted with the family's own
#: filesystem, and exposed under the device name the mount example requests.
#: The size clears EL 10's xfsprogs floor of 300 MiB.
BACKING_IMAGE = "/var/lib/reemote-data.img"
DEVICE_LINK = "/dev/reemote-data"
IMAGE_SIZE = "512M"

#: The filesystem per family, chosen from what the running demo kernel
#: supports: the RedHat kernels carry no ext4 module, so those hosts get xfs,
#: while the Alpine and Ubuntu kernels list ext4.
MOUNT_FILESYSTEMS = {"Alpine": "ext4", "Ubuntu": "ext4", "RedHat": "xfs"}
DEFAULT_FILESYSTEM = "ext4"

#: The quiet, force-overwriting formatter for each filesystem type.
MKFS_COMMANDS = {"ext4": "mkfs.ext4 -q -F", "xfs": "mkfs.xfs -q -f"}

#: The host-side marker left by a provisioning run that added packages, mount
#: storage or the locale seed itself. Its lines name the provisioning delta, so
#: teardown reverses exactly what the wave added and preserves pre-existing
#: packages, files and mounts. The marker is deleted after teardown.
MARKER_PATH = "/var/lib/reemote-server-provisioned"


def _package_union(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """Concatenate package groups without duplicates, order preserved."""
    return tuple(dict.fromkeys(name for group in groups for name in group))


#: Every package name the wave can ask for on each family. The preflight
#: records only names absent from that host's installed-packages fact, so
#: teardown removes the provisioning delta and leaves pre-existing packages
#: alone.
FAMILY_PACKAGES: dict[str, tuple[str, ...]] = {
    "Ubuntu": _package_union(
        UBUNTU_SERVER_PACKAGES, KMOD_PACKAGES, UBUNTU_WEB_PACKAGES
    ),
    "RedHat": _package_union(
        EPEL_PACKAGES,
        LSB_PACKAGE_CANDIDATES,
        REDHAT_TOOL_TAIL,
        KMOD_PACKAGES,
        REDHAT_WEB_PACKAGES,
    ),
    "Alpine": _package_union(
        ALPINE_LOOP_PACKAGES,
        ALPINE_SERVER_PACKAGES,
        KMOD_PACKAGES,
        ALPINE_WEB_PACKAGES,
    ),
}


def _marker_content(lines: Iterable[str]) -> str:
    """Render sorted marker lines into the marker file's text."""
    return "".join(f"{line}\n" for line in sorted(set(lines)))


def _parse_marker(text: str | None) -> tuple[str, ...]:
    """Parse marker-file text into sorted, unique lines."""
    if not text:
        return ()
    return tuple(
        sorted({line.strip() for line in text.splitlines() if line.strip()})
    )


def _recorded_packages(lines: tuple[str, ...]) -> tuple[str, ...]:
    """Package names recorded in marker lines, order preserved."""
    prefix = "package:"
    return tuple(line[len(prefix) :] for line in lines if line.startswith(prefix))


def _package_present(installed: set[str], package: str) -> bool:
    """Whether *package* is already installed under that or a provided name."""
    if package in installed:
        return True
    # AlmaLinux 10 satisfies ``epel-release`` through its virtual provider.
    if package == "epel-release":
        return any(name.startswith("epel-release-") for name in installed)
    return False


def pick_lsb_package(stdout: str) -> str | None:
    """The first candidate name the probe's answer offers, or ``None``.

    Pure over the command's stdout: blank lines (dnf5 pads its answer) and
    names outside :data:`LSB_PACKAGE_CANDIDATES` are ignored, and candidate
    order is the preference.
    """
    offered = {line.strip() for line in stdout.splitlines() if line.strip()}
    return next((name for name in LSB_PACKAGE_CANDIDATES if name in offered), None)


def filesystem_of(family: str) -> str:
    """The backing filesystem of one inventory family."""
    return MOUNT_FILESYSTEMS.get(family, DEFAULT_FILESYSTEM)


def _loop_setup(fs_type: str) -> str:
    """The idempotent loop-device setup compound command.

    Under ``set -e`` so no step can fail behind the trailing ``ln`` and still
    report a provisioned host. The image is truncated to the requested size
    (sparse, so this creates it when absent and grows an older smaller one).
    ``losetup -j`` lists the attachments of the backing file, so a second run
    reuses the first run's device instead of leaking another one, and
    ``losetup -c`` re-reads a reused device's capacity after the image grows.
    The format runs only when ``blkid`` reports a type other than the requested
    one. Requires util-linux ``losetup`` (installed by
    :data:`ALPINE_LOOP_PACKAGES` ahead of this step on Alpine, where BusyBox's
    ``losetup`` lacks ``-j`` and ``--show``).
    """
    mkfs = MKFS_COMMANDS[fs_type]
    return (
        "set -e; "
        f"truncate -s {IMAGE_SIZE} {BACKING_IMAGE}; "
        f"L=$(losetup -j {BACKING_IMAGE} | cut -d: -f1); "
        f'if [ -z "$L" ]; then L=$(losetup -f --show {BACKING_IMAGE}); fi; '
        f'if [ "$(blkid -o value -s TYPE "$L")" != {fs_type} ]; then '
        f'losetup -c "$L"; {mkfs} "$L"; fi; '
        f'ln -sfn "$L" {DEVICE_LINK}'
    )


def loop_command(family: str) -> str:
    """The elevated setup command for one family's backing image.

    Reads only the static family string, so the same inventory entry always
    produces the same command; the whole compound rides an explicit ``sh -c``
    carrier because the escalation execs its command directly rather than
    through a shell.
    """
    return f"sh -c {shlex.quote(_loop_setup(filesystem_of(family)))}"


def _is_mount_marker(line: str) -> bool:
    """Whether one marker line names mount storage provisioning added."""
    return line.startswith("mount-point:") or line in ("backing-image", "device-link")


def _mount_teardown() -> str:
    """The marker-gated mount storage teardown compound command.

    The script checks the marker itself so every step touches only what
    provisioning recorded: unmount a marked mount point, detach loop devices
    attached to a marked backing image and remove that image, then drop a
    marked symlink. ``set -e`` so a failing umount is reported instead of
    hidden behind a trailing guard that always succeeds.
    """
    marker = shlex.quote(MARKER_PATH)
    parts = ["set -e;", f"if [ -f {marker} ]; then"]
    for point in MOUNT_POINTS:
        token = shlex.quote(f"mount-point:{point}")
        pattern = shlex.quote(f" {point} ")
        parts.append(
            f"if grep -qx {token} {marker} && "
            f"grep -q {pattern} /proc/mounts; then "
            f"umount {shlex.quote(point)}; fi;"
        )
    parts.append(
        f"if grep -qx backing-image {marker} && [ -f {BACKING_IMAGE} ]; then "
        f"for L in $(losetup -j {BACKING_IMAGE} | cut -d: -f1); do "
        f'losetup -d "$L"; done; rm -f {BACKING_IMAGE}; fi;'
    )
    parts.append(
        f"if grep -qx device-link {marker} && [ -L {DEVICE_LINK} ]; then "
        f"rm {DEVICE_LINK}; fi;"
    )
    parts.append("fi")
    return " ".join(parts)


#: The elevated shell command teardown runs on a host whose marker records
#: mount storage provisioning added.
MOUNT_TEARDOWN_COMMAND = f"sh -c {shlex.quote(_mount_teardown())}"


class ServerProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["server.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the server supporting software should be present (``True``) or
    #: absent (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[ServerProvisionVars]) -> Deploy:
    """Install or remove the server supporting software on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`ServerProvisionVars` per
            host (``resolve_vars(ServerProvisionVars, "server.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        doas = family == "Alpine"
        if hv.present:
            if family == "Ubuntu":
                installed = yield fact(
                    apt.AptPackages,
                    name="Read installed APT packages",
                )
            elif family == "RedHat":
                installed = yield fact(
                    dnf.DnfPackages,
                    name="Read installed DNF packages",
                )
            else:
                installed = yield fact(
                    apk.ApkInstalledPackages,
                    name="Read installed APK packages",
                )
            installed_names = {package["name"] for package in installed}

            marker_text = yield fact(
                files.FileContents,
                MARKER_PATH,
                name="Read the server provisioning marker",
            )
            delta = set(_parse_marker(marker_text))
            for package in FAMILY_PACKAGES[family]:
                if not _package_present(installed_names, package):
                    delta.add(f"package:{package}")

            locale_stat = yield fact(
                files.File,
                LOCALE_GEN_PATH,
                name="Read /etc/locale.gen",
            )
            if family != "Ubuntu" and locale_stat is None:
                delta.add("locale-gen")
            for point in MOUNT_POINTS:
                point_stat = yield fact(
                    files.File,
                    point,
                    name=f"Read mount point {point}",
                )
                if point_stat is None:
                    delta.add(f"mount-point:{point}")
            backing_stat = yield fact(
                files.File,
                BACKING_IMAGE,
                name="Read the mount backing image",
            )
            if backing_stat is None:
                delta.add("backing-image")
            link_stat = yield fact(
                files.File,
                DEVICE_LINK,
                name="Read the mount device link",
            )
            if link_stat is None:
                delta.add("device-link")

            if delta:
                yield op(
                    files.install,
                    name="Record the server provisioning delta",
                    content=_marker_content(delta),
                    dest=MARKER_PATH,
                    mode="0644",
                    sudo=not doas,
                    doas=doas,
                )

            for path in MOUNT_POINTS:
                yield op(
                    files.directory,
                    name=f"Ensure mount point {path}",
                    path=path,
                    sudo=not doas,
                    doas=doas,
                )

            if family == "Alpine":
                yield op(
                    apk.packages,
                    name="Install losetup",
                    packages=ALPINE_LOOP_PACKAGES,
                    doas=True,
                )

            command = loop_command(family)
            result = yield act(
                Shell,
                command=command,
                name="Provision the loop-backed mount storage",
                sudo=not doas,
                doas=doas,
            )
            _check(host, command, result)

            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Install lsb-release, locales and curl",
                    packages=UBUNTU_SERVER_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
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
                probe = yield act(
                    Shell,
                    command=LSB_PROBE_COMMAND,
                    name="Probe the EPEL lsb package name",
                    sudo=True,
                )
                picked = (
                    pick_lsb_package(probe["stdout"])
                    if probe["exit_status"] == 0
                    else None
                )
                packages = (picked or LSB_DEFAULT_PACKAGE, *REDHAT_TOOL_TAIL)
                yield op(
                    dnf.packages,
                    name=f"Install {packages[0]}, glibc-langpack-fr and curl",
                    packages=packages,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install lsb-release-minimal, musl-locales and curl",
                    packages=ALPINE_SERVER_PACKAGES,
                    doas=True,
                )

            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Install kmod",
                    packages=KMOD_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install kmod",
                    packages=KMOD_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install kmod",
                    packages=KMOD_PACKAGES,
                    doas=True,
                )

            if family == "RedHat":
                yield op(
                    files.install,
                    name="Seed /etc/locale.gen",
                    content=REDHAT_LOCALE_GEN,
                    dest=LOCALE_GEN_PATH,
                    mode="0644",
                    sudo=True,
                )
            elif family == "Alpine":
                yield op(
                    files.install,
                    name="Seed /etc/locale.gen",
                    content=ALPINE_LOCALE_GEN,
                    dest=LOCALE_GEN_PATH,
                    mode="0644",
                    doas=True,
                )

            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Install nginx",
                    packages=UBUNTU_WEB_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install httpd",
                    packages=REDHAT_WEB_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install nginx, nginx-openrc and curl",
                    packages=ALPINE_WEB_PACKAGES,
                    doas=True,
                )
            if family == "Ubuntu":
                yield op(
                    systemd.service,
                    name="Start and enable nginx",
                    service="nginx",
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    systemd.service,
                    name="Start and enable httpd",
                    service="httpd",
                    running=True,
                    enabled=True,
                    sudo=True,
                )
            else:
                yield op(
                    openrc.service,
                    name="Start and enable nginx",
                    service="nginx",
                    running=True,
                    enabled=True,
                    doas=True,
                )
            return

        marker_text = yield fact(
            files.FileContents,
            MARKER_PATH,
            name="Read the server provisioning marker",
        )
        lines = _parse_marker(marker_text)
        if not lines:
            return

        mount_active = any(_is_mount_marker(line) for line in lines)
        if mount_active:
            result = yield act(
                Shell,
                command=MOUNT_TEARDOWN_COMMAND,
                name="Tear down the provisioned mount storage",
                sudo=not doas,
                doas=doas,
            )
            _check(host, MOUNT_TEARDOWN_COMMAND, result)
            for path in MOUNT_POINTS:
                if f"mount-point:{path}" not in lines:
                    continue
                yield op(
                    files.directory,
                    name=f"Remove mount point {path}",
                    path=path,
                    present=False,
                    sudo=not doas,
                    doas=doas,
                )

        if family in ("RedHat", "Alpine") and "locale-gen" in lines:
            yield op(
                files.file,
                name="Remove the /etc/locale.gen seed",
                path=LOCALE_GEN_PATH,
                present=False,
                **({"sudo": True} if family == "RedHat" else {"doas": True}),
            )

        recorded = _recorded_packages(lines)
        if recorded:
            if family == "Ubuntu":
                yield op(
                    apt.packages,
                    name=f"Remove {', '.join(recorded)}",
                    packages=recorded,
                    present=False,
                    purge=True,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name=f"Remove {', '.join(recorded)}",
                    packages=recorded,
                    present=False,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name=f"Remove {', '.join(recorded)}",
                    packages=recorded,
                    present=False,
                    doas=True,
                )

        yield op(
            files.file,
            name="Remove the server provisioning marker",
            path=MARKER_PATH,
            present=False,
            sudo=not doas,
            doas=doas,
        )

    return deploy


__all__ = ["ServerProvisionVars", "provision"]
