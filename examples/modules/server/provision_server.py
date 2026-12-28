# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the supporting software the server examples drive.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``server`` module reads and manages state the demo images do not
all carry out of the box:

* ``server_lsb_release.py`` reads ``server.LsbRelease`` (``lsb_release -ca``) and
  ``server_locales.py`` reads ``server.Locales`` (``locale -a``). Neither binary
  is on the Alpine base image -- BusyBox has no ``locale`` applet and no
  ``lsb_release`` -- and the RedHat hosts ship neither ``lsb_release`` nor a
  French glibc locale package.
* ``server_op_locale.py`` drives ``server.locale``, which reads
  ``/etc/locale.gen`` *before* its idempotence gate; the RedHat and Alpine
  images have no such file, so a one-line seed is part of the prerequisite.
* ``server_op_wait.py``, ``wait_for_httpd.py``, ``server_wait_host.py``,
  ``server_wait_url.py`` and ``server_kill.py`` drive the family's web server
  (and ``server.wait_url`` polls with ``curl``), so the daemon is installed here.
* ``server_modprobe.py`` drives ``modprobe`` from the ``kmod`` package.
* ``server_mount.py`` mounts ``/data`` and ensures ``/scratch`` is unmounted, so
  the two mount-point directories and the loop-backed stand-in device
  ``/dev/reemote-data`` are created here. ``server.mount`` manages mounted
  filesystems, not the storage behind them, and the demo hosts ship neither
  directory nor a spare data disk (only ``/dev/sda``).

Each step is a real reemote operation, so provisioning is the equivalent of one
shell command per family::

    sudo apt-get install -y lsb-release locales curl kmod nginx   # Ubuntu
    sudo dnf -y install epel-release                              # RedHat
    sudo dnf -y install lsb_release glibc-langpack-fr curl kmod httpd
    doas apk add lsb-release-minimal musl-locales curl kmod nginx nginx-openrc
    sudo mkdir -p /data /scratch && sudo sh -c 'truncate ... losetup ... mkfs ...'

The deploys are idempotent on their manager's installed-packages fact and their
own state facts, so a host that already carries the software or mount points
plans no change.

The other example scripts in this directory assume the supporting software is
already present and do not call this script to install it; they only import
utility functions such as :func:`inventory_parser` (and pure constants such as
:data:`DEVICE_LINK`) from here. Run this script separately to provision the
hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions the
supporting software. Before installing, a preflight reads each family's
installed-packages fact, any existing marker and the locale/mount paths; a
marker deploy then writes :data:`MARKER_PATH` on each host with a delta before
any install runs, listing the packages and resources that were absent so the
marker records what provisioning added. ``--present False`` (``-p False``, also
accepted as ``-p=False``) reverses only that delta: it reads the marker first,
unmounts and detaches marked mount storage, removes marked mount-point
directories and a marked ``/etc/locale.gen`` seed, removes only the recorded
packages, and deletes the marker last. Packages and files the image already
carried -- including base-image ``curl`` and ``kmod`` and a web server an image
already runs, such as Ubuntu's ``nginx`` -- are left alone, and a host with no
marker has no provisioning delta to reverse. This script is responsible only
for installing and uninstalling supporting software, not for undoing every
change made by the example scripts: the server examples rely on the running
web server and leave it running and enabled (restoring it if an example kills
it), and each example removes only the files or keys it created and restores
settings or edits it changed.

The deploys carry no ``when`` guard: the family is selected *before* the deploy
runs, because each one needs its own package manager, its own package names and
its own escalator. Every entry point filters to the supported families and
drives only the matching family's deploy, so a host is only ever contacted by
the manager that exists on it. Elevation differs the same way: ``apt``/``dnf`` write a
root-owned package database that ``sudo`` reaches, while the Alpine host has no
``sudo`` installed at all -- ``sudo apk add`` would die with ``sh: sudo: not
found`` before reaching ``apk`` -- so its requests are flagged ``doas=True`` and
the driver runs passwordless ``doas -n``.

Package names and repositories are the other family-specific facts.
``lsb-release`` (Debian) and ``lsb-release-minimal`` (Alpine) both put
``/usr/bin/lsb_release`` on the PATH. Enterprise Linux ships no such package in
its own repositories on *either* major: the RPM is an EPEL one, and a bare EL
host enables no EPEL out of the box, so the RedHat sequence runs ``epel-release``
as its own request ahead of the tools -- because a single transaction cannot see
the repository file that transaction installs. The *name* of the lsb RPM is then
asked of the host instead of assumed: ``LSB_PROBE_COMMAND`` lists the two
spellings the lsb core has ever carried and the helper keeps the first its
now-enabled repositories offer. Probing rather than pinning the major version is
what keeps the step working if a future EL revision renames it back; an
inconclusive probe falls back to the EPEL name so the failure lands in dnf's own
report instead of a silently skipped tool.

``locale -a`` comes from ``locales`` on Debian, from glibc itself on Enterprise
Linux (where the *French* data needs ``glibc-langpack-fr``) and from
``musl-locales`` on Alpine, which is the apk owning ``/usr/bin/locale``. The
same split explains ``/etc/locale.gen``: the Debian package installs the full
distro file, the other two families have no owner for it and receive a one-line
seed that names only the locale the example manages.

For the mount prerequisite, ``create_mount_points`` yields one
``files.directory`` request per mount point, driven by ``run`` over the default
``Host.from_inventory`` factory, so the directories are created over the real
SSH transport. The loop-device setup has no operation counterpart, so it rides a
``Shell`` action through ``gather_action``. ``provision_mounts`` awaits the
directory deploy to completion first and only then fans the loop-device setup
out. The compound command is idempotent and runs under ``set -e``: the image is
truncated to ``IMAGE_SIZE`` (created when absent, grown when an earlier run left
a smaller one), the loop device already attached to it is found through
``losetup -j`` so a second run reuses it instead of leaking another, and the
filesystem is written *only when the device does not already carry the requested
type*. The symlink to the device name the mount example requests is created
last. ``DEVICE_LINK`` is the example's own name in ``/dev`` rather than a
plausible partition such as ``/dev/sdb1``, so running the example can never hide
a host's own second disk. ``IMAGE_SIZE`` is 512 MiB because Enterprise Linux 10
ships xfsprogs 6.16, which refuses to format anything below 300 MiB. What the
family decides is *which* filesystem the backing image carries: the RedHat demo
kernels ship no ext4 support, so ``MOUNT_FILESYSTEMS`` gives those hosts xfs
while Alpine and Ubuntu keep ext4. ``filesystem_for`` reads only the static
``host.family``, so the example requests exactly the type that was formatted
here. The escalator is chosen the same static way.

The module is importable (``from provision_server import inventory_parser``) and a
standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/server/provision_server.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_server.py`` rather than ``provision.py``: the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import shlex
import sys
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from typing import Any

from reemote import (
    ApkInstalledPackages,
    AptPackages,
    CommandError,
    DnfPackages,
    File,
    FileContents,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    apk,
    apt,
    dnf,
    files,
    gather_action,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# Families the server examples cover; an inventory entry of any other family is
# left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# The Ubuntu debs: ``lsb-release`` owns ``/usr/bin/lsb_release``, ``locales``
# owns ``/etc/locale.gen`` and ``locale-gen``, and ``curl`` is what
# ``server.wait_url`` polls with. A module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases.
UBUNTU_SERVER_PACKAGES = ("lsb-release", "locales", "curl")

# The Enterprise Linux tool packages other than the lsb RPM:
# ``glibc-langpack-fr`` is what puts ``fr_FR.UTF-8`` in ``locale -a`` (glibc
# itself provides the command) and comes from BaseOS/AppStream, and ``curl`` is
# already in the base image but is named so the step is complete on a bare host.
REDHAT_TOOL_TAIL = ("glibc-langpack-fr", "curl")

# The names an Enterprise Linux repository has used for the RPM owning
# ``/usr/bin/lsb_release``, in the order the probe prefers them. EPEL spells it
# ``lsb_release`` on EL9 *and* EL10 (verified live on both demo hosts);
# ``redhat-lsb-core`` is the older Fedora name, kept as a candidate so a host
# whose repository carries only that spelling still gets the command.
LSB_PACKAGE_CANDIDATES = ("lsb_release", "redhat-lsb-core")

# The spelling used for a host the probe could not answer for -- the EPEL name,
# so an unanswerable probe leaves the report in dnf's own output rather than in a
# silently skipped prerequisite.
LSB_DEFAULT_PACKAGE = "lsb_release"

# The RedHat tool packages on that default spelling: the lsb RPM first, then the
# two base-repository ones.
REDHAT_SERVER_PACKAGES = (LSB_DEFAULT_PACKAGE, *REDHAT_TOOL_TAIL)

# Asks the host which of the two candidate names its enabled repositories
# offer, one name per line (``--queryformat`` avoids parsing the NEVRA the
# default output prints). Read-only. A name the repositories do not carry simply
# prints nothing, so the command exits 0 whether or not either half exists.
LSB_PROBE_COMMAND = (
    "dnf -q repoquery " + " ".join(LSB_PACKAGE_CANDIDATES) + " --queryformat '%{name}\\n'"
)

# The probe's outcome, keyed by inventory name and filled by
# :func:`probe_redhat_lsb_packages` between the EPEL install and the tool
# install. It is frozen before either deploy phase, which is what makes the
# per-host name legal for the determinism guard -- the deploy reads a stable
# table, never live state, so prepare and apply plan the identical request.
LSB_PACKAGE_BY_HOST: dict[str, str] = {}

# The EPEL repository-release package. Both Enterprise Linux majors ship the lsb
# RPM only from EPEL, and a bare host has no ``epel`` repository until this is
# installed, so it is its own ``dnf.packages`` request ahead of the tool request.
EPEL_PACKAGES = ("epel-release",)

# The util-linux ``losetup`` apk. Alpine's base image links ``losetup`` to
# BusyBox's applet, which lacks ``-j`` and ``--show``; the loop setup and mount
# teardown need util-linux's binary, so it installs before the loop step.
ALPINE_LOOP_PACKAGES = ("losetup",)

# The Alpine apks: BusyBox carries no ``locale`` applet and no ``lsb_release``,
# so ``musl-locales`` and ``lsb-release-minimal`` are real work on the base
# image, next to ``curl``.
ALPINE_SERVER_PACKAGES = ("lsb-release-minimal", "musl-locales", "curl")

# The package that provides the ``modprobe`` binary the modprobe example drives.
# It ships in all three base images, so it is kept on teardown alongside curl,
# but provisioning names it so a stripped host works too.
KMOD_PACKAGES = ("kmod",)

# The ``/etc/locale.gen`` seed for the two families that ship no such file.
# ``server.locale`` looks the definition line up *before* its gate, so the file
# has to exist and carry exactly one line matching ``<locale>[ \t]``; the locale
# itself is pre-generated by the package step, so the operation plans no change.
# musl spells a locale without a charset (``locale -a`` prints ``fr_FR``), where
# glibc prints ``fr_FR.UTF-8`` -- hence two different seeds.
ALPINE_LOCALE_GEN = "fr_FR UTF-8\n"
REDHAT_LOCALE_GEN = "fr_FR.UTF-8 UTF-8\n"
LOCALE_GEN_PATH = "/etc/locale.gen"

# The web server each family ships and whose default site the wait examples poll.
# On Alpine the init script is a separate apk, and the OpenRC service name the
# ``openrc.service`` request manages is ``nginx``.
UBUNTU_WEB_PACKAGES = ("nginx",)
REDHAT_WEB_PACKAGES = ("httpd",)
ALPINE_WEB_PACKAGES = ("nginx", "nginx-openrc", "curl")

# The mount points server_mount.py manages: /data is mounted, /scratch is
# ensured unmounted. A module-level tuple, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
MOUNT_POINTS = ("/data", "/scratch")

# The loop-backed stand-in for the spare disk the demo hosts lack: a 512M
# image attached to a free loop device, formatted with the family's own
# filesystem, and exposed under the device name the mount example requests.
# The name belongs to the example (``/dev/reemote-data``) instead of
# imitating a real partition, so running the example can never hide a host's
# own second disk; the size clears EL 10's xfsprogs floor of 300 MiB below
# which ``mkfs.xfs`` refuses to write a filesystem at all.
BACKING_IMAGE = "/var/lib/reemote-data.img"
DEVICE_LINK = "/dev/reemote-data"
IMAGE_SIZE = "512M"

# The filesystem per inventory family, chosen from what the running demo
# kernel actually supports: the RedHat kernels carry no ext4 module (it is
# absent from /proc/filesystems and modprobe ext4 is refused), so those hosts
# get xfs, while the Alpine and Ubuntu kernels list ext4. A family missing
# from the table falls back to DEFAULT_FILESYSTEM.
MOUNT_FILESYSTEMS = {"Alpine": "ext4", "Ubuntu": "ext4", "RedHat": "xfs"}
DEFAULT_FILESYSTEM = "ext4"

# The formatting command for each filesystem type. Both forms are quiet and
# force overwriting the (fresh) image, which is what mkfs needs on a loop
# device that already carries an old signature.
MKFS_COMMANDS = {"ext4": "mkfs.ext4 -q -F", "xfs": "mkfs.xfs -q -f"}


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the server examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


# The installed-packages fact each family's preflight reads to decide which
# named packages provisioning is adding rather than finding already there.
PACKAGE_FACTS: dict[str, type] = {
    "Ubuntu": AptPackages,
    "RedHat": DnfPackages,
    "Alpine": ApkInstalledPackages,
}


def _package_union(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """Concatenate package groups without duplicates, order preserved."""
    return tuple(dict.fromkeys(name for group in groups for name in group))


# Every package name the provisioner can ask for on each family. The preflight
# records only the names absent from that host's installed-packages fact, so
# teardown removes the provisioning delta and leaves pre-existing packages
# alone.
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

# The host-side marker left by a provisioning run that added packages, mount
# storage or the locale seed itself. Its lines name the provisioning delta, so
# teardown reverses exactly what this helper added and preserves pre-existing
# packages, files and mounts. The marker is deleted after teardown.
MARKER_PATH = "/var/lib/reemote-server-provisioned"

# Per-host preflight state. Offline the maps are empty: a host with no
# preflight state gets no marker written, and teardown treats it as carrying
# pre-existing state so it removes nothing.
PROVISION_DELTA: dict[str, set[str]] = {}
MARKER_LINES: dict[str, tuple[str, ...]] = {}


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


def _supported_entries(inventory: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Inventory entries whose static family is one this helper supports."""
    return [
        entry
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]


def record_provisioning_marker(host: Host) -> Generator[OperationRequest]:
    """Write the marker naming the delta provisioning is about to add.

    Yields nothing when the host has no delta. The file is written before any
    install runs, so a partial provisioning failure still leaves a teardown
    record; ``files.install`` is content-idempotent, so a rerun with the same
    delta plans no change.
    """
    lines = PROVISION_DELTA.get(host.name)
    if not lines:
        return
    doas = host.family == "Alpine"
    yield op(
        files.install,
        name="Record the server provisioning delta",
        content=_marker_content(lines),
        dest=MARKER_PATH,
        mode="0644",
        sudo=not doas,
        doas=doas,
    )


def install_tools_apt(host: Host) -> Generator[OperationRequest]:
    """Install the Ubuntu tool packages with ``apt.packages``.

    A branch-free deploy yielding one request, so the sequence is identical in
    the prepare and apply phases. ``apt.packages`` is idempotent on the
    ``AptPackages`` fact, and the Ubuntu demo host already carries all three
    debs, so the request normally plans no change. Installing writes the
    root-owned package database, hence ``sudo=True``.
    """
    yield op(
        apt.packages,
        name="Install lsb-release, locales and curl",
        packages=UBUNTU_SERVER_PACKAGES,
        sudo=True,
    )


def install_epel_dnf(host: Host) -> Generator[OperationRequest]:
    """Enable the EPEL repository that carries the lsb RPM.

    Its own deploy, run ahead of the tool install, because one dnf transaction
    cannot resolve against the repository file that same transaction installs.
    Branch-free and idempotent: ``dnf.packages`` is idempotent on the installed
    packages fact -- and on AlmaLinux 10 the request name ``epel-release`` is a
    virtual provide of ``epel-release-almalinux-altarch``, which the operation
    matches through ``RpmProvides`` (issue #76) -- so a host that already has EPEL
    plans no transaction. Both the rpm database and ``/etc/yum.repos.d`` are
    root-owned, hence ``sudo=True``.
    """
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
    )


def redhat_server_packages(host: Host) -> tuple[str, ...]:
    """The host's RedHat tool tuple, with its probed lsb provider first.

    Reads the frozen :data:`LSB_PACKAGE_BY_HOST` table -- filled once by
    :func:`probe_redhat_lsb_packages` before either deploy phase -- so the two
    phases of one run plan the identical request; a host the probe did not answer
    for keeps :data:`LSB_DEFAULT_PACKAGE`.
    """
    return (LSB_PACKAGE_BY_HOST.get(host.name, LSB_DEFAULT_PACKAGE), *REDHAT_TOOL_TAIL)


def pick_lsb_package(stdout: str) -> str | None:
    """The first candidate name the probe's answer offers, or ``None``.

    Pure over the command's stdout, which is what makes the choice testable
    without a host: blank lines (dnf5 pads its answer) and names outside
    :data:`LSB_PACKAGE_CANDIDATES` are ignored, and candidate order is the
    preference, so an EL host offering both spellings gets the EPEL one.
    """
    offered = {line.strip() for line in stdout.splitlines() if line.strip()}
    return next((name for name in LSB_PACKAGE_CANDIDATES if name in offered), None)


def install_tools_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Enterprise Linux tool packages with ``dnf.packages``.

    The lsb name is the host's probed one (:func:`redhat_server_packages`), so the
    request names the package the host's now-enabled EPEL really offers;
    ``glibc-langpack-fr`` comes from BaseOS/AppStream and ``curl`` is in the base
    image. ``dnf.packages`` is idempotent on the installed-packages fact, so a host
    provisioned by an earlier run plans no transaction. The RPM database is
    root-owned, so ``sudo=True``.
    """
    packages = redhat_server_packages(host)
    yield op(
        dnf.packages,
        name=f"Install {packages[0]}, glibc-langpack-fr and curl",
        packages=packages,
        sudo=True,
    )


async def probe_redhat_lsb_packages(entries: list[dict[str, Any]]) -> dict[str, str]:
    """Ask each RedHat host which lsb package name its repositories offer.

    One read-only ``dnf repoquery`` per host, fanned out by ``gather_action`` --
    which re-connects (each deploy closed its hosts) and closes them again when it
    finishes, so fresh ``Host`` objects are built here and none leaks. The probe
    runs *after* the EPEL install because its answer must reflect the repository
    that install added, and it is elevated: an unprivileged dnf can stall on a
    GPG-import prompt for a repository whose vendor key is not yet imported.

    An action's exit status is data, not an error to raise: a host whose probe
    fails or names neither candidate is left out of the returned table and so
    falls back to :data:`LSB_DEFAULT_PACKAGE`, which keeps the report in dnf's own
    output instead of quietly skipping the tool the examples read.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=LSB_PROBE_COMMAND, sudo=True)
    picked: dict[str, str] = {}
    for name, result in results.items():
        if result["exit_status"] != 0:
            continue
        package = pick_lsb_package(result["stdout"])
        if package is not None:
            picked[name] = package
    return picked


async def provision_redhat_tools(entries: list[dict[str, Any]]) -> None:
    """Enable EPEL, probe the lsb name, then install the tool packages.

    Three awaited steps: the probe needs the repository the first step installs,
    and the tool install needs the name the probe answered -- an action cannot run
    inside a deploy, since prepare must never send. The table is frozen before
    either ``run``, so each deploy's prepare and apply phases plan identically.
    Same error contract as the public helpers below.
    """
    await run(entries, install_epel_dnf)
    LSB_PACKAGE_BY_HOST.update(await probe_redhat_lsb_packages(entries))
    await run(entries, install_tools_dnf)


def install_loop_losetup_apk(host: Host) -> Generator[OperationRequest]:
    """Install util-linux ``losetup`` on Alpine ahead of the loop-device step.

    BusyBox's ``losetup`` applet has neither ``-j`` nor ``--show``; the ``losetup``
    apk replaces the applet symlink with util-linux's binary. Rides ``doas``
    because the Alpine host has no ``sudo``.
    """
    yield op(
        apk.packages,
        name="Install losetup",
        packages=ALPINE_LOOP_PACKAGES,
        doas=True,
    )


def install_tools_apk(host: Host) -> Generator[OperationRequest]:
    """Install the Alpine tool packages with ``apk.packages``.

    The BusyBox base image has no ``lsb_release`` and no ``locale``, so
    ``lsb-release-minimal`` and ``musl-locales`` are what the two fact reads
    actually need there, and ``curl`` is what the wait examples need.
    ``apk.packages`` is idempotent on ``ApkInstalledPackages``. The request is
    flagged ``doas=True`` rather than ``sudo=True``: the Alpine host has no
    ``sudo``, and the driver runs the passwordless ``doas -n apk add`` that its
    ``/etc/doas.conf`` allows.
    """
    yield op(
        apk.packages,
        name="Install lsb-release-minimal, musl-locales and curl",
        packages=ALPINE_SERVER_PACKAGES,
        doas=True,
    )


def install_kmod_apt(host: Host) -> Generator[OperationRequest]:
    """Install ``kmod`` on Ubuntu with ``apt.packages``."""
    yield op(
        apt.packages,
        name="Install kmod",
        packages=KMOD_PACKAGES,
        sudo=True,
    )


def install_kmod_dnf(host: Host) -> Generator[OperationRequest]:
    """Install ``kmod`` on Enterprise Linux with ``dnf.packages``."""
    yield op(
        dnf.packages,
        name="Install kmod",
        packages=KMOD_PACKAGES,
        sudo=True,
    )


def install_kmod_apk(host: Host) -> Generator[OperationRequest]:
    """Install ``kmod`` on Alpine with ``apk.packages``."""
    yield op(
        apk.packages,
        name="Install kmod",
        packages=KMOD_PACKAGES,
        doas=True,
    )


def seed_locale_gen_dnf(host: Host) -> Generator[OperationRequest]:
    """Write the one-line ``/etc/locale.gen`` the Enterprise Linux image lacks.

    ``server.locale`` reads the file and searches it for the locale's definition
    line before it consults the ``Locales`` fact, so a host with no file raises
    ``OperationError`` even where the locale is already installed. The seed is
    installed by ``files.install`` -- the spool transfer rides the login user and
    the elevated ``sh -c`` writes ``/etc`` -- and is idempotent on content, so a
    host that already holds exactly these bytes plans no change.
    """
    yield op(
        files.install,
        name="Seed /etc/locale.gen",
        content=REDHAT_LOCALE_GEN,
        dest=LOCALE_GEN_PATH,
        mode="0644",
        sudo=True,
    )


def seed_locale_gen_apk(host: Host) -> Generator[OperationRequest]:
    """Write the one-line ``/etc/locale.gen`` the Alpine image lacks.

    The same seed as the RedHat step with musl's spelling of the locale name
    (``fr_FR``, no charset). ``/etc`` is root-owned, so the install elevates --
    with ``doas``, since the Alpine host has no ``sudo``.
    """
    yield op(
        files.install,
        name="Seed /etc/locale.gen",
        content=ALPINE_LOCALE_GEN,
        dest=LOCALE_GEN_PATH,
        mode="0644",
        doas=True,
    )


def install_web_apt(host: Host) -> Generator[OperationRequest]:
    """Install Ubuntu's web server (``nginx``) with ``apt.packages``.

    The wait examples poll the provisioned web server once it is running (the
    aggregate server wave starts and enables it); this step only puts the
    daemon on the box. Idempotent: the demo host already runs nginx, so no
    change is planned.
    """
    yield op(
        apt.packages,
        name="Install nginx",
        packages=UBUNTU_WEB_PACKAGES,
        sudo=True,
    )


def install_web_dnf(host: Host) -> Generator[OperationRequest]:
    """Install the Enterprise Linux web server (``httpd``) with ``dnf.packages``.

    The demo RedHat images do not all carry a web server in the base install
    (one host arrives without one), so this is real work: it pulls
    ``httpd-core`` and the distribution test page that the host's default vhost
    serves. ``sudo=True`` for the RPM database.
    """
    yield op(
        dnf.packages,
        name="Install httpd",
        packages=REDHAT_WEB_PACKAGES,
        sudo=True,
    )


def install_web_apk(host: Host) -> Generator[OperationRequest]:
    """Install Alpine's web server and its OpenRC init script with ``apk``.

    Two apks: ``nginx`` is the daemon, ``nginx-openrc`` the ``/etc/init.d``
    script the server wave's ``openrc.service`` request starts and enables in
    the ``default`` runlevel -- without it Alpine has no way to talk about the
    service at all.
    ``curl`` rides along because ``server.wait_url`` polls with it. Every
    request is ``doas=True``: no ``sudo`` on this host.
    """
    yield op(
        apk.packages,
        name="Install nginx, nginx-openrc and curl",
        packages=ALPINE_WEB_PACKAGES,
        doas=True,
    )


# The inventory families whose tools need one branch-free deploy: its package
# manager, the packages that own the commands the facts run and its escalator.
# RedHat is deliberately absent -- that family's tools are a three-step sequence
# (repository, probe, install), so it runs through
# :func:`provision_redhat_tools` instead of this one-deploy table.
TOOL_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_tools_apt,
    "Alpine": install_tools_apk,
}

# Every family the tools step reports on, in report order: the two one-deploy
# families above plus RedHat, whose sequence lives in
# :func:`provision_redhat_tools`.
TOOL_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# Each family's kmod deploy.
KMOD_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_kmod_apt,
    "RedHat": install_kmod_dnf,
    "Alpine": install_kmod_apk,
}

# The families that own no ``/etc/locale.gen`` and therefore need the seed. The
# Ubuntu entry is deliberately absent: ``locales`` installs the distro's full
# file, and overwriting it would be a downgrade rather than a prerequisite.
LOCALE_GEN_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "RedHat": seed_locale_gen_dnf,
    "Alpine": seed_locale_gen_apk,
}

# Each family's web-server deploy, keyed the same way.
WEB_PROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": install_web_apt,
    "RedHat": install_web_dnf,
    "Alpine": install_web_apk,
}


def _loop_setup(fs_type: str) -> str:
    """The idempotent loop-device setup compound command.

    Under ``set -e`` so no step can fail behind the trailing ``ln`` and still
    report a provisioned host. The image is truncated to the requested size
    (sparse, so this creates it when absent and grows an older smaller one).
    ``losetup -j`` lists the attachments of the backing file, so the second run
    finds the first run's device instead of leaking another one, and
    ``losetup -c`` re-reads a reused device's capacity after the image grows.
    The format runs only when ``blkid`` reports a type other than the requested
    one -- ``blkid`` ships in the same util-linux package as ``losetup`` -- which
    repairs an unformatted or wrong-type leftover while leaving a healthy image
    (and its data) alone across a reboot.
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
    produces the same command; the whole compound rides an explicit
    ``sh -c`` carrier (the Script action's precedent), because the escalation
    execs its command directly rather than through a shell.
    """
    return f"sh -c {shlex.quote(_loop_setup(filesystem_of(family)))}"


def filesystem_of(family: str) -> str:
    """The backing filesystem of one inventory family."""
    return MOUNT_FILESYSTEMS.get(family, DEFAULT_FILESYSTEM)


def filesystem_for(host: Host) -> str:
    """The filesystem this host's backing image carries.

    Reads only the static ``host.family``, so ``server_mount.py`` and this
    module always agree on the type -- and no request has to be skipped on
    the host that cannot do ext4.
    """
    return filesystem_of(host.family)


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def create_mount_points(host: Host) -> Generator[OperationRequest]:
    """Create the mount target directories -- the first prerequisite.

    A branch-free deploy yielding one ``files.directory`` request per mount
    point, so the sequence is identical in the prepare and apply phases.
    ``files.directory`` is idempotent on the ``Directory`` fact: a host that
    already carries the directory plans no change. Creating root-owned
    directories writes system state, so each request is elevated -- through
    ``sudo`` on the Ubuntu and RedHat hosts, through ``doas`` on the Alpine
    one, which has no ``sudo``.
    """
    doas = is_alpine(host)
    for path in MOUNT_POINTS:
        yield op(
            files.directory,
            name=f"Ensure mount point {path}",
            path=path,
            sudo=not doas,
            doas=doas,
        )


async def provision_mounts(inventory: list[dict[str, Any]]) -> None:
    """Provision the mount points and the loop-backed device on supported hosts.

    Only entries whose static family is supported are touched; an entry of any
    other family is skipped entirely and never contacted. An unprovisioned
    supported host would be left without the device the mount example goes on
    to request, and each host is set up with the filesystem its own kernel
    supports. Returns nothing and prints nothing: it is a pure helper, and the
    caller owns the output.

    Three barriers, in order:

    1. ``run`` drives ``create_mount_points`` (a ``files.directory`` deploy)
       to completion over the real SSH transport, closing its own hosts.
    2. On Alpine only, ``run`` drives ``install_loop_losetup_apk`` so
       ``losetup -j`` / ``losetup -f --show`` have util-linux's ``losetup``
       rather than BusyBox's applet.
    3. ``gather_action`` fans the ``Shell`` loop-device setup out across
       freshly built hosts and closes them when it finishes. It runs only
       after the deploy barriers, because an action cannot run inside a
       deploy. The hosts are fanned out per family, since each family needs
       its own ``mkfs`` and its own escalator.

    A non-zero setup exit is raised as a ``CommandError`` naming the host
    (the action's exit status is otherwise data); an unreachable host or a
    rejected elevation raises ``HostConnectionError`` / ``PrivilegeError``
    from either step.
    """
    entries = _supported_entries(inventory)
    if not entries:
        return

    # 1. Create the mount points. ``run`` owns and closes the hosts it
    #    materializes.
    await run(entries, create_mount_points)

    # 2. Alpine's BusyBox losetup lacks -j/--show; install util-linux's apk.
    alpine_entries = [entry for entry in entries if entry.get("family") == "Alpine"]
    if alpine_entries:
        await run(alpine_entries, install_loop_losetup_apk)

    # 3. Provision the loop-backed device, family by family: the filesystem
    #    to format and the escalator to use both come from the static family.
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_family.setdefault(str(entry.get("family", "")), []).append(entry)

    for family, entries in by_family.items():
        # ``gather_action`` re-connects (the deploy closed its hosts) and
        # closes them again when it finishes, so build fresh ones.
        hosts = [Host.from_inventory(entry) for entry in entries]
        doas = family == "Alpine"
        command = loop_command(family)
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
        for name, result in results.items():
            if result["exit_status"] != 0:
                carrier = "doas" if doas else "sudo"
                raise CommandError(
                    name,
                    f"{carrier} {command}",
                    result["exit_status"],
                    result["stderr"],
                )


async def _provision(
    inventory: list[dict[str, Any]],
    provisioners: dict[str, Callable[[Host], Generator[OperationRequest]]],
) -> None:
    """Drive one family-keyed deploy table across the matching hosts.

    The shared body of the three public helpers below: group the inventory by
    ``family``, then ``run`` each family's deploy -- and only that one -- to
    completion over the real SSH transport. ``run`` materializes and closes its
    own hosts, so every step is an independent barrier. An entry of a family the
    table does not know is left alone entirely.
    """
    for family, deploy in provisioners.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def provision_server_tools(inventory: list[dict[str, Any]]) -> None:
    """Install ``lsb_release``, the locale tooling and ``curl`` on every host.

    The Ubuntu and Alpine deploys run through :data:`TOOL_PROVISIONERS`; the
    RedHat entries go to :func:`provision_redhat_tools`, which has to interleave
    an action between its two deploys. Returns nothing and prints nothing -- it
    is a pure helper; the caller owns the output. An unreachable host or a
    rejected escalation raises ``HostConnectionError`` / ``PrivilegeError``; a
    failed install raises ``CommandError`` naming the host and the package
    command. With no host of a family in the inventory that family's step is
    skipped.
    """
    await _provision(inventory, TOOL_PROVISIONERS)
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if redhat:
        await provision_redhat_tools(redhat)


async def provision_kmod(inventory: list[dict[str, Any]]) -> None:
    """Install the ``kmod`` package (the ``modprobe`` binary) on every host."""
    await _provision(inventory, KMOD_PROVISIONERS)


async def provision_locale_gen(inventory: list[dict[str, Any]]) -> None:
    """Seed ``/etc/locale.gen`` on the two families that ship none.

    ``server.locale``'s definition-line lookup runs before its change gate, so
    the RedHat and Alpine hosts need the file for the request to be evaluable at
    all. The Ubuntu family is skipped: its ``locales`` package already owns the
    real file. Same error contract and same no-host-of-family behaviour as
    :func:`provision_server_tools`.
    """
    await _provision(inventory, LOCALE_GEN_PROVISIONERS)


async def provision_web_server(inventory: list[dict[str, Any]]) -> None:
    """Install the family's web server (plus ``curl`` on Alpine).

    ``server.wait_service`` and the OpenRC wait poll a service the image has to
    have installed first. The aggregate server wave starts and enables it; the
    examples rely on that running unit rather than starting it themselves.
    """
    await _provision(inventory, WEB_PROVISIONERS)


def _is_mount_marker(line: str) -> bool:
    """Whether one marker line names mount storage provisioning added."""
    return line.startswith("mount-point:") or line in ("backing-image", "device-link")


def _mount_teardown() -> str:
    """The marker-gated mount storage teardown compound command.

    The host runs this only after the marker preflight confirmed a marker, and
    the script still checks the marker itself so every step touches only what
    provisioning recorded: unmount a marked mount point, detach the loop devices
    attached to a marked backing image and remove that image, then drop a marked
    symlink. ``set -e`` so a failing umount is reported instead of hidden behind
    a trailing guard that always succeeds.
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


MOUNT_TEARDOWN_COMMAND = f"sh -c {shlex.quote(_mount_teardown())}"


def remove_mount_points(host: Host) -> Generator[OperationRequest]:
    """Remove the mount points provisioning recorded creating.

    Only points whose ``mount-point:<path>`` token is in the host's marker are
    yielded, so pre-existing directories are left alone.
    """
    lines = MARKER_LINES.get(host.name, ())
    doas = host.family == "Alpine"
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


def unseed_locale_gen_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: delete the seeded ``/etc/locale.gen`` when provisioning recorded it."""
    if "locale-gen" not in MARKER_LINES.get(host.name, ()):
        return
    yield op(
        files.file,
        name="Remove the /etc/locale.gen seed",
        path=LOCALE_GEN_PATH,
        present=False,
        sudo=True,
    )


def unseed_locale_gen_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: the same seed removal, elevated through ``doas``."""
    if "locale-gen" not in MARKER_LINES.get(host.name, ()):
        return
    yield op(
        files.file,
        name="Remove the /etc/locale.gen seed",
        path=LOCALE_GEN_PATH,
        present=False,
        doas=True,
    )


def remove_packages_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the packages provisioning recorded installing."""
    packages = _recorded_packages(MARKER_LINES.get(host.name, ()))
    if not packages:
        return
    yield op(
        apt.packages,
        name=f"Remove {', '.join(packages)}",
        packages=packages,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_packages_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the packages provisioning recorded installing."""
    packages = _recorded_packages(MARKER_LINES.get(host.name, ()))
    if not packages:
        return
    yield op(
        dnf.packages,
        name=f"Remove {', '.join(packages)}",
        packages=packages,
        present=False,
        sudo=True,
    )


def remove_packages_apk(host: Host) -> Generator[OperationRequest]:
    """Alpine: delete the packages provisioning recorded installing."""
    packages = _recorded_packages(MARKER_LINES.get(host.name, ()))
    if not packages:
        return
    yield op(
        apk.packages,
        name=f"Remove {', '.join(packages)}",
        packages=packages,
        present=False,
        doas=True,
    )


def remove_provisioning_marker(host: Host) -> Generator[OperationRequest]:
    """Delete the marker last, once every recorded reversal is requested."""
    if not MARKER_LINES.get(host.name, ()):
        return
    doas = host.family == "Alpine"
    yield op(
        files.file,
        name="Remove the server provisioning marker",
        path=MARKER_PATH,
        present=False,
        sudo=not doas,
        doas=doas,
    )


def deprovision_ubuntu(host: Host) -> Generator[OperationRequest]:
    """Ubuntu teardown: recorded packages, then the marker."""
    yield from remove_packages_apt(host)
    yield from remove_provisioning_marker(host)


def deprovision_redhat(host: Host) -> Generator[OperationRequest]:
    """RedHat teardown: recorded locale seed, packages, then the marker."""
    yield from unseed_locale_gen_dnf(host)
    yield from remove_packages_dnf(host)
    yield from remove_provisioning_marker(host)


def deprovision_alpine(host: Host) -> Generator[OperationRequest]:
    """Alpine teardown: recorded locale seed, packages, then the marker."""
    yield from unseed_locale_gen_apk(host)
    yield from remove_packages_apk(host)
    yield from remove_provisioning_marker(host)


DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": deprovision_ubuntu,
    "RedHat": deprovision_redhat,
    "Alpine": deprovision_alpine,
}


async def _run_shell(entries: list[dict[str, Any]], command: str, *, doas: bool) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check exits."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            prefix = "doas " if doas else "sudo "
            raise CommandError(
                name, f"{prefix}{command}", result["exit_status"], result["stderr"]
            )


async def _record_provisioning_delta(entries: list[dict[str, Any]]) -> None:
    """Gather package and path facts into :data:`PROVISION_DELTA`.

    One package-fact gather per family, then one path-fact gather per recorded
    path over freshly built hosts; both close their hosts in a ``finally``. An
    existing marker's lines are merged into the delta, so a rerun after a
    partial provisioning failure keeps the original record of what provisioning
    added.
    """
    PROVISION_DELTA.clear()
    packages_by_host: dict[str, set[str]] = {}
    for family, fact in PACKAGE_FACTS.items():
        family_entries = [
            entry for entry in entries if entry.get("family") == family
        ]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            packages = await gather_fact(hosts, fact)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in family_entries:
            packages_by_host[entry["host"]] = {
                package["name"] for package in packages.get(entry["host"], [])
            }

    hosts = [Host.from_inventory(entry) for entry in entries]
    markers: dict[str, Any]
    paths: dict[str, dict[str, Any]] = {}
    try:
        markers = await gather_fact(hosts, FileContents, MARKER_PATH)
        for path in (LOCALE_GEN_PATH, *MOUNT_POINTS, BACKING_IMAGE, DEVICE_LINK):
            paths[path] = await gather_fact(hosts, File, path)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for entry in entries:
        name = entry["host"]
        family = entry["family"]
        delta = set(_parse_marker(markers.get(name)))
        installed = packages_by_host.get(name, set())
        for package in FAMILY_PACKAGES[family]:
            if not _package_present(installed, package):
                delta.add(f"package:{package}")
        if (
            family in LOCALE_GEN_PROVISIONERS
            and paths[LOCALE_GEN_PATH].get(name) is None
        ):
            delta.add("locale-gen")
        for point in MOUNT_POINTS:
            if paths[point].get(name) is None:
                delta.add(f"mount-point:{point}")
        if paths[BACKING_IMAGE].get(name) is None:
            delta.add("backing-image")
        if paths[DEVICE_LINK].get(name) is None:
            delta.add("device-link")
        if delta:
            PROVISION_DELTA[name] = delta


async def _record_markers(entries: list[dict[str, Any]]) -> None:
    """Gather each supported host's marker into :data:`MARKER_LINES`.

    A host with no marker file reads as an empty tuple, so teardown treats it
    as carrying no provisioning delta and removes nothing.
    """
    MARKER_LINES.clear()
    if not entries:
        return
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        markers = await gather_fact(hosts, FileContents, MARKER_PATH)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        MARKER_LINES[entry["host"]] = _parse_marker(markers.get(entry["host"]))


async def provision_server(inventory: list[dict[str, Any]]) -> None:
    """Provision every piece of supporting software the server examples drive.

    Only entries whose static family is supported are touched. A preflight
    gathers each family's installed-packages fact, any existing marker and the
    locale/mount path facts into :data:`PROVISION_DELTA`; a marker deploy then
    writes :data:`MARKER_PATH` on each host with a delta before any install
    runs, so teardown can reverse exactly what this helper added. The full
    prerequisite follows in dependency order: mount storage (mount points then
    the loop-backed device), the tool packages (EPEL, probe, install on RedHat;
    one deploy on Ubuntu/Alpine), ``kmod``, the ``/etc/locale.gen`` seeds and
    the family web servers. Returns nothing and prints nothing; the caller owns
    the output.
    """
    supported = _supported_entries(inventory)
    if not supported:
        return
    await _record_provisioning_delta(supported)
    marked = [
        entry for entry in supported if PROVISION_DELTA.get(entry["host"])
    ]
    if marked:
        await run(marked, record_provisioning_marker)
    await provision_mounts(supported)
    await provision_server_tools(supported)
    await provision_kmod(supported)
    await provision_locale_gen(supported)
    await provision_web_server(supported)


async def deprovision_server(inventory: list[dict[str, Any]]) -> None:
    """Reverse the provisioning delta recorded in each host's marker.

    Only entries whose static family is supported are touched. A marker
    preflight reads :data:`MARKER_PATH` into :data:`MARKER_LINES`; a host with
    no marker carries no provisioning delta and is left alone. For the marked
    hosts, the marker-gated mount storage teardown runs first (one per-family
    ``Shell`` barrier), then the marker-recorded mount-point directories, locale
    seeds and packages, and finally the marker itself. Packages, files and
    mounts that pre-existed provisioning are never requested. Same error
    contract as the provisioners: ``HostConnectionError`` / ``PrivilegeError``
    for transport and escalation failures, ``CommandError`` naming the host for
    a failing command. Example residue -- stopped services, keys and files
    examples created -- is undone by the examples themselves, not here.
    """
    supported = _supported_entries(inventory)
    if not supported:
        return
    await _record_markers(supported)
    active = [entry for entry in supported if MARKER_LINES.get(entry["host"])]
    if not active:
        return

    # Barrier: the marker-gated mount storage teardown, family by family -- the
    # Alpine host has no sudo, so its action rides doas.
    mount_active = [
        entry
        for entry in active
        if any(_is_mount_marker(line) for line in MARKER_LINES[entry["host"]])
    ]
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in mount_active:
        by_family.setdefault(str(entry.get("family", "")), []).append(entry)
    for family, entries in by_family.items():
        await _run_shell(entries, MOUNT_TEARDOWN_COMMAND, doas=family == "Alpine")

    # Barrier: the marker-recorded mount point directories.
    if mount_active:
        await run(mount_active, remove_mount_points)

    # Barriers, per family: recorded locale seeds, recorded packages, then the
    # marker itself (deleted last by the family's deprovisioner).
    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in active if entry.get("family") == family]
        if entries:
            await run(entries, deploy)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help=(
            "whether the server supporting software should be present (True) "
            "or absent (False)"
        ),
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    supported = _supported_entries(inventory)
    hosts = [entry["host"] for entry in supported]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} server "
        f"supporting software on: {', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_server(supported)
        else:
            await deprovision_server(supported)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message --
        # no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== server supporting software ready ==")
    else:
        print("== server supporting software removed ==")


if __name__ == "__main__":
    asyncio.run(main())
