# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Go role (migrated from ``geerlingguy.go``).
#
# Installs `Go <https://go.dev>`_, the language toolchain, from Google's release
# tarball: the version probe that decides whether anything has to happen, the
# removal of a stale tree, the tarball staged under ``download_dest`` and
# unpacked into ``/usr/local``, and the ``/etc/profile.d`` line that puts
# ``/usr/local/go/bin`` on the system ``$PATH``. :func:`go` is the whole task
# list and :class:`GoVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``go`` role mapping by :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` or ``"RedHat"`` OS family -- the two families
# the inventory names for the platforms ``meta/main.yml`` declares (Ubuntu and
# Debian, Fedora and Amazon). The role ships no ``vars/<OS>.yml``, no template and
# no ``ansible_os_family`` reference: all five tasks are ``command``/``file``/
# ``get_url``/``unarchive``/``copy``, so both arms produce the identical request
# stream, and no ``LinuxDistribution`` barrier is needed to know which. Nothing
# installs a package -- the toolchain *is* the tarball -- and Alpine appears
# nowhere in the role. A host outside :data:`TARGET_FAMILIES` returns before its
# first ``yield`` and emits no requests, no barriers and no log lines at all.
#
# The stream is one barrier and one request wave:
#
# 0. the ``act(Shell)`` version probe (the role's ``command`` + ``register``
#    task), which closes the wave and hands its ``Result`` back to the body.
# 1. :func:`remove` (only when a *different* Go is installed), :func:`unpack`
#    (only when the probe did not confirm the wanted version) and
#    :func:`profile` (upstream's one unconditional task).
#
# A fresh host, a stale host and a converged host all run two waves; what differs
# is which requests wave 1 holds. There is deliberately no ``checkpoint``: the
# role ships no ``handlers/main.yml``, and installing a compiler restarts nothing.
#
# :func:`go` returns ``None``: no composing role consumes an output, so there is
# no outputs dataclass (design doc sections 9 and 17.2). The role's own name
# collides with the :mod:`reemote.modules.go` namespace re-exported at the top
# level, exactly as the ``postgresql`` and ``git`` roles do -- ``reemote.go``
# stays the module, ``reemote.roles.go`` is the deploy factory.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``meta/main.yml`` platform list freezes to the
#   :data:`TARGET_FAMILIES` guard. Because the task list is family-neutral there
#   is no dispatch to replace and no per-family constant to freeze; the guard is
#   claim parity, and it is the only place the family is read.
# * **D2** ``command: /usr/local/go/bin/go version`` with ``ignore_errors:
#   true``, ``changed_when: false`` and ``register`` becomes
#   ``yield act(Shell, command=…)``. A ``Result`` is data -- exit 127 from a
#   missing binary is the empty-``stdout`` reading the role's ``when`` tested,
#   never an exception -- and an action records no change, which is what
#   ``changed_when: false`` asked for. The two ``when`` clauses become ``if``
#   statements on that same record.
# * **D3** ``get_url`` fetches on the *target* in Ansible;
#   :func:`~reemote.modules.files.download_url` fetches **control-side** and
#   spools the bytes to the host (the kubectl/node_exporter stance). The
#   controller needs egress to ``dl.google.com``; the host downloads nothing.
#   ``checksum: "sha256:{{ go_checksum }}"`` carries over verbatim as
#   ``checksum=f"sha256:{hv.checksum}"``.
# * **D4** the ``get_url`` and ``unarchive`` tasks stay **two** requests, unlike
#   :mod:`reemote.roles.daemonize` and :mod:`reemote.roles.packer`, which collapse
#   such a pair into one URL-sourced ``files.unarchive``. ``go_download_dest``
#   exists in ``defaults/main.yml`` for exactly one reason -- to say where the
#   tarball is staged -- and a collapsed request would delete that variable's
#   meaning. ``unarchive: copy: no`` (the archive is already on the host) is
#   therefore the operation's remote-path ``src``, and the tarball is left behind
#   under ``download_dest`` just as the role leaves it.
# * **D5** ``file: state=absent`` on ``/usr/local/go`` maps to
#   :func:`~reemote.modules.files.directory`, not ``files.file``. Ansible's
#   generic ``file`` module removes whatever the path is; reemote splits the two
#   types and ``files.file`` refuses a non-regular path ("exists and is not a
#   file") unless ``force=True`` -- and ``/usr/local/go`` is a tree.
# * **D6** idempotence is the probe gate alone, exactly as the role wrote it:
#   ``files.unarchive`` gets no ``creates=`` (the task has none), so **bumping
#   ``version`` does reinstall** -- the probe misses, the old tree is removed and
#   the new tarball is unpacked. Contrast :mod:`reemote.roles.packer`, whose
#   ``creates`` gate is upstream's own.
# * **D7** ``copy: content=`` to the root-owned ``/etc/profile.d/go-path.sh``
#   becomes the spool-and-install :func:`~reemote.modules.files.install` with
#   ``mode="0644"`` (Ansible's ``copy`` default). The bytes are upstream's
#   including the *absent* final newline: ``content: |-`` strips it, so the
#   managed file is one unterminated line and the comparison converges on it.
# * **D8** privilege: no task carries ``become`` (the role expects the play to),
#   yet ``/usr/local`` and ``/etc/profile.d`` are root-owned. Every request is
#   flagged ``sudo=True`` and the run-as identity comes from the inventory
#   ``privilege`` section, never from an operation argument; the probe runs
#   unprivileged, since a ``0755`` toolchain binary is world-executable.
#   Transfers never elevate, so the spool hops stay unprivileged regardless.
# """

from collections.abc import Generator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, field_validator

from ..actions import Shell
from ..core import op
from ..hosts import Host
from ..modules import files
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, act

# --- role constants (defaults/main.yml + tasks/main.yml, frozen) ---------------

#: The release to install (``go_version``). Upstream's 2021 pin, kept verbatim
#: together with :data:`DEFAULT_CHECKSUM`, which belongs to it.
DEFAULT_VERSION = "1.17.3"

#: The OS half of the tarball name (``go_platform``). Google ships ``linux``,
#: ``darwin`` and ``windows`` builds; the role's tasks only ever make sense for
#: the Linux tarball.
DEFAULT_PLATFORM = "linux"

#: The architecture half (``go_arch``), in Go's own spelling (``amd64``,
#: ``arm64``, ``386``, ``arm``). A plain default: the role reads no
#: ``ansible_architecture``, so the body needs no architecture fact.
DEFAULT_ARCH = "amd64"

#: The ``go_checksum`` that belongs to :data:`DEFAULT_VERSION`. The README is
#: explicit that a version, platform or architecture change means changing this
#: too, so it is a variable and not a lookup table.
DEFAULT_CHECKSUM = "550f9845451c0c94be679faf116291e7807a8d78b43149f9506c1b15eb89008c"

#: Where the tarball is staged (``go_download_dest``). It keeps its meaning
#: because the download and the extraction stay two requests (deviation D4).
DEFAULT_DOWNLOAD_DEST = "/usr/local/src"

#: The download base of ``go_download_url``'s formula.
DOWNLOAD_BASE = "https://dl.google.com/go"

#: The toolchain tree: the ``unarchive`` task's ``dest`` plus the archive's own
#: top-level ``go`` directory, and therefore the path the stale install is
#: removed from.
GO_ROOT = "/usr/local/go"

#: The ``unarchive`` task's ``dest``: extracting the tarball, whose members are
#: all under ``go/``, into ``/usr/local`` is what creates :data:`GO_ROOT`.
EXTRACT_DEST = "/usr/local"

#: The probe's executable (:data:`GO_ROOT` plus the archive's own layout) and
#: the ``command`` task's text, verbatim.
GO_BINARY = f"{GO_ROOT}/bin/go"
PROBE_COMMAND = f"{GO_BINARY} version"

#: The ``$PATH`` file the last task writes unconditionally, and its content --
#: the ``copy`` task's ``content: |-`` block, unterminated exactly as YAML
#: strips it (deviation D7).
PROFILE_PATH = "/etc/profile.d/go-path.sh"
PROFILE_CONTENT = "export PATH=$PATH:/usr/local/go/bin"

#: The five stable request names, verbatim from ``tasks/main.yml`` (including
#: upstream's doubled "to to"). Nothing notifies a handler, so they carry the
#: report line and the ``changed`` bookkeeping.
PROBE_NAME = "Check if Go is already installed."
REMOVE_NAME = "Remove current installation."
DOWNLOAD_NAME = "Download Go."
EXTRACT_NAME = "Extract Go."
PROFILE_NAME = "Add Go to to system-wide $PATH."

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines. Ubuntu is the
#: inventory's apt-family name (covering the Debian platform upstream declares)
#: and RedHat its dnf-family name (covering Fedora and Amazon). Neither is read
#: past this guard -- no request in the role is family-specific (deviation D1).
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu", "RedHat")


# --- variables ---------------------------------------------------------------


class GoVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``go`` role mapping, so ``version`` there sets
    :attr:`version`. The model is frozen, so it stays hashable through the
    deploy body (a :class:`~reemote.rolevars.VarsSet` is closed over by the
    factory), and ``extra="forbid"`` turns a typo in that mapping into a
    ``ValidationError`` raised before any host is contacted.

    The two derived defaults (``go_tarball``, ``go_download_url``) are not
    fields: :func:`go_tarball` and :func:`resolve_download_url` reproduce their
    Jinja formulas, and :attr:`download_url` is the override that makes the
    role mirrorable -- the only one of them an operator ever sets directly.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The release to install (``go_version``); dotted digits, because it names
    #: the archive, the URL and the version the probe looks for.
    version: str = DEFAULT_VERSION
    #: The OS half of the archive name (``go_platform``).
    platform: str = DEFAULT_PLATFORM
    #: The architecture half (``go_arch``), in Go's spelling.
    arch: str = DEFAULT_ARCH
    #: The sha256 digest of the tarball (``go_checksum``), bare hex -- an
    #: upstream-style ``sha256:`` prefix is normalized away, and the prefix is
    #: added again when it reaches the operation. ``None`` downloads unverified,
    #: which is the only way to fetch a build the role shipped no digest for.
    checksum: str | None = DEFAULT_CHECKSUM
    #: Where the tarball is staged (``go_download_dest``); its parent tree must
    #: exist or be creatable, as ``files.install``'s ``mkdir -p`` handles.
    download_dest: str = DEFAULT_DOWNLOAD_DEST
    #: An explicit tarball URL, overriding the formula. ``None`` -- the default
    #: -- builds it from :attr:`version`, :attr:`platform` and :attr:`arch`.
    download_url: str | None = None

    @field_validator("version", "platform", "arch")
    @classmethod
    def _name_plain(cls, value: str) -> str:
        """A path-shaped component would rewrite the URL and the staged name."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"go name component must be a non-empty string, got {value!r}"
            )
        value = value.strip()
        if "/" in value or value.startswith("."):
            raise ValueError(f"go name component must be plain, got {value!r}")
        return value

    @field_validator("checksum")
    @classmethod
    def _checksum_shape(cls, value: str | None) -> str | None:
        """``None`` (no pin) or the 64 hex characters ``files.download_url`` wants.

        The prefix is folded case-insensitively, the way ``files`` parses an
        Ansible ``checksum: "sha256:..."`` string, so a digest copied straight
        out of a ``get_url`` task or Google's checksum file is accepted.
        """
        if value is None:
            return None
        value = value.strip().lower().removeprefix("sha256:").strip()
        if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
            raise ValueError(f"go_checksum must be a sha256 hex digest, got {value!r}")
        return value

    @field_validator("download_dest")
    @classmethod
    def _download_dest_absolute(cls, value: str) -> str:
        """A relative staging directory would land beside the connecting cwd."""
        if not isinstance(value, str) or not value.startswith("/"):
            raise ValueError(
                f"go_download_dest must be an absolute path, got {value!r}"
            )
        return value.rstrip("/")

    @field_validator("download_url")
    @classmethod
    def _download_url_shape(cls, value: str | None) -> str | None:
        """An override must be an http(s) URL ending in a supported archive."""
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"go_download_url must be an http(s) URL, got {value!r}")
        if not archive_name(value).endswith(".tar.gz"):
            raise ValueError(
                f"go_download_url must name a .tar.gz archive, got {value!r}"
            )
        return value


# --- pure helpers ------------------------------------------------------------


@dataclass(frozen=True)
class GoPlan:
    """One host's resolved download, frozen before the first request.

    Built by :func:`resolve_go`, so the URL, the staged tarball's path and the
    version the probe is compared against are decided once from the same
    variables instead of being re-interpolated per request.
    """

    version: str
    tarball: str
    url: str
    staged: str
    checksum: str | None


def go_tarball(version: str, platform: str, arch: str) -> str:
    """``go_tarball``' formula: ``go{{ version }}.{{ platform }}-{{ arch }}.tar.gz``."""
    return f"go{version}.{platform}-{arch}.tar.gz"


def archive_name(url: str) -> str:
    """The archive basename a URL ends with -- what ``files.unarchive`` reads."""
    return urlparse(url).path.rsplit("/", 1)[-1]


def resolve_download_url(hv: GoVars) -> str:
    """``go_download_url``: the override, or the base plus the derived tarball."""
    if hv.download_url:
        return hv.download_url
    formula = go_tarball(hv.version, hv.platform, hv.arch)
    return f"{DOWNLOAD_BASE}/{formula}"


def resolve_go(hv: GoVars) -> GoPlan:
    """Combine the role's variables into one frozen per-host download plan."""
    url = resolve_download_url(hv)
    tarball = archive_name(url) if hv.download_url else go_tarball(
        hv.version, hv.platform, hv.arch
    )
    return GoPlan(
        version=hv.version,
        tarball=tarball,
        url=url,
        staged=f"{hv.download_dest}/{tarball}",
        checksum=hv.checksum,
    )


# --- the deploy stages (each returns a per-host generator) --------------------


def remove(plan: GoPlan) -> Deploy:
    """``Remove current installation.`` -- the stale tree, and nothing else.

    Reached only when the probe succeeded and its banner named a different
    version, which is the task's own two-part ``when``. ``files.directory`` is
    the tree-shaped answer to ``state: absent`` (deviation D5); it reads the
    ``Directory`` fact, so a vanished path yields no command at all.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.directory,
            name=REMOVE_NAME,
            path=GO_ROOT,
            present=False,
            sudo=True,
        )

    return deploy


def unpack(plan: GoPlan) -> Deploy:
    """``Download Go.`` then ``Extract Go.`` -- the role's own two steps (D4).

    ``files.download_url`` fetches the tarball control-side, verifies the pinned
    digest and installs it at ``staged`` (deviation D3), then ``files.unarchive``
    extracts *that remote path* into ``/usr/local`` with no ``creates=`` gate --
    ``copy: no`` and its absence, task for task (deviation D6). Both requests
    elevate; the spool transfer between them never does (deviation D8).
    """
    checksum = f"sha256:{plan.checksum}" if plan.checksum else None

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.download_url,
            name=DOWNLOAD_NAME,
            url=plan.url,
            dest=plan.staged,
            checksum=checksum,
            mode="0644",
            sudo=True,
        )
        yield op(
            files.unarchive,
            name=EXTRACT_NAME,
            src=plan.staged,
            dest=EXTRACT_DEST,
            sudo=True,
        )

    return deploy


def profile() -> Deploy:
    """``Add Go to to system-wide $PATH.`` -- the one unconditional task.

    :func:`~reemote.modules.files.install` spools the constant content and
    installs it root:root at ``0644`` (deviation D7). It is the only request a
    converged host still emits, and its content comparison is what makes that
    pass report no change.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            files.install,
            name=PROFILE_NAME,
            content=PROFILE_CONTENT,
            dest=PROFILE_PATH,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )

    return deploy


# --- the factory --------------------------------------------------------------


def go(v: VarsSet[GoVars]) -> Deploy:
    """Install the Go toolchain from Google's release tarball on Ubuntu/RedHat.

    Args:
        v: The role's resolved variables, one :class:`GoVars` per host
            (``resolve_vars(GoVars, "go", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("go", go(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved), the staged tarball's bytes do not match
            :attr:`GoVars.checksum`, or ``/usr/local/go`` exists as something
            that is not a directory to remove.
        OSError: The control-side fetch cannot reach :data:`DOWNLOAD_BASE`
            (deviation D3), or the install/extract commands fail on the host.

    Note:
        Idempotence is the version probe, so a host whose ``go version`` banner
        already contains :attr:`GoVars.version` downloads nothing at all -- and
        a host whose banner names another version is *reinstalled* (deviation
        D6). The substring test is upstream's own: ``1.17`` matches the banner of
        an installed ``1.17.3``.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return None

        plan = resolve_go(hv)

        # ``command`` + ``ignore_errors`` + ``register``: the Result is data, so
        # a missing binary is exit 127 with an empty stdout (deviation D2).
        probe = yield act(Shell, command=PROBE_COMMAND, name=PROBE_NAME)
        stdout = probe["stdout"]

        # Task 2's ``when``: the probe ran (a Go is installed) and the wanted
        # version is not what it reported.
        if probe["exit_status"] == 0 and plan.version not in stdout:
            yield from remove(plan)(host)

        # Tasks 3 and 4's shared ``when``: ``failed`` or the version is absent
        # from the banner -- and a failed probe has an empty banner, so the
        # substring test alone decides it in every reachable case.
        if probe["exit_status"] != 0 or plan.version not in stdout:
            yield from unpack(plan)(host)

        # Task 5, unconditional upstream.
        yield from profile()(host)

        return None

    return deploy


__all__ = [
    "GoVars",
    "go",
]
