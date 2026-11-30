# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The rustup role (migrated from ``hurricanehrndz.rustup``).
#
# Installs the system ``rustup`` package and its build prerequisites, selects
# the default Rust toolchain and installs `cargo` crates, on Ubuntu and RedHat
# hosts. :func:`rustup` is the whole task list and :class:`RustupVars` is
# ``defaults/main.yml``, bound from the inventory entry's ``rustup`` role
# mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` and ``"RedHat"`` OS families -- exactly the
# families the Ansible role ships vars files for (``vars/Debian.yml``,
# ``vars/RedHat.yml``) and CI tests. Alpine is **not** supported upstream (no
# vars file, no CI entry), so the guard excludes it as parity, not as a gap;
# upstream's Archlinux and Darwin paths have no reemote equivalent (the family
# vocabulary is RedHat/Ubuntu/Alpine and the transport is SSH to Linux). A host
# outside the target families returns before its first ``yield`` and emits no
# requests, no barriers and no log lines at all.
#
# The stream is **one ``fact`` barrier and up to two request waves**, the same
# shape on both families. Wave 0 is the provisioning: the requirement packages
# and the ``rustup`` package itself. The barrier then reads
# :class:`~reemote.modules.files.FileExists` for the ``rustup`` binary, and wave
# 1 -- emitted only when the answer is yes -- is the default-toolchain request
# and the crate install. Ansible sequenced the tasks and trusted ``rustup`` to
# exist by the time the toolchain/cargo tasks ran; a request-only stream cannot
# keep that order on a host that starts without ``rustup``: a ``dry`` pass
# materializes every request of the wave -- and so runs the ``RustupToolchains``
# read (``rustup toolchain list``) and the ``CargoPackages`` read
# (``cargo install --list``) those two operations perform -- before any of them
# is applied, and on a fresh host those probes exit 127. The barrier defers the
# read-dependent requests to a wave that is only planned once ``rustup`` provably
# exists (D4). The other reads the Ansible play took between tasks -- the
# rustup-binary ``stat``, the ``rustup default | sed`` active-toolchain probe,
# the ``cargo install --list`` crate probe -- are idempotence reads the shipped
# operations already take inside themselves, so they need no barrier of their
# own.
#
# Deviations from the Ansible role, all deliberate:
#
# * D1 -- the family guard is the body's opening ``if``; upstream's
#   ``include_vars`` dispatch over ``ansible_os_family`` becomes a per-host
#   ``apt``/``dnf`` choice under one request name (the java/firewall precedent).
#   Archlinux and Darwin hosts are silently skipped, as upstream's own CI is
#   limited to Debian-family and RedHat-family instances.
# * D2 -- the rustup binary is provisioned by the **system package**
#   (``apt/dnf.packages(("rustup",), sudo=True)``, the
#   examples/modules/rustup/provision_rustup.py precedent), not by upstream's
#   ``curl https://sh.rustup.rs | sh``.
#   The home install lands ``rustup``/``cargo`` in ``~/.cargo/bin``, which the
#   non-login SSH exec PATH does not carry; the operations' internal fact reads
#   ignore an ``env=`` given to ``op()`` (that prefix reaches only the *sent*
#   commands), so a home-installed rustup would fail every idempotence read with
#   CommandNotFoundError. The distro package keeps both binaries on the PATH.
#   On RedHat the ``rustup`` package is not in the base repositories (it lives
#   in EPEL, verified live), so a RedHat target needs the EPEL repo enabled
#   first -- this role ships no repository management for it.
# * D3 -- everything runs as the **connecting user**: upstream's
#   ``rustup_user``/``become_user`` block is dropped because reemote takes
#   run-as identities from the inventory ``privilege`` section, never from a
#   role variable. Toolchains and crates install into the connecting user's
#   ``~/.rustup``/``~/.cargo`` (Ansible's ``rustup_home_suffix``/
#   ``rustup_cargo_home_suffix`` defaults already point there).
# * D4 -- the default-toolchain and crate requests sit behind a
#   ``fact(FileExists, RUSTUP_BIN)`` barrier the play did not have. Ansible
#   sequenced tasks and trusted ``rustup`` to exist by the time they ran;
#   reemote plans a whole wave before applying it, so those requests' internal
#   ``RustupToolchains``/``CargoPackages`` reads would run against a host where
#   ``rustup`` is not yet installed. The barrier's ``no`` answer defers wave 1 to
#   the next invocation, where the previous invocation's package install has
#   landed the binary (the live double-run converges); nothing is dropped. The
#   ``stat``/``command``/``register`` probes collapse into the operations' own
#   idempotence reads inside each wave (the operations re-derive them every pass).
# * D5 -- upstream's curl-install prerequisites map onto the distro package's
#   own dependencies: the requirement list keeps only what the package does not
#   pull (the compilers ``cargo install`` needs to build crates, plus ``acl``
#   from ``vars/Debian.yml``).
# * D6 -- every elevated request carries ``sudo=True`` explicitly (the role
#   relies on play-level ``become``); the rustup/cargo operations stay
#   unprivileged by design, matching D3's per-user homes.
# * Upstream's empty ``handlers/main.yml`` needs no reemote counterpart -- there
#   is nothing to notify, so no checkpoint closes the wave (design doc §4.3).
# """

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, cargo, dnf, files
from ..modules import rustup as rustup_mod
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

# --- role constants (defaults/main.yml + vars/<OS>.yml) -----------------------

#: ``vars/Debian.yml``'s ``rustup_packages`` minus curl: the Ubuntu ``rustup``
#: deb (and every cargo crate build) needs a compiler toolchain the deb does
#: not declare as a dependency, and ``acl`` is the extra the role's ``setfacl``
#: tasks consumed. Deviation D5.
UBUNTU_REQUIREMENTS = ("curl", "gcc", "make", "acl")

#: ``vars/RedHat.yml``'s ``rustup_packages`` -- the same build toolchain
#: without ``acl``, which the RedHat vars never listed.
REDHAT_REQUIREMENTS = ("curl", "gcc", "make")

#: The families the role runs on; anything else returns before its first
#: ``yield``. Parity with upstream's supported set -- ``vars/Debian.yml``,
#: ``vars/RedHat.yml`` and the Debian/Rocky CI matrix. Alpine is absent
#: upstream and therefore here; Archlinux/Darwin are unsupported by reemote.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: The ``rustup`` binary the distro package ships at this path (verified via
#: ``examples/modules/rustup/provision_rustup.py``) -- the D4 barrier's probe.
#: The same package provides ``/usr/bin/cargo``, so one read gates both the
#: toolchain and the crate wave.
RUSTUP_BIN = "/usr/bin/rustup"


# --- variables ---------------------------------------------------------------


class RustupVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``rustup`` role mapping, so ``default_version`` there
    sets :attr:`default_version`. The model is frozen, so it stays hashable
    through the deploy body. ``rustup_user`` is deliberately absent --
    deviation D3.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Build/prerequisite packages from ``vars/<OS>.yml``; ``None`` uses the
    #: per-family table (:data:`UBUNTU_REQUIREMENTS` /
    #: :data:`REDHAT_REQUIREMENTS`), an empty tuple skips the request.
    requirements: tuple[str, ...] | None = None
    #: The provider of the ``rustup``/``cargo`` binaries -- deviation D2.
    packages: tuple[str, ...] = ("rustup",)
    #: ``rustup_default_version``: the toolchain to install and select.
    default_version: str = "stable"
    #: ``rustup_cargo_crates``: crates for ``cargo install``; an empty tuple
    #: (Ansible's undefined variable) skips the request.
    cargo_crates: tuple[str, ...] = ("fd-find", "ripgrep")

    @field_validator("default_version")
    @classmethod
    def _version_str(cls, value: str) -> str:
        """Reject an empty ``rustup_default_version``: it would ask
        ``rustup toolchain install`` for nothing."""
        if not value:
            raise ValueError(
                f"rustup_default_version must be a non-empty string, got {value!r}"
            )
        return value

    def requirements_for(self, family: str) -> tuple[str, ...]:
        """The family's requirement table unless the vars override it."""
        if self.requirements is not None:
            return self.requirements
        return REDHAT_REQUIREMENTS if family == "RedHat" else UBUNTU_REQUIREMENTS


# --- the factory --------------------------------------------------------------


def rustup(v: VarsSet[RustupVars]) -> Deploy:
    """Install rustup via the distro package, set the default toolchain and
    install cargo crates.

    Args:
        v: The role's resolved variables, one :class:`RustupVars` per host
            (``resolve_vars(RustupVars, "rustup", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("rustup", rustup(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved, before any host is contacted).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        # D1: the family gate is the body's opening if, not a when= guard --
        # an off-target host emits nothing and is never contacted.
        if host.family not in TARGET_FAMILIES:
            return

        # Wave 0: the provisioning, both requests family-dispatched under one
        # name (the java precedent) and elevated (D6). The RUSTUP_BIN barrier
        # closes it; the toolchain/crate wave follows only once rustup exists.
        requirements = hv.requirements_for(host.family)
        if requirements:
            # vars/<OS>.yml's rustup_packages (D5).
            yield op(
                dnf.packages if host.family == "RedHat" else apt.packages,
                name="Install rustup system requirements",
                packages=requirements,
                sudo=True,
            )

        if hv.packages:
            # D2: the system package replaces curl https://sh.rustup.rs | sh.
            yield op(
                dnf.packages if host.family == "RedHat" else apt.packages,
                name="Install rustup",
                packages=hv.packages,
                sudo=True,
            )

        # D4: the barrier closing wave 0 -- does ``rustup`` exist now that the
        # package install has landed it? The toolchain/crate requests read the
        # RustupToolchains/CargoPackages facts while being planned, so they must
        # not be planned against a host that has no ``rustup`` yet. In a dry pass
        # the run previews wave 0 and parks here, reading nothing.
        rustup_bin = yield fact(files.FileExists, RUSTUP_BIN)
        if not rustup_bin:
            # The package promises ``rustup``; if even wave 0 did not land it,
            # the toolchain/crate wave defers to the next invocation (D4).
            return

        if hv.default_version:
            # install-rustup.yml's presence stat and set-toolchain.yml's
            # active-toolchain probe both collapse into the operation's own
            # RustupToolchains read: it installs the toolchain when absent and
            # runs `rustup default` only while the default differs.
            yield op(
                rustup_mod.toolchains,
                name="Set default toolchain",
                toolchains=(hv.default_version,),
                default=hv.default_version,
            )

        if hv.cargo_crates:
            # The crates loop: `cargo install --list | grep` gate plus the
            # install, both inside cargo.packages' CargoPackages read.
            yield op(
                cargo.packages,
                name="Install cargo crates",
                packages=hv.cargo_crates,
            )

    return deploy


__all__ = [
    "RustupVars",
    "rustup",
]
