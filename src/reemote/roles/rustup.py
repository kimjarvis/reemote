# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The rustup role (migrated from ``hurricanehrndz.rustup``).
#
# Installs the distribution's Rust packages and their build prerequisites,
# selects the default Rust toolchain and installs `cargo` crates, on Ubuntu and
# RedHat hosts. :func:`rustup` is the whole task list and :class:`RustupVars` is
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
# shape on both families. Wave 0 is the provisioning: the build requirements and
# the family's Rust packages -- the ``rustup`` deb on Ubuntu, the AppStream
# ``rust``/``cargo``/``rustfmt``/``clippy`` set on RedHat (D2). The barrier then
# reads :class:`~reemote.modules.files.FileExists` for the binary that family's
# wave 1 needs (``/usr/bin/rustup`` on Ubuntu, ``/usr/bin/cargo`` on RedHat), and
# wave 1 -- emitted only when the answer is yes -- is the default-toolchain
# request (Ubuntu only, D7) and the crate install. Ansible sequenced the tasks
# and trusted ``rustup`` to exist by the time the toolchain/cargo tasks ran; a
# request-only stream cannot keep that order on a host that starts without the
# binary: a ``dry`` pass
# materializes every request of the wave -- and so runs the ``RustupToolchains``
# read (``rustup toolchain list``) and the ``CargoPackages`` read
# (``cargo install --list``) those two operations perform -- before any of them
# is applied, and on a fresh host those probes exit 127. The barrier defers the
# read-dependent requests to a wave that is only planned once the binary
# provably exists (D4). The other reads the Ansible play took between tasks -- the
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
# * D2 -- the toolchain is provisioned by **system packages**, not by upstream's
#   ``curl https://sh.rustup.rs | sh``. The home install lands ``rustup`` and
#   ``cargo`` in ``~/.cargo/bin``, which the non-login SSH exec PATH does not
#   carry; the operations' internal fact reads ignore an ``env=`` given to
#   ``op()`` (that prefix reaches only the *sent* commands), so a home-installed
#   rustup would fail every idempotence read with CommandNotFoundError. A distro
#   package keeps the binaries on the PATH. Ubuntu installs the ``rustup`` deb
#   (the examples/modules/rustup/provision_rustup.py precedent), which also
#   places the ``cargo`` shim. RedHat installs the AppStream ``rust``, ``cargo``,
#   ``rustfmt`` and ``clippy`` RPMs instead, because **no Enterprise Linux 9
#   repository ships a ``rustup`` RPM at all**: verified live on CentOS Stream 9
#   with EPEL enabled, ``dnf repoquery --enablerepo='*'`` finds neither a
#   ``rustup`` package nor a provider of ``usr/bin/rustup`` in baseos, appstream,
#   CRB, EPEL, EPEL-next or the canonical EPEL mirror, and ``dnf install rustup``
#   fails with "Unable to find a match: rustup".
# * D3 -- everything runs as the **connecting user**: upstream's
#   ``rustup_user``/``become_user`` block is dropped because reemote takes
#   run-as identities from the inventory ``privilege`` section, never from a
#   role variable. Toolchains and crates install into the connecting user's
#   ``~/.rustup``/``~/.cargo`` (Ansible's ``rustup_home_suffix``/
#   ``rustup_cargo_home_suffix`` defaults already point there). On RedHat the
#   ``~/.cargo/bin`` directory ``cargo install`` writes crate binaries into is
#   not on the non-login SSH exec PATH, so there a crate's binary is reached by
#   absolute path; the operation's own ``cargo install --list`` read is
#   unaffected, and that is what the request converges on.
# * D4 -- the toolchain and crate requests sit behind a
#   ``fact(FileExists, TOOLCHAIN_BINS[family])`` barrier the play did not have.
#   Ansible sequenced tasks and trusted ``rustup`` to exist by the time they ran;
#   reemote plans a whole wave before applying it, so those requests' internal
#   ``RustupToolchains``/``CargoPackages`` reads would run against a host where
#   the binary is not yet installed. The barrier's ``no`` answer defers wave 1 to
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
# * D7 -- the default-toolchain request is **Ubuntu-only**. Upstream's
#   ``rustup_default_version`` selects a rustup alias such as ``stable``, a
#   mechanism RedHat's packaging has no equivalent of: AppStream ships one
#   compiler version at a time and installs no ``rustup`` binary, so
#   ``rustup.toolchains`` would exit 127 there. A RedHat host pins its toolchain
#   version through the existing :attr:`RustupVars.packages` field instead
#   (``packages=("rust=1.98.1", "cargo=1.98.1")``; ``dnf.packages`` accepts
#   ``<name>=<version>`` specs), and :attr:`RustupVars.default_version` is not
#   consulted on that family. The crate install runs on both families, since it
#   needs only ``cargo``.
# * D8 -- the Ubuntu package list is **not** release-gated. The ``rustup`` deb
#   only ships from Ubuntu 24.04 noble onward: jammy (22.04) carries no such
#   package at all -- measured live, ``apt-cache policy rustup`` there prints
#   nothing -- so the family's wave 0 ``apt`` request exits 100 with ``Unable to
#   locate package rustup`` on that release (issue #123's class 43). Upstream had
#   no such floor because it installs through ``sh.rustup.rs`` (D2), which runs
#   on every release. The role deliberately takes no
#   :class:`~reemote.modules.server.LinuxDistribution` read to route around it:
#   D4 pins the stream to the one ``FileExists`` barrier, and a release read
#   would add a second barrier to a shape every caller plans against. Narrowing
#   the inventory is the caller's job -- the ``examples/roles/rustup.py`` gate
#   does exactly that, and ``UBUNTU_RUSTUP_DEB_MAJOR`` in
#   ``examples/modules/rustup/provision_rustup.py`` shows the static-download
#   route for an older Ubuntu.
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

#: Ubuntu's ``rustup`` deb installs ``/usr/bin/rustup`` and the ``cargo`` shim.
#: The deb only exists from 24.04 noble onward, so an older Ubuntu cannot install
#: this list at all -- deviation D8.
UBUNTU_PACKAGES = ("rustup",)

#: No EL9 repository ships a ``rustup`` RPM (D2), so RedHat installs the AppStream
#: compiler set, which provides ``/usr/bin/cargo`` and ``/usr/bin/rustc``.
REDHAT_PACKAGES = ("rust", "cargo", "rustfmt", "clippy")

#: The families the role runs on; anything else returns before its first
#: ``yield``. Parity with upstream's supported set -- ``vars/Debian.yml``,
#: ``vars/RedHat.yml`` and the Debian/Rocky CI matrix. Alpine is absent
#: upstream and therefore here; Archlinux/Darwin are unsupported by reemote.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: The ``rustup`` binary Ubuntu's package ships at this path (verified via
#: ``examples/modules/rustup/provision_rustup.py``); it also places ``cargo``.
RUSTUP_BIN = "/usr/bin/rustup"

#: The ``cargo`` binary RedHat's AppStream ``cargo`` RPM ships -- the binary that
#: family's crate wave invokes, and which no EL package manager replaces.
CARGO_BIN = "/usr/bin/cargo"

#: The binary each family's wave 1 needs, so one ``FileExists`` barrier gates
#: both families on the read its deferred requests actually perform (D4). The
#: RedHat entry is ``cargo`` because no EL repository ships a ``rustup`` RPM
#: at all (D2, D7).
TOOLCHAIN_BINS = {"Ubuntu": RUSTUP_BIN, "RedHat": CARGO_BIN}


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
    #: The Rust packages to install; ``None`` uses the family table
    #: (:data:`UBUNTU_PACKAGES` / :data:`REDHAT_PACKAGES`) -- deviation D2, and
    #: the way a RedHat host pins its compiler version (deviation D7).
    packages: tuple[str, ...] | None = None
    #: ``rustup_default_version``: the toolchain to install and select, on the
    #: Ubuntu family only -- deviation D7.
    default_version: str = "stable"
    #: ``rustup_cargo_crates``: crates for ``cargo install``; an empty tuple
    #: (Ansible's undefined variable) skips the request. Defaults to a single
    #: lightweight crate (``cargo-arch``) that compiles in about a minute; the
    #: Ansible role shipped ``["fd-find", "ripgrep"]``, both of which require
    #: 10–20 minutes of cold compilation and make a self-restoring demo
    #: impractical.
    cargo_crates: tuple[str, ...] = ("cargo-arch",)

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

    def packages_for(self, family: str) -> tuple[str, ...]:
        """The family's Rust package table unless the vars override it."""
        if self.packages is not None:
            return self.packages
        return REDHAT_PACKAGES if family == "RedHat" else UBUNTU_PACKAGES


# --- the factory --------------------------------------------------------------


def rustup(v: VarsSet[RustupVars]) -> Deploy:
    """Install Rust through the distribution's packages, set the default
    toolchain and install cargo crates.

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
        # name (the java precedent) and elevated (D6). The family's binary
        # barrier closes it; the toolchain/crate wave follows only once the
        # binary the install landed exists.
        requirements = hv.requirements_for(host.family)
        if requirements:
            # vars/<OS>.yml's rustup_packages (D5).
            yield op(
                dnf.packages if host.family == "RedHat" else apt.packages,
                name="Install Rust build requirements",
                packages=requirements,
                sudo=True,
            )

        packages = hv.packages_for(host.family)
        if packages:
            # D2: system packages replace curl https://sh.rustup.rs | sh -- the
            # rustup deb on Ubuntu, the AppStream compiler set on RedHat.
            yield op(
                dnf.packages if host.family == "RedHat" else apt.packages,
                name="Install Rust packages",
                packages=packages,
                sudo=True,
            )

        # D4: the barrier closing wave 0 -- does the binary exist now that the
        # package install has landed it? The toolchain/crate requests read the
        # RustupToolchains/CargoPackages facts while being planned, so they must
        # not be planned against a host that lacks the binary. In a dry pass the
        # run previews wave 0 and parks here, reading nothing.
        toolchain_bin = yield fact(files.FileExists, TOOLCHAIN_BINS[host.family])
        if not toolchain_bin:
            # The package promises the binary; if even wave 0 did not land it,
            # the toolchain/crate wave defers to the next invocation (D4).
            return

        # D7: only Ubuntu has a rustup binary to select an alias with; a RedHat
        # host pins its compiler through the packages field instead.
        if host.family == "Ubuntu" and hv.default_version:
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
