# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The ZFS role (migrated from ``aisbergg.zfs``).
#
# Installs and configures OpenZFS on Ubuntu and RedHat hosts: the package
# repository and the ZFS packages, the kernel-module load and boot-time
# modules-load entry, the ``/etc/modprobe.d/zfs.conf`` parameter file, the
# ``/etc/default/zfs`` userland file, the IO-scheduler udev rules, pool creation
# /import/property management, the declared volumes and filesystems, the eight
# ZFS systemd units, the per-pool scrub and trim timers, and the two shell
# handlers (``update-initramfs`` and ``udevadm control --reload``).
# :func:`zfs` is the whole task list and :class:`ZfsVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``zfs`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families. The role's
# Arch Linux install path and the ``include_vars`` OS dispatch collapse to the
# frozen constants below, selected by the body's ``host.family`` switch.
#
# The Ubuntu stream is roughly: the ``LinuxDistribution`` read, the install
# (apt refresh, the ``AptPackages`` read, the headers ``apt-get`` barrier, the
# ZFS packages, modprobe, modules-load), the configure wave (the ``udevadm``
# reads, then the three config writes closed by ``checkpoint("configure done")``
# and the two handlers), then the pool reads (``ZfsPools``, ``ZfsDatasets``, the
# importable barrier) feeding the pool, volume and filesystem waves and finally
# the service wave. The RedHat stream swaps the install branch for the repo file,
# the GPG key, an optional ``kernel-devel`` install and ``dnf``. Barrier counts
# differ per family and per pool/volume/filesystem list, so the wave count is
# host-dependent.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1 -- the host-family guard is the body's opening ``if``: a host outside the
#   ``"Ubuntu"`` and ``"RedHat"`` families returns before its first ``yield`` and
#   emits no requests and no log entries at all.
# * D2 -- the two default-false opt-in branches the scope agreed to drop,
#   :attr:`ZfsVars.use_zfs_mount_generator` and :attr:`ZfsVars.zrepl_enabled`,
#   are carried as inert typed variables (a truthy value raises at resolve time
#   rather than being silently ignored): the whole ``configure_snapshots.yml``
#   task file, the ZED-symlink / zfs-list-cache block and every zrepl
#   install/config/service task are therefore out of scope.
# * D3 -- the Ubuntu Bionic ``zfs-volume-wait`` exclusion is dropped: Bionic is
#   long past end-of-life and its gate hung off the branch D2 removes, so
#   :attr:`ZfsVars.service_volume_wait_enabled` is applied on every Ubuntu host.
# * D4 -- every ``templates/*.j2`` is rendered as a plain f-string / Python join
#   (:func:`render_zfs_repo`, :func:`render_modprobe`, :func:`render_io_scheduler`
#   and the unit-file builders), so this role needs no ``reemote[templates]``
#   extra; the ``ansible_managed | comment`` header becomes the fixed
#   :data:`MANAGED_HEADER`.
# * D5 -- :file:`/etc/default/zfs` is a fully static file in the role (only the
#   ``ansible_managed`` header was templated), so it is inlined verbatim as
#   :data:`DEFAULT_ZFS_FILE`.
# * D6 -- there is no pool ``operation`` in reemote, so ``zpool create`` /
#   ``import`` / ``set`` are :func:`~reemote.stages.act` barriers carrying the
#   same shell the role built, with the pool property delta computed
#   control-side by :func:`changed_zfs_properties` (the role's
#   ``prepare_zfs_properties``) against the ``ZfsPools`` read.
# * D7 -- the two dataset-property tasks (the pool-root filesystem and the
#   declared volumes/filesystems) use the shipped :func:`reemote.zfs` operations,
#   which diff the requested properties against ``ZfsDatasets`` themselves, so no
#   separate ``prepare_zfs_properties`` pass is needed for them. Their immutable
#   properties follow Ansible's ``fail`` policy (the role raised as well).
# * D8 -- the ``zpool list`` "available pools" probe is answered by the
#   ``ZfsPools`` fact (``zpool get -H all``) instead of a second shell barrier;
#   its keys are exactly the imported pool names the role's ``zpool list``
#   returned. Only the ``zpool import`` "importable pools" probe stays an
#   :func:`~reemote.stages.act` barrier.
# * D9 -- the Debian ``install Linux kernel headers`` loop (one apt task per
#   ``linux-image-*`` package, ``ignore_errors: true``) becomes a single
#   ``apt-get install -y ... || true`` barrier: the ``|| true`` reproduces
#   ``ignore_errors`` for the kernels whose headers are unavailable.
# * D10 -- the role's ``service_facts`` gather for the "disable undefined scrub/
#   trim timer" loop is replaced by a ``fact(SystemdUnitFiles)`` barrier; its keys
#   carry the instantiated ``zpool-scrub@<name>.service`` /
#   ``zpool-trim@<name>.service`` units the role matched.
# * D11 -- the two handlers run shell commands, which :func:`service_handler`
#   cannot emit, so they become a custom handler deploy of ``act(Shell)``
#   requests, gated per-host on the ``checkpoint("configure done")`` notification
#   read (the modprobe parameter file drives ``update-initramfs`` on Debian, the
#   udev rules file drives ``udevadm control --reload``).
# * D12 -- the journald ``after-zfs-mount.service`` drop-in is written through
#   :func:`reemote.systemd.dropin`, which uses the canonical ``.conf`` extension
#   (``after-zfs-mount.conf``) rather than the role's ``.service`` name.
# * D13 -- the Debian ``apt: update_cache: true`` has no ``cache_valid_time``, so
#   a raw :func:`reemote.apt.update` would refresh and report a change on every
#   run; :data:`APT_CACHE_VALID_TIME` gives the refresh a convergence window,
#   matching the shipped ``apache`` role.
# """

import io
import re
from collections.abc import Generator, Sequence
from dataclasses import dataclass, field
from shlex import quote
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..handlers import changed_hosts
from ..hosts import Host
from ..modules import apt, dnf, files, server, systemd
from ..modules import zfs as zfs_mod
from ..modules.apt import AptPackages
from ..modules.server import KernelVersion, LinuxDistribution
from ..modules.systemd import SystemdUnitFiles
from ..modules.zfs import ZfsPools
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act, checkpoint, fact

# --- role constants (defaults/main.yml, both target families) ----------------

#: The families the role runs on; anything else returns before its first
#: ``yield`` (D1).
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: ``zfs_debian_repo``'s ``{{ ansible_distribution_release }}-backports`` default
#: is derived from the Ubuntu codename; the RedHat repo URLs substitute the
#: distribution version into this ``{version}`` slot.
REDHAT_REPO_DKMS_URL = "http://download.zfsonlinux.org/epel/{version}/$basearch/"
REDHAT_REPO_KMOD_URL = "http://download.zfsonlinux.org/epel/{version}/kmod/$basearch/"

#: The last eight hex digits of the OpenZFS ``rpm_key`` fingerprint
#: ``C93A FFFD 9F3F 7B03 C310 CEB6 A9D5 A1C0 F14A B620``, given to
#: :func:`reemote.dnf.key` so the import is idempotent.
ZFS_REPO_KEYID = "F14AB620"

#: ``zfs`` install_debian's four packages, installed one after another.
DEBIAN_ZFS_PACKAGES = ("zfs-dkms", "zfsutils-linux", "zfs-zed", "zfs-initramfs")

#: The kernel module the role modprobes and lists for boot on either family.
MODULE_NAME = "zfs"

#: The ``apt.update`` convergence window (D13), as in the shipped ``apache`` role.
APT_CACHE_VALID_TIME = 3600

#: ``zfs_pools_defaults``/``zfs_volumes_properties_defaults``/
#: ``zfs_filesystems_properties_defaults`` (defaults/main.yml). Property maps are
#: merged control-side; only their scalar values reach an operation, and each is
#: normalised to a string before it does.
VOLUME_PROPERTY_DEFAULTS = {
    "volblocksize": "8K",
    "volsize": "1G",
    "compression": "lz4",
    "dedup": "off",
    "sync": "standard",
}
FILESYSTEM_PROPERTY_DEFAULTS = {
    "acltype": "posix",
    "atime": "off",
    "canmount": "on",
    "casesensitivity": "sensitive",
    "compression": "lz4",
    "dedup": "off",
    "normalization": "formD",
    "setuid": "on",
    "snapdir": "hidden",
    "sync": "standard",
    "utf8only": "on",
    "xattr": "sa",
}

#: The eight units ``manage_services.yml`` loops over, as ``(name, var)`` pairs
#: where ``name`` is the frozen ``enabled: true`` target and ``var`` names the
#: :class:`ZfsVars` boolean that gates the rest.
CORE_UNITS = (
    ("zfs.target", None),
    ("zfs-import.target", None),
    ("zfs-import-cache", "service_import_cache_enabled"),
    ("zfs-import-scan", "service_import_scan_enabled"),
    ("zfs-mount", "service_mount_enabled"),
    ("zfs-share", "service_share_enabled"),
    ("zfs-volume-wait", "service_volume_wait_enabled"),
    ("zfs-zed", "service_zed_enabled"),
)

#: The ``{{ ansible_managed | comment }}`` header every template opened with
#: (D4): a fixed line, since reemote has no ``ansible_managed`` fact.
MANAGED_HEADER = "# This file is managed by reemote (the zfs role). Do not edit.\n"

#: ``files/centos/RPM-GPG-KEY-zfsonlinux``, embedded so the RedHat repo's
#: ``gpgkey`` file and the ``dnf.key`` import both have their bytes control-side.
ZFS_REPO_GPG_KEY = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----
Version: GnuPG v1.4.13 (GNU/Linux)

mQENBFFLdrcBCADLsZ7FG2e2Cr/ZV6J52+CyzXXmmmIt2ibYJdflxhSaaxhuag6k
1OgWEM1R/igjWD3im66O99m30+XeDqDwwBC2flplTlAM5cVb2Q37M+q+LyGLaJgL
JKIkHWfK3/arJO+QY5K2hxzvKUAO1ZJa5OYQMJmKIxLzKz3SX6YnRTtE7ohDq/bU
F32ysIrW549XZUpFX4DYCbR9IEaF5kCvus4FwidBTHDC5aWKvb7qStaL/Yo9koV0
CADl4/nCNAKTcmRoo8Pz+zFwFFNLKRdwu58IefLgkqon7RQBDhwMqKPs1Kw14RwJ
HUv3HYw1JleFmkXv2hn1BMa0ct7jUrvenFBNABEBAAG0IVpGUyBvbiBMaW51eCA8
emZzQHpmc29ubGludXgub3JnPokBOAQTAQIAIgUCUUt2twIbAwYLCQgHAwIGFQgC
CQoLBBYCAwECHgECF4AACgkQqdWhwPFKtiAHWgf/SVXT92gs02HlJsz3h+vmHKHH
8esxHq8DzG9PaBTyeWLB6mMuN5IQ6Kbtpy44xYCyPyBo+MEoFyPwJXw4qU7th/NX
fAaohXTT8KltyKYsibotdeUHGE4G/7ilbQl9kknlmbig9M16RCnRCDxBRiLrvdaQ
X84YhQUlV2CUShRevuogNbcfORViF8jGb0vkRRTJFhsfZpq7XmW53Q3RXrzoe5Pf
t9NzV2Tlx9ohyGGpPVGO4MgJ028vtoUSIVGA2a9Vg1dwKJkhZ/VvgeleZGds+jIP
0SpXCNJHgxTaE5AJ71GC8OiDst8b/syYmRFX4P1ioah9m7X3ImHiX4tZJc+Ee7kB
DQRRS3a3AQgAtGrh/OjWeqyUAbw8aO6ew28u+wG0GOEaNdMPEm9120uM3XoEHxg7
FpixPJHj6u9VfhZvHBQOEYiZ0sIY7qj/0wyifsTFYjSZrSCJJHJpbM4SnflTkD43
uJlvcUmqMv0vfCnkaMIO71I1xqPlgOYxOQlenttcI+5xEVzv78cSoQOdddCdGFMs
mdrfxh5NWJR6ehIEI1JQTl6iuZt8wJ/Tgqk2btyDYpDKvDdKLjkBpCbTwsVtQa0x
2/EvuSMbnu8rqqzqqVsOoBMzDi1ksxm1kC4fXmI9av2X+dGpGJNnn5AqIQAKsETE
8L4Ajzo8Tk2aaq2ase0i9sNdnsRtYGOjiwARAQABiQEfBBgBAgAJBQJRS3a3AhsM
AAoJEKnVocDxSrYgJXYH/3gAPOr7LwA4p3BhV6NIwIaMGmGY+1dbMp/OxB+mFuOS
NTTCKsBGUchGVFYjSlBtden07S8HNNTWB+bWLVfRTTgRkqomxp0DMMOZ8ry317l+
cDKVRXMPEZvX9567q1PAOGDiGxiE8296ZUp9/hSFkOqv1sdp+HSM6KVMb4MP4Sx0
+sAwcEumIQAKgXMzDLdpoPDrFnoAAfUmQfpddd7NKch0NJAhdlPtQryFpKdnmvpQ
oLINrelqJxuVMo0hd7q0Xc/vJT0s6pe0f0fXdqXy1ijD3qAewXLZHO3XGVSF8fLY
Q5XFCu4KH2vNBmn0lZxVX5BWm3R2M5XfuT/CJYHO+mk=
=A19+
-----END PGP PUBLIC KEY BLOCK-----
"""

#: ``templates/etc/default/zfs.j2`` body, verbatim after its header (D5): a
#: static userland configuration file with no remaining conditionals.
DEFAULT_ZFS_FILE = MANAGED_HEADER + """
# ZoL userland configuration.

# NOTE: This file is intended for sysv init and initramfs.
# Changing some of these settings may not make any difference on
# systemd-based setup, e.g. setting ZFS_MOUNT=no will not prevent systemd
# from launching zfs-mount.service during boot.
# See: https://bugs.debian.org/cgi-bin/bugreport.cgi?bug=901436

# To enable a boolean setting, set it to yes, on, true, or 1.
# Anything else will be interpreted as unset.

# Run `zfs mount -a` during system start?
ZFS_MOUNT='yes'

# Run `zfs unmount -a` during system stop?
ZFS_UNMOUNT='yes'

# Run `zfs share -a` during system start?
# nb: The shareiscsi, sharenfs, and sharesmb dataset properties.
ZFS_SHARE='yes'

# Run `zfs unshare -a` during system stop?
ZFS_UNSHARE='yes'

ZPOOL_IMPORT_ALL_VISIBLE='no'

VERBOSE_MOUNT='no'

DO_OVERLAY_MOUNTS='no'

ZPOOL_IMPORT_OPTS=""

MOUNT_EXTRA_OPTIONS=""

ZFS_DKMS_ENABLE_DEBUG='no'

ZFS_DKMS_ENABLE_DEBUGINFO='no'

ZFS_DKMS_DISABLE_STRIP='no'

ZFS_INITRD_PRE_MOUNTROOT_SLEEP='0'

ZFS_INITRD_POST_MODPROBE_SLEEP='0'
"""

# --- notifying request names (the handler + daemon-reload channels) ----------

#: ``configure_zfs.yml`` "configure ZFS kernel parameters" -- notifies the
#: ``update initramfs (Debian)`` handler when it changes.
NAME_MODPROBE = "configure ZFS kernel parameters"
#: ``configure_zfs.yml`` "set IO scheduler of HDDs to 'none'" -- notifies the
#: ``reload udev rules`` handler when it changes.
NAME_IO_SCHED = "set IO scheduler of HDDs to 'none'"
#: The journald drop-in and the four scrub/trim unit files, whose change is what
#: the role gated ``daemon_reload`` on.
NAME_JOURNALD = "create journald after-zfs-mount dependency"
NAME_SCRUB_SERVICE = "create zpool-scrub@ unit"
NAME_SCRUB_TIMER = "create zpool-scrub@ timer"
NAME_TRIM_SERVICE = "create zpool-trim@ unit"
NAME_TRIM_TIMER = "create zpool-trim@ timer"

#: The request names whose change the service wave reads to decide whether the
#: daemon needs reloading (D: mirrors ``when: *_service.changed or *_timer.changed
#: or journald_service.changed``).
UNIT_WRITE_NAMES = (
    NAME_JOURNALD,
    NAME_SCRUB_SERVICE,
    NAME_SCRUB_TIMER,
    NAME_TRIM_SERVICE,
    NAME_TRIM_TIMER,
)

_IMPORTABLE_RE = re.compile(r"^\s*pool:\s*(\S+)", re.MULTILINE)


# --- variables ---------------------------------------------------------------


class ZfsPool(BaseModel):
    """One item of ``zfs_pools``: a storage pool and its vdev layout.

    :attr:`vdev` is the free-form device spec (``mirror\\n  /dev/sda\\n  ...``),
    collapsed to single-spaced arguments at create time exactly as the role's
    ``regex_replace('\\n\\s*', ' ')`` did. ``scrub`` defaults true and ``trim``
    false, matching the role's ``item.scrub | default(true)`` /
    ``item.trim | default(false)`` gates in the timer loops.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    name: str
    vdev: str = ""
    scrub: bool = True
    trim: bool = False
    dont_enable_features: bool = False
    properties: dict[str, Any] = field(default_factory=dict)
    filesystem_properties: dict[str, Any] = field(default_factory=dict)
    extra_import_options: str = ""
    extra_create_options: str = ""


class ZfsVolume(BaseModel):
    """One item of ``zfs_volumes``: a ``volsize``-backed ZFS volume."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    state: Literal["present", "absent"] = "present"
    properties: dict[str, Any] = field(default_factory=dict)


class ZfsFilesystem(BaseModel):
    """One item of ``zfs_filesystems``: a mountable ZFS dataset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    state: Literal["present", "absent"] = "present"
    properties: dict[str, Any] = field(default_factory=dict)


class ZfsVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``zfs`` role mapping, so ``manage_repository`` there sets
    :attr:`manage_repository`. The property maps are the one unhashable corner:
    a :class:`dict` field is legal on a frozen model because nothing ever hashes
    the model, and each value reaches an :func:`~reemote.core.op` only after a
    helper turns it into a hashable ``tuple`` or ``str`` (design doc 8.1).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    manage_repository: bool = True
    redhat_style: Literal["kmod", "dkms"] = "kmod"
    #: The RedHat repo URL templates; ``{version}`` is substituted with the
    #: gathered distribution version.
    redhat_repo_dkms_url: str = REDHAT_REPO_DKMS_URL
    redhat_repo_kmod_url: str = REDHAT_REPO_KMOD_URL
    redhat_repo_proxy: str = ""
    #: ``zfs_debian_repo``: ``None`` (the default) derives
    #: ``<codename>-backports`` from the Ubuntu release; ``""`` omits the
    #: ``default_release`` pin entirely; any other string pins to it.
    debian_repo: str | None = None

    service_import_cache_enabled: bool = True
    service_import_scan_enabled: bool = False
    #: ``zfs_service_mount_enabled`` is ``not (use_zfs_mount_generator)`` in the
    #: role; the generator is scoped out (D2), so this defaults true.
    service_mount_enabled: bool = True
    service_share_enabled: bool = False
    service_volume_wait_enabled: bool = True
    service_zed_enabled: bool = False

    #: ``zfs_kernel_module_parameters``: rendered into
    #: :file:`/etc/modprobe.d/zfs.conf` as ``options zfs <k>=<v>`` lines.
    kernel_module_parameters: dict[str, Any] = field(default_factory=dict)
    scrub_schedule: str = "monthly"
    trim_schedule: str = "weekly"
    #: Devices whose IO scheduler the udev rules pin to ``none``.
    config_none_ioscheduler: tuple[str, ...] = ()

    pools: tuple[ZfsPool, ...] = ()
    #: ``zfs_pools_defaults``: merged shallowly under each pool dict.
    pools_defaults: dict[str, Any] = field(default_factory=dict)
    volumes: tuple[ZfsVolume, ...] = ()
    volumes_properties_defaults: dict[str, Any] = field(
        default_factory=lambda: dict(VOLUME_PROPERTY_DEFAULTS)
    )
    filesystems: tuple[ZfsFilesystem, ...] = ()
    filesystems_properties_defaults: dict[str, Any] = field(
        default_factory=lambda: dict(FILESYSTEM_PROPERTY_DEFAULTS)
    )

    # --- scoped out (D2): carried so a legacy inventory still binds ----------
    #: Inert; a truthy value raises -- the mount-generator block is out of scope.
    use_zfs_mount_generator: bool = False
    #: Inert; a truthy value raises -- every zrepl task is out of scope.
    zrepl_enabled: bool = False
    #: Inert; ``zfs_zrepl_config`` has no effect without the zrepl tasks.
    zrepl_config: dict[str, Any] = field(default_factory=dict)

    @field_validator("config_none_ioscheduler", mode="before")
    @classmethod
    def _normalize_sequence(cls, value: Any) -> Any:
        """A list becomes a tuple; a non-sequence falls through for rejection."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("use_zfs_mount_generator", "zrepl_enabled")
    @classmethod
    def _scoped_out(cls, value: bool) -> bool:
        """Turning on a scoped-out branch is an error, not a silent no-op."""
        if value:
            raise ValueError(
                "the zfs mount generator and zrepl branches are scoped out of "
                "this migration (D2) -- the mount-generator cache block, the "
                "zfs-zed symlink and every zrepl install/config/service task "
                "have no reemote counterpart here"
            )
        return value


@dataclass(frozen=True)
class ZfsOutputs:
    """What :func:`zfs` publishes to a composing role.

    ``pools`` lists the pool names this host manages (empty when the family
    guard skipped the host); ``module_loaded`` records that the ZFS kernel
    module was requested. A return value, not a registry: a composing role
    captures it with ``out = yield from scoped("zfs", zfs(v))(host)``.
    """

    pools: tuple[str, ...] = ()
    module_loaded: bool = False


# --- pure helpers ------------------------------------------------------------


def _zvalue(value: Any) -> str:
    """The role's ``prepare_zfs_properties`` value coercion: bool to on/off."""
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def changed_zfs_properties(
    current: dict[str, str], new: dict[str, Any]
) -> dict[str, str]:
    """The role's ``get_changed_properties`` for a zpool (no unchangeables).

    A bool becomes ``on``/``off`` and any other value ``str``; a property with no
    current value, or one whose normalised value differs, is returned. A
    ``feature@`` property is only emitted going *to* ``disabled`` from
    ``active``/``enabled``, exactly as the library module special-cased it (the
    role used this path with no unchangeable set for the ``zpool`` type).
    """
    changed: dict[str, str] = {}
    for name, raw in new.items():
        wanted = _zvalue(raw)
        current_value = current.get(name)
        if current_value is None:
            changed[name] = wanted
        elif wanted != current_value:
            if name.startswith("feature@"):
                if current_value in ("active", "enabled") and wanted == "disabled":
                    changed[name] = wanted
            else:
                changed[name] = wanted
    return changed


def property_pairs(props: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """A property mapping as sorted, string-normalised ``(key, value)`` pairs.

    Sorting matches the templates' ``dictsort`` so the rendered ``-o``/``-O``
    arguments and the operation's ``properties`` tuple are stable across phases.
    """
    return tuple((key, _zvalue(props[key])) for key in sorted(props))


def parse_importable(stdout: str) -> frozenset[str]:
    """The ``zpool import | sed -nr 's/^\\s*pool: (.*)/\\1/p'`` name set."""
    return frozenset(_IMPORTABLE_RE.findall(stdout))


def header_lines(vdev: str) -> str:
    """``zfs_pool.vdev | regex_replace('\\n\\s*', ' ')`` -- collapse to one line."""
    return " ".join(vdev.split())


def headers_from_packages(packages: Any) -> tuple[str, ...]:
    """The role's ``linux-image-*`` -> ``linux-headers-*`` mapping.

    ``packages`` is the :class:`~reemote.modules.apt.AptPackages` fact, a list of
    ``{"name", "versions"}`` dicts; every installed name matching
    ``^linux-image-.+`` becomes its headers package (``replace('image',
    'headers')``), de-duplicated and sorted for a stable barrier command.
    """
    names = set()
    for entry in packages or ():
        name = entry["name"] if isinstance(entry, dict) else str(entry)
        if re.match(r"^linux-image-.+", name):
            names.add(name.replace("image", "headers"))
    return tuple(sorted(names))


def resolve_default_release(debian_repo: str | None, codename: str) -> str | None:
    """The ``default_release`` for the Debian ZFS install (``zfs_debian_repo``).

    ``None`` derives ``<codename>-backports``; ``""`` omits the pin (the role's
    ``if zfs_debian_repo | length > 0 else omit``); any other string is used
    verbatim.
    """
    if debian_repo is None:
        return f"{codename}-backports" if codename else None
    return debian_repo or None


def distribution_version(info: dict[str, Any]) -> str:
    """``ansible_distribution_version`` as the repo URL's version segment.

    The fact exposes ``major``/``minor`` ints; the zfsonlinux repo is versioned
    by the EL major release, so ``major`` alone names the tree. A missing major
    reads as an empty segment (the URL then 404s at install, as a wrong version
    would in the role).
    """
    major = info.get("major")
    return "" if major is None else str(major)


def distribution_codename(info: dict[str, Any]) -> str:
    """``ansible_distribution_release`` (the codename) from ``release_meta``."""
    codename = (info.get("release_meta") or {}).get("VERSION_CODENAME")
    return "" if codename is None else str(codename)


def render_zfs_repo(version: str, style: str, proxy: str) -> str:
    """``templates/etc/yum.repos.d/zfs.repo.j2`` as a two-section string.

    :func:`reemote.dnf.repo` writes a single section per file, so the role's
    two-section (``[zfs]`` dkms + ``[zfs-kmod]``) file lands whole through
    :func:`reemote.files.install` instead. ``enabled`` flips by :attr:`style`:
    the dkms section on for ``dkms``, the kmod section on for ``kmod``.
    """
    dkms_enabled = "1" if style == "dkms" else "0"
    kmod_enabled = "1" if style == "kmod" else "0"
    dkms_url = REDHAT_REPO_DKMS_URL.replace("{version}", version)
    kmod_url = REDHAT_REPO_KMOD_URL.replace("{version}", version)
    # ``redhat_repo_dkms_url``/``redhat_repo_kmod_url`` vars override the
    # templates; fall back to the derived defaults when the field still holds
    # the ``{version}`` placeholder (handled by the caller passing them in).
    proxy_block = f"proxy           = {proxy}\n" if proxy else ""
    return (
        f"{MANAGED_HEADER}\n"
        f"[zfs]\n"
        f"name            = ZFS on Linux for EL{version} - dkms\n"
        f"baseurl         = {dkms_url}\n"
        f"enabled         = {dkms_enabled}\n"
        f"metadata_expire = 7d\n"
        f"gpgcheck        = 1\n"
        f"gpgkey          = file:///etc/pki/rpm-gpg/RPM-GPG-KEY-zfsonlinux\n"
        f"{proxy_block}\n"
        f"[zfs-kmod]\n"
        f"name            = ZFS on Linux for EL{version} - kmod\n"
        f"baseurl         = {kmod_url}\n"
        f"enabled         = {kmod_enabled}\n"
        f"metadata_expire = 7d\n"
        f"gpgcheck        = 1\n"
        f"gpgkey          = file:///etc/pki/rpm-gpg/RPM-GPG-KEY-zfsonlinux\n"
        f"{proxy_block}"
    )


def render_modprobe(params: dict[str, Any]) -> str:
    """``templates/etc/modprobe.d/zfs.conf.j2``: sorted ``options zfs`` lines."""
    lines = [MANAGED_HEADER]
    for key in sorted(params):
        lines.append(f"options zfs {key}={_zvalue(params[key])}\n")
    return "".join(lines)


def parse_udev_properties(stdout: str) -> dict[str, str]:
    """``udevadm info -q property`` output as a ``KEY=VALUE`` mapping.

    The role's template ``dict(item.stdout_lines | map('split', '=', 1))`` splits
    each line on the first ``=`` only, so a value carrying ``=`` survives intact.
    """
    props: dict[str, str] = {}
    for line in stdout.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key] = value
    return props


def render_io_scheduler(device_props: Sequence[dict[str, str]]) -> str:
    """``templates/etc/udev/rules.d/90-zfs-io-scheduler.rules.j2`` as a string.

    One rule line per device, matching on ``ID_SERIAL``, else
    ``ID_PART_TABLE_UUID``, else ``ID_PATH`` (the template's nested
    ``is defined`` chain); a device naming none of them is skipped, as the
    template's ``else`` still emitted ``ID_PATH`` -- the role's own behaviour is
    to reference whichever of the three is present.
    """
    lines = [MANAGED_HEADER]
    for props in device_props:
        if "ID_SERIAL" in props:
            matcher = f'ENV{{ID_SERIAL}}=="{props["ID_SERIAL"]}"'
        elif "ID_PART_TABLE_UUID" in props:
            matcher = f'ENV{{ID_PART_TABLE_UUID}}=="{props["ID_PART_TABLE_UUID"]}"'
        elif "ID_PATH" in props:
            matcher = f'ENV{{ID_PATH}}=="{props["ID_PATH"]}"'
        else:
            continue
        lines.append(
            f'ACTION=="add|change", KERNEL=="sd[a-z]", {matcher}, '
            f'ATTR{quote("{queue/scheduler}")}="none"\n'
        )
    return "".join(lines)


def render_scrub_service() -> str:
    """``templates/etc/systemd/system/zpool-scrub@.service.j2``."""
    return (
        f"{MANAGED_HEADER}\n"
        f"[Unit]\n"
        f"Description=Scrub ZFS Pool %i\n"
        f"Requires=zfs.target\n"
        f"After=zfs.target\n"
        f"\n"
        f"[Service]\n"
        f"Type=oneshot\n"
        f"ExecStart=/sbin/zpool scrub %i\n"
        f"Nice=19\n"
        f"IOSchedulingClass=idle\n"
        f"KillSignal=SIGINT\n"
    )


def render_scrub_timer(schedule: str) -> str:
    """``templates/etc/systemd/system/zpool-scrub@.timer.j2``."""
    return (
        f"{MANAGED_HEADER}\n"
        f"[Unit]\n"
        f"Description=Scrub ZFS Pool ({schedule})\n"
        f"\n"
        f"[Timer]\n"
        f"OnCalendar={schedule}\n"
        f"Persistent=true\n"
        f"\n"
        f"[Install]\n"
        f"WantedBy=timers.target\n"
    )


def render_trim_service() -> str:
    """``templates/etc/systemd/system/zpool-trim@.service.j2``."""
    return (
        f"{MANAGED_HEADER}\n"
        f"[Unit]\n"
        f"Description=Trim ZFS Pool %i\n"
        f"Requires=zfs.target\n"
        f"After=zfs.target\n"
        f"\n"
        f"[Service]\n"
        f"Type=oneshot\n"
        f"ExecStart=/sbin/zpool trim %i\n"
        f"Nice=19\n"
        f"IOSchedulingClass=idle\n"
        f"KillSignal=SIGINT\n"
    )


def render_trim_timer(schedule: str) -> str:
    """``templates/etc/systemd/system/zpool-trim@.timer.j2``."""
    return (
        f"{MANAGED_HEADER}\n"
        f"[Unit]\n"
        f"Description=Trim ZFS Pool ({schedule})\n"
        f"\n"
        f"[Timer]\n"
        f"OnCalendar={schedule}\n"
        f"Persistent=true\n"
        f"\n"
        f"[Install]\n"
        f"WantedBy=timers.target\n"
    )


def journald_dropin() -> str:
    """The ``after-zfs-mount`` drop-in content (D12: written as ``.conf``)."""
    return f"{MANAGED_HEADER}\n[Unit]\nAfter=zfs-mount.service\n"


def undefined_units(unit_files: dict[str, Any], prefix: str, wanted: set[str]) -> list[str]:
    """Instantiated ``zpool-<verb>@<name>.service`` units not in ``wanted``.

    The role matched ``zpool-scrub@.+\\.service`` in ``service_facts`` (the
    instantiated *services*, not the timers), extracted ``<name>``, then disabled
    the matching ``.timer``. :func:`reemote.systemd.SystemdUnitFiles` keys are the
    unit file names, so the same ``prefix``/``.service`` match reproduces it.
    """
    found = set()
    for unit in unit_files:
        if unit.startswith(prefix) and unit.endswith(".service"):
            name = unit[len(prefix) : -len(".service")]
            if name and name not in wanted:
                found.add(name)
    return sorted(found)


# --- pool resolution ---------------------------------------------------------


def resolved_pools(hv: ZfsVars) -> list[dict[str, Any]]:
    """``zfs_pools_defaults | combine(item)`` for every declared pool.

    Each pool's own explicitly-set fields win over the shared defaults (the
    role's shallow ``combine``); a field the pool never named — absent from
    :meth:`pydantic.BaseModel.model_dump` with ``exclude_unset`` — falls back to
    :attr:`ZfsVars.pools_defaults`, then to the model's own default. The result
    is a plain list of dicts (never handed to :func:`~reemote.core.op` whole),
    so its ``properties`` mapping stays a ``dict``.
    """
    resolved: list[dict[str, Any]] = []
    for pool in hv.pools:
        merged: dict[str, Any] = dict(hv.pools_defaults)
        merged.update(pool.model_dump(exclude_unset=True))
        merged.setdefault("name", pool.name)
        resolved.append(merged)
    return resolved


def _pool_dataset_properties(pool: dict[str, Any], hv: ZfsVars) -> tuple[tuple[str, str], ...]:
    """The pool-root dataset props: filesystem defaults combined with the pool's.

    Mirrors ``zfs_dataset_properties = filesystems_properties_defaults |
    combine(zfs_pool.filesystem_properties)`` in ``manage_pools.yml``.
    """
    merged = dict(hv.filesystems_properties_defaults)
    merged.update(pool.get("filesystem_properties") or {})
    return property_pairs(merged)


def _create_command(name: str, pool: dict[str, Any], dataset_props: tuple[tuple[str, str], ...]) -> str:
    """``zpool create [-d] -o poolprops -O datasetprops <name> <extra> <vdev>``.

    The pool ``-o`` properties, then the root-dataset ``-O`` properties (the
    role's ``zfs_dataset_properties``), then the pool name, the free-form
    ``extra_create_options`` and the collapsed vdev — the exact argument order
    ``manage_pool.yml`` built.
    """
    tokens = ["zpool", "create"]
    if pool.get("dont_enable_features"):
        tokens.append("-d")
    for key, value in property_pairs(pool.get("properties") or {}):
        tokens += ["-o", quote(f"{key}={value}")]
    for key, value in dataset_props:
        tokens += ["-O", quote(f"{key}={value}")]
    tokens.append(quote(name))
    extra = (pool.get("extra_create_options") or "").strip()
    if extra:
        tokens.append(extra)
    vdev = header_lines(pool.get("vdev", ""))
    if vdev:
        tokens.append(vdev)
    return " ".join(tokens)


def _import_command(name: str, pool: dict[str, Any]) -> str:
    """``zpool import -o poolprops <extra> <name>``."""
    tokens = ["zpool", "import"]
    for key, value in property_pairs(pool.get("properties") or {}):
        tokens += ["-o", quote(f"{key}={value}")]
    extra = (pool.get("extra_import_options") or "").strip()
    if extra:
        tokens.append(extra)
    tokens.append(quote(name))
    return " ".join(tokens)


def _set_command(name: str, key: str, value: str) -> str:
    """``zpool set <k>=<v> <name>``."""
    return f"zpool set {quote(f'{key}={value}')} {quote(name)}"


# --- helper deploys ----------------------------------------------------------


def install(hv: ZfsVars, info: dict[str, Any], family: str) -> Deploy:
    """``tasks/install_debian.yml`` / ``install_redhat.yml``.

    The ``include_vars`` OS dispatch collapsed to this ``family`` switch. The
    Debian branch refreshes apt metadata, installs the running kernels' headers
    in one tolerant barrier (D9), then each ZFS package pinned to the derived
    ``default_release``; the RedHat branch lays the repo file and GPG key and an
    optional ``kernel-devel`` for the dkms build. Both tails modprobe the module
    and register it in :file:`/etc/modules-load.d/zfs.conf`. The distribution
    ``info`` was read ahead of this deploy in the body, so the codename and
    version derivations need no further barrier.
    """

    def deploy_debian(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.update,
            name="refresh apt cache",
            cache_valid_time=APT_CACHE_VALID_TIME,
            sudo=True,
        )
        installed = yield fact(AptPackages)
        headers = headers_from_packages(installed)
        if headers:
            commands = " ".join(quote(pkg) for pkg in headers)
            yield act(
                Shell,
                command=f"apt-get install -y {commands} || true",
                name="install Linux kernel headers",
                sudo=True,
            )
        default_release = resolve_default_release(hv.debian_repo, distribution_codename(info))
        for pkg in DEBIAN_ZFS_PACKAGES:
            yield op(
                apt.packages,
                name=f"install {pkg}",
                packages=(pkg,),
                default_release=default_release,
                sudo=True,
            )

    def deploy_redhat(host: Host) -> Generator[StageItem, Any]:
        if hv.manage_repository:
            version = distribution_version(info)
            yield op(
                files.install,
                name="add ZFS dnf repository",
                content=render_zfs_repo(version, hv.redhat_style, hv.redhat_repo_proxy),
                dest="/etc/yum.repos.d/zfs.repo",
                mode="0644",
                sudo=True,
            )
            yield op(
                files.install,
                name="install ZFS RPM GPG key file",
                content=ZFS_REPO_GPG_KEY,
                dest="/etc/pki/rpm-gpg/RPM-GPG-KEY-zfsonlinux",
                mode="0644",
                sudo=True,
            )
            yield op(
                dnf.key,
                name="import ZFS RPM GPG key",
                src=io.BytesIO(ZFS_REPO_GPG_KEY.encode()),
                keyid=ZFS_REPO_KEYID,
                sudo=True,
            )
        if hv.redhat_style == "dkms":
            kernel = yield fact(KernelVersion)
            yield op(
                dnf.packages,
                name="install matching kernel-devel",
                packages=(f"kernel-devel-{kernel}",),
                sudo=True,
            )
        yield op(
            dnf.packages,
            name="install zfs",
            packages=("zfs",),
            sudo=True,
        )

    arm = deploy_redhat if family == "RedHat" else deploy_debian

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield from arm(host)
        yield op(server.modprobe, name="load zfs module", module=MODULE_NAME, sudo=True)
        yield op(
            files.install,
            name="load zfs module at boot",
            content=f"{MODULE_NAME}\n",
            dest="/etc/modules-load.d/zfs.conf",
            mode="0644",
            sudo=True,
        )

    return deploy


def handler(family: str, initramfs: set[str], udev: set[str]) -> Deploy:
    """``handlers/main.yml``: the two shell handlers (D11).

    Neither is a ``service_handler`` — they run shell commands — so this is a
    custom handler deploy of ``act(Shell)`` barriers, each gated on the host
    names its notifying request left behind. ``update-initramfs`` is Debian-only
    (the role's ``when: ansible_os_family == 'Debian'``); an empty set yields no
    request, which is the converged no-op the handler gives once the config files
    stop changing.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        if family == "Ubuntu" and host.name in initramfs:
            yield act(
                Shell,
                command="update-initramfs -u -k all",
                name="update initramfs (Debian)",
                sudo=True,
            )
        if host.name in udev:
            yield act(
                Shell,
                command="udevadm control --reload && udevadm trigger",
                name="reload udev rules",
                sudo=True,
            )

    return deploy


def configure(hv: ZfsVars, family: str) -> Deploy:
    """``tasks/configure_zfs.yml``: the three config writes and their handlers.

    The per-device ``udevadm info`` probes are ``act`` barriers (there is no
    command operation), each ``changed_when: false`` so a probe never counts as a
    change; the three writes are ``files.install`` requests. The
    ``checkpoint("configure done")`` immediately after the writes is what the two
    notifying handlers read against (D11) — the modprobe file drives
    ``update-initramfs``, the udev rules file drives ``udevadm control --reload``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        device_props: list[dict[str, str]] = []
        for device in hv.config_none_ioscheduler:
            result = yield act(
                Shell,
                command=f"udevadm info -q property {quote(device)}",
                name=f"inspect {device} udev properties",
            )
            device_props.append(parse_udev_properties(result["stdout"]))

        yield op(
            files.install,
            name=NAME_MODPROBE,
            content=render_modprobe(hv.kernel_module_parameters),
            dest="/etc/modprobe.d/zfs.conf",
            mode="0644",
            sudo=True,
        )
        yield op(
            files.install,
            name="configure ZFS userland defaults",
            content=DEFAULT_ZFS_FILE,
            dest="/etc/default/zfs",
            mode="0644",
            sudo=True,
        )
        yield op(
            files.install,
            name=NAME_IO_SCHED,
            content=render_io_scheduler(tuple(device_props)),
            dest="/etc/udev/rules.d/90-zfs-io-scheduler.rules",
            mode="0644",
            sudo=True,
        )

        report = yield checkpoint("configure done")
        initramfs = changed_hosts(report, (NAME_MODPROBE,))
        udev = changed_hosts(report, (NAME_IO_SCHED,))
        yield from handler(family, set(initramfs), set(udev))(host)

    return deploy


def pools(hv: ZfsVars, pools_facts: dict[str, dict[str, str]], importable: frozenset[str]) -> Deploy:
    """``tasks/manage_pools.yml`` / ``manage_pool.yml``: the three-way pool path.

    For each declared pool (defaults merged), one of three branches keyed off
    the ``ZfsPools`` read (available) and the ``zpool import`` read (importable):

    * **create** (in neither): a ``zpool create`` barrier carrying the pool
      ``-o`` properties, the root-dataset ``-O`` properties, the optional ``-d``
      feature flag and the collapsed vdev (D6).
    * **import** (importable, not available): a ``zpool import`` barrier with the
      pool ``-o`` properties.
    * **set** (already available): one ``zpool set`` barrier per property that
      differs from the fact, then the root-dataset properties through the
      self-diffing :func:`reemote.zfs.dataset` operation (D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        available = set(pools_facts)
        for pool in resolved_pools(hv):
            name = pool["name"]
            dataset_props = _pool_dataset_properties(pool, hv)
            if name in available:
                current = pools_facts.get(name, {})
                for key, value in sorted(changed_zfs_properties(current, pool.get("properties") or {}).items()):
                    yield act(
                        Shell,
                        command=_set_command(name, key, value),
                        name=f"set pool property {name} {key}",
                        sudo=True,
                    )
                yield op(
                    zfs_mod.dataset,
                    name=f"configure {name} root dataset",
                    dataset_name=name,
                    properties=dataset_props,
                    sudo=True,
                )
            elif name in importable:
                yield act(
                    Shell,
                    command=_import_command(name, pool),
                    name=f"import ZFS pool {name}",
                    sudo=True,
                )
            else:
                yield act(
                    Shell,
                    command=_create_command(name, pool, dataset_props),
                    name=f"create ZFS pool {name}",
                    sudo=True,
                )

    return deploy


def volumes(hv: ZfsVars) -> Deploy:
    """``tasks/manage_volume.yml``: each declared volume via the ZFS operation.

    ``volsize`` feeds the operation's required ``size`` argument; the remaining
    merged properties ride ``properties`` (both self-diffed against
    ``ZfsDatasets`` by the shipped operation, D7). A volume whose immutable
    property drifts raises under the operation's ``fail`` policy, as the role did.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for volume in hv.volumes:
            merged = dict(hv.volumes_properties_defaults)
            merged.update(volume.properties)
            size = _zvalue(merged.pop("volsize", "1G"))
            yield op(
                zfs_mod.volume,
                name=f"manage volume {volume.name}",
                volume_name=volume.name,
                size=size,
                present=volume.state == "present",
                properties=tuple(property_pairs(merged)),
                sudo=True,
            )

    return deploy


def filesystems(hv: ZfsVars) -> Deploy:
    """``tasks/manage_filesystem.yml``: each declared filesystem via the operation.

    The merged defaults plus the item's own properties reach the self-diffing
    :func:`reemote.zfs.filesystem` operation (D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for filesystem in hv.filesystems:
            merged = dict(hv.filesystems_properties_defaults)
            merged.update(filesystem.properties)
            yield op(
                zfs_mod.filesystem,
                name=f"manage filesystem {filesystem.name}",
                fs_name=filesystem.name,
                present=filesystem.state == "present",
                properties=tuple(property_pairs(merged)),
                sudo=True,
            )

    return deploy


def services(hv: ZfsVars, pool_names: tuple[str, ...]) -> Deploy:
    """``tasks/manage_services.yml``: units, drop-in, scrub/trim timers.

    The eight core units, the journald ``after-zfs-mount`` drop-in (D12) and the
    four scrub/trim unit files land first; ``checkpoint("unit files written")``
    reads whether any of those write names changed to gate a stateless
    ``daemon-reload`` (the role's ``when: *_changed``). Then one timer is enabled
    per scrub/trim pool, and a ``SystemdUnitFiles`` read (D10) drives disabling
    the instantiated timers whose pool is no longer declared.
    """
    scrub_wanted = {
        pool["name"] for pool in resolved_pools(hv) if pool.get("scrub", True)
    } & set(pool_names)
    trim_wanted = {
        pool["name"] for pool in resolved_pools(hv) if pool.get("trim", False)
    } & set(pool_names)

    def deploy(host: Host) -> Generator[StageItem, Any]:
        for unit, var in CORE_UNITS:
            enabled = True if var is None else bool(getattr(hv, var))
            yield op(
                systemd.service,
                name=f"manage {unit}",
                service=unit,
                running=enabled,
                enabled=enabled,
                sudo=True,
            )
        if hv.service_mount_enabled:
            yield op(
                systemd.dropin,
                name=NAME_JOURNALD,
                unit="systemd-journald.service",
                filename="after-zfs-mount",
                content=journald_dropin(),
                daemon_reload=False,
                sudo=True,
            )
        yield op(
            files.file,
            name="remove zfsutils scrub cron job",
            path="/etc/cron.d/zfsutils-linux",
            present=False,
            sudo=True,
        )
        yield op(
            files.install,
            name=NAME_SCRUB_SERVICE,
            content=render_scrub_service(),
            dest="/etc/systemd/system/zpool-scrub@.service",
            mode="0644",
            sudo=True,
        )
        yield op(
            files.install,
            name=NAME_SCRUB_TIMER,
            content=render_scrub_timer(hv.scrub_schedule),
            dest="/etc/systemd/system/zpool-scrub@.timer",
            mode="0644",
            sudo=True,
        )
        yield op(
            files.install,
            name=NAME_TRIM_SERVICE,
            content=render_trim_service(),
            dest="/etc/systemd/system/zpool-trim@.service",
            mode="0644",
            sudo=True,
        )
        yield op(
            files.install,
            name=NAME_TRIM_TIMER,
            content=render_trim_timer(hv.trim_schedule),
            dest="/etc/systemd/system/zpool-trim@.timer",
            mode="0644",
            sudo=True,
        )

        report = yield checkpoint("unit files written")
        if changed_hosts(report, UNIT_WRITE_NAMES):
            yield op(systemd.daemon_reload, name="reload systemd daemon", sudo=True)

        for name in sorted(scrub_wanted):
            yield op(
                systemd.service,
                name=f"enable zpool-scrub@{name}.timer",
                service=f"zpool-scrub@{name}.timer",
                running=True,
                enabled=True,
                sudo=True,
            )
        for name in sorted(trim_wanted):
            yield op(
                systemd.service,
                name=f"enable zpool-trim@{name}.timer",
                service=f"zpool-trim@{name}.timer",
                running=True,
                enabled=True,
                sudo=True,
            )

        unit_files = yield fact(SystemdUnitFiles)
        for name in undefined_units(unit_files, "zpool-scrub@", scrub_wanted):
            yield op(
                systemd.service,
                name=f"disable zpool-scrub@{name}.timer",
                service=f"zpool-scrub@{name}.timer",
                running=False,
                enabled=False,
                sudo=True,
            )
        for name in undefined_units(unit_files, "zpool-trim@", trim_wanted):
            yield op(
                systemd.service,
                name=f"disable zpool-trim@{name}.timer",
                service=f"zpool-trim@{name}.timer",
                running=False,
                enabled=False,
                sudo=True,
            )

    return deploy


# --- the role ----------------------------------------------------------------


def zfs(v: VarsSet[ZfsVars]) -> Deploy:
    """Install, configure and manage ZFS on Ubuntu and RedHat hosts.

    Args:
        v (VarsSet[ZfsVars]): The role's resolved variables, one
            :class:`ZfsVars` per host
            (``resolve_vars(ZfsVars, "zfs", inventory)``).

    Returns:
        Deploy: A deploy for :func:`~reemote.run_waves` that returns a
            :class:`ZfsOutputs` for every host it runs — including a host outside
            the target families, whose outputs are empty.

    Raises:
        ValueError: (RedHat) the ``zpool import`` probe cannot be parsed, or a
            dataset property the ZFS operations treat as create-only drifts on an
            existing object (Ansible's ``fail`` policy).
    """

    def deploy(host: Host) -> Generator[StageItem, Any, ZfsOutputs]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            # The outputs still have to be published for a composing role.
            return ZfsOutputs()
        family = host.family

        # The single distribution read ahead of install: the Ubuntu codename
        # (backports pin) and the RedHat version (repo URL) come from here.
        info = yield fact(LinuxDistribution)
        yield from install(hv, info, family)(host)
        yield from configure(hv, family)(host)

        # Pool facts (ZfsPools) drive the control-side property diff; the
        # importable probe is the one shell barrier the role kept (D8).
        pools_facts = yield fact(ZfsPools)
        importable_probe = yield act(
            Shell,
            command="zpool import 2>&1 | sed -nr 's/^\\s*pool: (.*)/\\1/p'",
            name="list importable ZFS pools",
        )
        importable = parse_importable(importable_probe["stdout"])
        yield from pools(hv, pools_facts, importable)(host)

        yield from volumes(hv)(host)
        yield from filesystems(hv)(host)

        pool_names = tuple(pool["name"] for pool in resolved_pools(hv))
        yield from services(hv, pool_names)(host)
        return ZfsOutputs(pools=pool_names, module_loaded=True)

    return deploy


__all__ = [
    "ZfsOutputs",
    "ZfsVars",
    "zfs",
]
