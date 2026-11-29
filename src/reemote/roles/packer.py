# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The Packer role (migrated from ``geerlingguy.packer``).
#
# Installs `Packer <https://www.packer.io>`_, HashiCorp's image and box builder,
# on Ubuntu hosts: the ``unzip`` prerequisite, then the release zip extracted
# into a directory on the system ``$PATH``. :func:`packer` is the whole task
# list and :class:`PackerVars` is ``defaults/main.yml``, bound from the
# inventory entry's ``packer`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# Target: hosts in the ``"Ubuntu"`` OS family -- the inventory's only apt-family
# name, so it covers the Debian family the upstream ``meta/main.yml`` declares
# beside Ubuntu. RedHat is deliberately excluded: that ``meta`` names no RHEL
# platform, the CI matrix runs only ``ubuntu2404`` and ``debian12``, and upstream
# retired the family on purpose (its history carries "Remove official support for
# RHEL. Rocky/Alma/Stream support is best-effort" and "Drop RHEL from tests on
# this role, been a while"). Alpine is nowhere in the role. Only the
# ``unzip`` task is family-specific at all -- mapping it to ``dnf.packages``
# would be the whole RedHat arm -- but parity follows what upstream supports,
# not what would happen to work. A host outside :data:`TARGET_FAMILIES` returns
# before its first ``yield`` and emits no requests, no barriers and no log lines
# at all.
#
# The stream is the shortest one a role can have: a single wave carrying the
# role's two tasks as requests, in task order. Nothing between them reads remote
# state, so there is no ``fact``, ``act``, ``checkpoint`` or ``control`` barrier,
# and the role ships no ``handlers/main.yml`` -- changing the binary never
# restarts anything, because Packer is a command you run, not a daemon:
#
# 0. :func:`install` -- ``apt.packages`` for ``unzip`` (the role's ``package``
#    task), then ``files.unarchive`` of the release zip into ``bin_path``
#    (the role's ``unarchive`` task), gated on its ``creates``.
#
# A fresh host and a converged host both run that one wave; the converged one
# simply reports two no-ops, and the ``creates`` gate means the zip is fetched
# neither time. A ``dry`` pass previews the same single wave.
#
# Deviations from the Ansible role, all deliberate:
#
# * **D1** the ``meta`` platform list (Ubuntu, Debian) freezes to the
#   ``"Ubuntu"`` family guard -- the inventory has no ``"Debian"`` family, and
#   every request is an apt/files operation of the Debian arm. The RedHat
#   exclusion and its evidence are above.
# * **D2** the molecule converge playbook's apt-index refresh ``pre_task``
#   (``apt: update_cache=true cache_valid_time=600``, itself gated
#   ``when: ansible_facts.os_family == 'Debian'``) is folded into the package
#   request as ``update=True, cache_valid_time=600``, so the role is
#   self-contained on a fresh host (the :mod:`reemote.roles.java` precedent).
#   The refresh is gated on the ``AptUpdateStamp`` fact against the controller's
#   clock, so a stale-cache refresh reports ``changed=True`` where the pre_task
#   forced ``changed_when: false``.
# * **D3** ``package: name=unzip state=present`` becomes
#   :func:`~reemote.modules.apt.packages` -- Ansible's generic ``package``
#   dispatcher, resolved for this role's one target family.
# * **D4** ``remote_src: true`` with a URL ``src`` downloads on the target in
#   Ansible; :func:`~reemote.modules.files.unarchive` fetches the zip
#   **control-side** and spools it to a URL-derived ``/tmp`` name (the
#   kubectl/helm/node_exporter stance). The controller needs egress to
#   ``releases.hashicorp.com``; the host downloads nothing.
# * **D5** the ``unarchive`` task's ``mode: 0755`` is **not** carried as
#   ``mode=``. ``files.unarchive`` implements it as a recursive ``chmod -R`` of
#   ``dest``, and this role's ``dest`` is the shared ``packer_bin_path`` --
#   ``/usr/local/bin`` -- so applying it there would re-mode every other
#   executable on the host (the issue #58 warning in the operation's own
#   docstring). The bit the task asked for is what the extraction already
#   yields: Packer's zips store the member ``packer`` as ``-rwxr-xr-x``, and the
#   operation's ``unzip -o`` restores the stored modes (a live run against an
#   Ubuntu host confirms it: the binary arrives ``0755 root:root`` and its
#   neighbours keep their own modes). No companion request (a ``files.file``
#   chmod, or a staging directory plus a ``files.copy``) is invented to restate a
#   permission that is already correct. Extracting the whole archive into
#   ``bin_path`` does mean the zip's other member -- ``LICENSE.txt`` -- lands
#   beside the binary, exactly as the role's single task leaves it there.
# * **D6** privilege: the role's tasks carry no ``become`` (molecule even
#   comments ``#become: true`` out, because its container runs as root), yet
#   ``/usr/local/bin`` is root-owned. Both requests here are flagged
#   ``sudo=True`` and the run-as identity comes from the inventory ``privilege``
#   section, never from an operation argument. The control-side fetch and the
#   spool transfer stay unprivileged regardless (transfers never elevate).
# * **D7** idempotence is the ``creates`` gate and nothing else, exactly as the
#   role wrote it: a present ``<bin_path>/packer`` short-circuits the extraction
#   with zero commands, so **raising ``version`` does not upgrade** an installed
#   binary -- remove it (or point ``bin_path`` somewhere else) to re-extract.
#   Unlike :mod:`reemote.roles.helm` or :mod:`reemote.roles.node_exporter`, no
#   version probe is added; ``packer version`` was never in the task list.
# * **D8** the download is unchecked -- no ``checksum``, as the role's
#   ``unarchive``. :func:`~reemote.modules.files.unarchive` accepts a
#   ``sha256:``-style pin, and Packer publishes ``_SHA256SUMS`` per release, but
#   shipping digest tables is a per-role decision this migration leaves to the
#   caller's mirror rather than inventing a table upstream does not have.
#
# The role publishes nothing to a composing role, so the deploy returns ``None``
# (design doc sections 9 and 17.2).
# """

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import apt, files
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem

# --- role constants (defaults/main.yml, frozen for the Ubuntu target) ---------

#: The release to install (``packer_version``); upstream's 2017 pin, kept
#: verbatim -- override it for a modern Packer (see the role's docs page).
DEFAULT_VERSION = "1.0.0"

#: The architecture (``packer_arch``), in HashiCorp's spelling
#: (``amd64``, ``arm64``, ``386``, ...). A plain default: the role reads no
#: ``ansible_architecture``, so the body needs no architecture fact.
DEFAULT_ARCH = "amd64"

#: Where the binary lands (``packer_bin_path``); a directory on ``$PATH``.
DEFAULT_BIN_PATH = "/usr/local/bin"

#: The archive member and the ``unarchive`` task's ``creates`` target:
#: ``{{ packer_bin_path }}/packer``, frozen as a name instead of a template.
BINARY = "packer"

#: The platform half of the release URL. The role hard-codes ``linux`` in the
#: URL (there is no ``packer_platform`` variable), so it is a constant here.
PLATFORM = "linux"

#: The download base of ``packer_url``'s formula.
RELEASE_BASE = "https://releases.hashicorp.com/packer"

#: The role's first task: ``package: name=unzip state=present``. The zip
#: extraction the second task performs runs ``unzip`` on the host, so the
#: prerequisite is what makes it work.
UNZIP_PACKAGE = "unzip"

#: The molecule pre_task's ``cache_valid_time`` (deviation D2).
APT_CACHE_VALID_TIME = 600

#: The families the role runs on; anything else returns before its first
#: ``yield`` and emits no requests, no barriers and no log lines. Ubuntu is the
#: inventory's apt-family name, which covers the Debian platform upstream
#: declares beside it; RedHat was removed upstream and Alpine is never claimed
#: (see the module docstring's Target paragraph).
TARGET_FAMILIES: tuple[str, ...] = ("Ubuntu",)


# --- variables ---------------------------------------------------------------


class PackerVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``packer`` role mapping, so ``version`` there sets
    :attr:`version`. The model is frozen, so it stays hashable through the
    deploy body (a :class:`~reemote.rolevars.VarsSet` is closed over by the
    factory), and ``extra="forbid"`` turns a typo in that mapping into a
    ``ValidationError`` raised before any host is contacted.

    Every field feeds a path or a URL, so all three are validated as plain
    components rather than trusted strings: one ``../`` in a version would
    otherwise rewrite the download URL and the extraction target together.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The Packer release (``packer_version``); feeds the URL and nothing else,
    #: so changing it does not re-run an installed binary (deviation D7).
    version: str = DEFAULT_VERSION
    #: The release architecture (``packer_arch``), HashiCorp's spelling.
    arch: str = DEFAULT_ARCH
    #: The directory the zip is extracted into (``packer_bin_path``); it must
    #: already exist, as the role's task assumes (``unarchive`` creates
    #: ``dest`` when absent, but a ``$PATH`` directory is the package
    #: manager's or the operator's, not this role's).
    bin_path: str = DEFAULT_BIN_PATH

    @field_validator("version", "arch")
    @classmethod
    def _name_plain(cls, value: str) -> str:
        """A path-shaped component would corrupt the URL and the ``creates`` path."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"packer name component must be a non-empty string, got {value!r}"
            )
        value = value.strip()
        if "/" in value or value.startswith("."):
            raise ValueError(
                f"packer name component must be plain, got {value!r}"
            )
        return value

    @field_validator("bin_path")
    @classmethod
    def _bin_path_absolute(cls, value: str) -> str:
        """A relative bin path would land beside the connecting user's cwd."""
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"packer_bin_path must be a non-empty string, got {value!r}"
            )
        if not value.startswith("/"):
            raise ValueError(f"packer_bin_path must be absolute, got {value!r}")
        return value.rstrip("/")


# --- pure helpers ------------------------------------------------------------


def packer_url(version: str, arch: str) -> str:
    """The role's ``unarchive`` URL formula (``tasks/main.yml``).

    ``https://releases.hashicorp.com/packer/{{ packer_version }}/packer_{{
    packer_version }}_linux_{{ packer_arch }}.zip``, with the platform frozen to
    :data:`PLATFORM` exactly as the role hard-codes it.
    """
    return f"{RELEASE_BASE}/{version}/packer_{version}_{PLATFORM}_{arch}.zip"


def binary_path(bin_path: str) -> str:
    """The managed binary's path: the role's ``{{ packer_bin_path }}/packer``.

    Both the ``unarchive`` ``creates:`` gate and the README's ``$PATH`` claim
    name this file.
    """
    return f"{bin_path}/{BINARY}"


# --- the deploy stages (each returns a per-host generator) --------------------


def install(hv: PackerVars) -> Deploy:
    """``tasks/main.yml``, task for task, in task order.

    ``apt.packages`` carries the molecule pre_task's index refresh (deviation
    D2). ``files.unarchive``'s ``src`` is the release URL, so the zip is fetched
    control-side and spooled (deviation D4), and its ``creates`` names the
    installed binary -- the role's own ``creates:`` argument -- so a converged
    host runs no command and fetches nothing (deviation D7). No ``mode=`` is
    passed: the recursive ``chmod -R`` it would mean has no business on a shared
    bin directory, and the archive's stored ``0755`` is what the extraction
    leaves behind (deviation D5). Both requests elevate (deviation D6).
    """
    url = packer_url(hv.version, hv.arch)
    creates = binary_path(hv.bin_path)

    def deploy(host: Host) -> Generator[StageItem, Any]:
        yield op(
            apt.packages,
            name="Ensure unzip is installed.",
            packages=(UNZIP_PACKAGE,),
            update=True,
            cache_valid_time=APT_CACHE_VALID_TIME,
            sudo=True,
        )
        yield op(
            files.unarchive,
            name="Download and unarchive Packer.",
            src=url,
            dest=hv.bin_path,
            creates=creates,
            sudo=True,
        )

    return deploy


# --- the factory --------------------------------------------------------------


def packer(v: VarsSet[PackerVars]) -> Deploy:
    """Install Packer from its release zip on Ubuntu hosts.

    Args:
        v: The role's resolved variables, one :class:`PackerVars` per host
            (``resolve_vars(PackerVars, "packer", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. Publishes nothing, so the
        generator returns ``None``; a composing role sequences it with
        ``yield from scoped("packer", packer(v))(host)``.

    Raises:
        ValueError: A role variable is invalid (raised by pydantic while the
            variables are resolved), or ``bin_path`` exists as a non-directory
            (``files.unarchive`` refuses to extract into a file).
        OSError: The control-side fetch cannot reach :data:`RELEASE_BASE`
            (deviation D4), or ``apt.packages``' ``apt-get``/``dpkg`` commands
            fail on the host.

    Note:
        Changing :attr:`PackerVars.version` does not replace an installed
        binary -- the ``creates`` gate the role writes (deviation D7).
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return
        yield from install(hv)(host)

    return deploy


__all__ = [
    "PackerVars",
    "packer",
]
