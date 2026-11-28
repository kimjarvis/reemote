# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The htpasswd-file role (migrated from ``geerlingguy.htpasswd``).
#
# Installs the Apache utilities and manages ``name:hash`` entries in one or
# more Apache htpasswd files: each credential in :class:`HtpasswdVars` names a
# file, a user, a password and the ownership the file must carry. An entry
# whose stored hash already verifies against the desired password keeps its
# line byte-for-byte (no new salt), a new or changed password is rewritten
# with a freshly hashed one, and lines for users the role does not manage are
# preserved. :func:`htpasswd` is the whole task list, and
# :class:`HtpasswdVars` is ``defaults/main.yml``, bound from the inventory
# entry's ``htpasswd`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# For ``P`` distinct credential paths the stream carries ``1 + P`` waves: the
# family's package request (``apt.packages`` on Ubuntu, ``dnf.packages`` on
# RedHat), then one ``fact(FileContents)`` read per path --
# each closing its wave -- and the ``files.install``/``files.file`` pair for
# that path.
# Because the driver applies each request before pulling the next, the
# read-back sees the file as the previous path's write left it, and the
# verify-then-keep merge makes the pair converge on a rerun.
#
# Hashing happens **control-side**, in pure Python, through the operation this
# role used to work around: ``files.htpasswd`` hashes ``$apr1$`` (Apache's
# MD5-crypt), ``$1$``, ``{SHA}``, ``$2y$`` bcrypt and traditional DES itself,
# with no third-party dependency and each scheme verified against a reference
# implementation. Deviations from the Ansible role, all deliberate:
#
# * D1: the targets are the ``"Ubuntu"`` and ``"RedHat"`` families -- the two
#   upstream ships ``vars/<Family>.yml`` for and tests in CI. Its
#   ``include_vars`` dispatch collapses to the :data:`FAMILIES` table here and
#   an off-target host returns at the family guard before its first ``yield``.
#   Archlinux is the third upstream family but has no reemote package module,
#   and Alpine is no upstream family at all (no ``vars/Alpine.yml``, so the
#   ``include_vars`` task fails there); neither reaches a request.
# * D2: ``python3-passlib`` is dropped from both families' default packages -- the
#   Ansible module hashed on the target host, which is why passlib sits in
#   its ``required_packages``; this role hashes control-side in the standard
#   library. ``required_packages`` still overrides.
# * D3: the symbolic default mode ``u+rw,g+r`` becomes the octal ``"0640"``;
#   the spool-and-install family takes octal digits only.
# * D4: the accepted ``hash_scheme`` set is the operation's, inherited from
#   ``files.HTPASSWD_SCHEMES`` -- the Ansible role's ``sha1`` and
#   ``crypt`` spellings are aliases, so ``bcrypt`` and ``descrypt`` work too.
#   Only ``sha256_crypt``/``sha512_crypt`` and the other passlib handlers stay
#   unimplemented, being outside what Apache or Nginx read.
# * D5: ``htpasswd_nolog`` is inert -- the composed file rides the install
#   spool descriptor, so no request line ever renders a password or hash. The
#   one visible surface is the ``FileContents`` barrier line, which echoes the
#   file's current text like ``repo_epel``'s ``fetch_url`` line does; prefer a
#   hashed scheme over ``plain``.
# * D6: credentials sharing one path are merged in a single read/write pair
#   (Ansible ran one ``htpasswd`` task per credential); the last credential
#   for a path decides its owner/group/mode. That batching is why the role
#   composes ``files.htpasswd_entry`` with ``files.install`` instead of one
#   ``files.htpasswd`` request per credential: requests in the same wave share
#   one ``FactCache``, so two entry operations for one file would each read
#   the pre-write text and the second would clobber the first, while the
#   barrier between paths serializes the pairs.
# """

from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, dnf, files
from ..modules.files import HTPASSWD_SCHEMES, FileContents
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

#: The role's Debian-family ``htpasswd_required_packages`` default, frozen from
#: ``vars/Debian.yml``. ``python3-passlib`` is dropped (D2): the hashing here
#: is standard-library Python, control-side.
UBUNTU_REQUIRED_PACKAGES: tuple[str, ...] = ("apache2-utils",)

#: ``__htpasswd_required_packages`` (RedHat), from ``vars/RedHat.yml``: the
#: ``httpd-tools`` package owns ``/usr/bin/htpasswd`` there, and
#: ``python3-passlib`` is dropped for the same reason (D2).
REDHAT_REQUIRED_PACKAGES: tuple[str, ...] = ("httpd-tools",)


@dataclass(frozen=True)
class FamilyProfile:
    """One family's frozen ``vars/<Family>.yml`` plus its package manager.

    The ``include_vars`` dispatch target (D1): the credential-file paths,
    ``owner``/``group`` and ``mode`` are per-item inventory values, so the only
    family-dependent answer the body needs is which manager installs which
    package list -- no fact barrier is required to pick the family.
    """

    packages: tuple[str, ...]
    installer: Callable[..., Any]


#: The two families upstream ships vars files for and tests in CI (its
#: ``meta/main.yml`` declares Debian, Ubuntu, Fedora and ArchLinux; ArchLinux
#: has no reemote package module, and Alpine is absent from every upstream
#: file). Anything else never reaches a request (D1).
FAMILIES: dict[str, FamilyProfile] = {
    "Ubuntu": FamilyProfile(
        packages=UBUNTU_REQUIRED_PACKAGES,
        installer=apt.packages,
    ),
    "RedHat": FamilyProfile(
        packages=REDHAT_REQUIRED_PACKAGES,
        installer=dnf.packages,
    ),
}

#: Ansible's ``htpasswd: mode`` default ``u+rw,g+r`` in the octal form the
#: spool-and-install family takes (D3).
DEFAULT_MODE = "0640"

#: The ``hash_scheme`` defaults/main.yml sets, kept as the default here.
DEFAULT_HASH_SCHEME = "apr_md5_crypt"

#: The ``hash_scheme`` values a credential may name (D4): inherited from the
#: operation, so the Ansible role's ``sha1`` and ``crypt`` spellings work as
#: aliases for ``apr_sha1`` and ``descrypt``.
SUPPORTED_SCHEMES = HTPASSWD_SCHEMES


def merge_credentials(current: str | None, creds: tuple["HtpasswdCredential", ...]) -> str:
    """The desired file text for ``creds``, given the file's ``current`` text.

    Folds the entry edit of :func:`reemote.modules.files.htpasswd_entry` over
    the credentials for one path. Pure and a fixpoint: applying it to its own
    output changes nothing, because every managed line then verifies.
    Credentials are processed in order (D6), so for a repeated name the last
    one wins exactly as Ansible's sequential per-task file re-reads would;
    unmanaged lines keep their place and content.
    """
    text = current
    for cred in creds:
        text = files.htpasswd_entry(text, cred.name, cred.password, cred.hash_scheme)
    return text


def group_credentials(
    creds: tuple["HtpasswdCredential", ...],
) -> list[tuple[str, tuple["HtpasswdCredential", ...]]]:
    """Credentials bucketed by path, in order of first appearance."""
    order: list[str] = []
    buckets: dict[str, list[HtpasswdCredential]] = {}
    for cred in creds:
        if cred.path not in buckets:
            order.append(cred.path)
            buckets[cred.path] = []
        buckets[cred.path].append(cred)
    return [(path, tuple(buckets[path])) for path in order]


class HtpasswdCredential(BaseModel):
    """One ``htpasswd_credentials`` list item: a user in a file.

    Frozen so the vars model stays hashable through the deploy body.
    ``password`` is never rendered: it only reaches the remote file through
    the install spool (D5).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    name: str
    password: str
    owner: str
    group: str
    mode: str = DEFAULT_MODE
    hash_scheme: str = DEFAULT_HASH_SCHEME

    @field_validator("path")
    @classmethod
    def _path_is_absolute(cls, value: str) -> str:
        """A relative path would silently write somewhere unexpected."""
        if not value.startswith("/"):
            raise ValueError(f"credential path must be absolute, got {value!r}")
        return value

    @field_validator("name")
    @classmethod
    def _name_has_no_colon(cls, value: str) -> str:
        """``name:hash`` is the file format; a colon would corrupt it."""
        if ":" in value:
            raise ValueError(f"credential name must not contain a colon, got {value!r}")
        if not value:
            raise ValueError("credential name must be a non-empty string")
        return value

    @field_validator("mode")
    @classmethod
    def _mode_is_octal(cls, value: str) -> str:
        """The install family takes octal digits only (D3)."""
        if len(value) not in (3, 4) or not value.isascii() or any(
            c not in "01234567" for c in value
        ):
            raise ValueError(
                f"credential mode must be 3 or 4 octal digits, got {value!r} "
                "(e.g. 'u+rw,g+r' is '0640')"
            )
        return value

    @field_validator("hash_scheme")
    @classmethod
    def _scheme_is_supported(cls, value: str) -> str:
        """Fail fast on a scheme the operation does not implement (D4).

        Delegated to :func:`reemote.modules.files.htpasswd_scheme`, so the
        Ansible spellings validate here exactly as they do at the write.
        """
        files.htpasswd_scheme(value)
        return value


class HtpasswdVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``htpasswd`` role mapping, so ``credentials`` there sets
    :attr:`credentials`. The model is frozen, so it stays hashable through the
    deploy body (:class:`~reemote.rolevars.VarsSet` is closed over by the
    factory).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    credentials: tuple[HtpasswdCredential, ...] = ()
    #: ``null`` falls back to the family's ``__htpasswd_required_packages``
    #: (D1), as the role's ``set_fact`` does for an undefined
    #: ``htpasswd_required_packages``; an empty tuple skips the request.
    required_packages: tuple[str, ...] | None = None
    nolog: bool = True

    @field_validator("required_packages", mode="before")
    @classmethod
    def _packages_to_tuple(cls, value: Any) -> Any:
        """Accept a list or a bare string in the inventory mapping."""
        if isinstance(value, str):
            return (value,)
        if isinstance(value, list):
            return tuple(value)
        return value


def htpasswd(v: VarsSet[HtpasswdVars]) -> Deploy:
    """Manage Apache htpasswd files on Ubuntu- and RedHat-family hosts.

    Args:
        v: The role's resolved variables, one :class:`HtpasswdVars` per host
            (``resolve_vars(HtpasswdVars, "htpasswd", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("htpasswd", htpasswd(v))(host)``.

    Raises:
        ValueError: A credential's path is relative, its name contains a
            colon, its mode is not octal digits, or its ``hash_scheme`` is
            outside :data:`SUPPORTED_SCHEMES` (D4). All are raised by
            :class:`HtpasswdVars` binding, before any host is contacted.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in FAMILIES:
            return

        profile = FAMILIES[host.family]
        # The role's `package:` task -- the generic Ansible module, so apt on
        # Ubuntu and dnf on RedHat (D1). With no credentials the packages are
        # still installed, exactly like Ansible; an empty override skips it.
        packages = (
            hv.required_packages
            if hv.required_packages is not None
            else profile.packages
        )
        if packages:
            yield op(
                profile.installer,
                name="Install the Apache utilities.",
                packages=packages,
                sudo=True,
            )

        for path, creds in group_credentials(hv.credentials):
            # The barrier that replaces the module's read of the file: the
            # two-tier elevated read sees 0640 root-owned files, None if the
            # file does not exist yet.
            current = yield fact(FileContents, path=path)
            last = creds[-1]
            # Content-idempotent whole-file write; the spool path is derived
            # from dest, so no secret ever reaches a plan line (D5).
            yield op(
                files.install,
                name=f"Manage htpasswd entries in {path}.",
                content=merge_credentials(current, creds),
                dest=path,
                mode=last.mode,
                user=last.owner,
                group=last.group,
                sudo=True,
            )
            # The install's idempotence is content-only; this companion
            # converges an owner/group/mode drift on an unchanged file.
            yield op(
                files.file,
                name=f"Ensure {path} ownership and mode.",
                path=path,
                user=last.owner,
                group=last.group,
                mode=last.mode,
                sudo=True,
            )

    return deploy


__all__ = [
    "HtpasswdCredential",
    "HtpasswdVars",
    "htpasswd",
]
