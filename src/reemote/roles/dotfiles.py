# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The dotfiles role (migrated from ``geerlingguy.dotfiles``).
#
# Links a user's dotfiles out of a Git checkout of a dotfiles repository: clone
# (or update) ``repo`` into ``repo_local_destination``, then symlink every name
# in ``files`` from that checkout into ``home``. :func:`dotfiles` is the whole
# task list and :class:`DotfilesVars` is ``defaults/main.yml``, bound from the
# inventory entry's ``dotfiles`` role mapping by
# :func:`~reemote.rolevars.resolve_vars`.
#
# The role is entirely family-neutral -- it installs no package, renders no
# template and touches no OS-specific path, and upstream ships no
# ``setup-Debian``/``setup-RedHat`` split (its ``meta`` declares GenericUNIX /
# GenericBSD / GenericLinux). The target families are the two its CI exercises
# -- ``ubuntu2204`` and ``rockylinux9`` -- so a host outside ``"Ubuntu"`` and
# ``"RedHat"`` hits the family guard's opening ``if`` and emits no requests, no
# barriers and no log lines at all. Because there is no OS dispatch, the guard
# is a scope statement, never a branch inside the body (deviation D1).
#
# The stream is **two waves on either pass -- the cheapest multi-barrier
# shape in the corpus, and the only barrier is a home-directory read**:
#
# 0. ``home = yield fact(server.Home)`` -- the login user's absolute home, which
#    the role's ``~`` defaults are expanded against (D2).
# 1. ``git.repo(src, dest, branch)`` -- clone or update the checkout -- then one
#    ``files.link(path, target, force=True, create_remote_dir=True)`` per dotfile
#    name, all applied in yield order so the clone lands before the links that
#    point into it.
#
# There is no handler upstream, so there is no ``checkpoint`` either -- a
# checkpoint would report to nobody (design doc section 4.3). ``files.link``
# reads the ``Link`` fact for its own idempotence, so the play's separate
# ``ls -F`` probe, its ``state: absent`` cleanup of a non-symlink, and its
# ``state: directory`` parent-folder task all collapse into the one link request
# (D3): a fresh pass creates the symlink (and ``mkdir -p``'s a missing parent),
# a rerun finds it already points where asked and emits nothing. A ``dry=True``
# preview parks on the leading ``server.Home`` barrier -- the clone destination
# and every link path are built from it, so nothing past wave 0 is faked.
#
# Everything is unprivileged: the play runs ``become: false`` throughout and so
# does every request here (``sudo`` stays at its ``False`` default), because
# cloning and symlinking happen inside the login user's own home (D6).
#
# Deviations from the Ansible role, all deliberate:
#
# * D1: the family guard is the body's opening ``if`` over ``("Ubuntu",
#   "RedHat")`` -- the CI matrix -- even though the role itself has no OS
#   dispatch and would run anywhere. An ``Alpine``/other host is dropped rather
#   than invented an upstream path it never had.
# * D2: the ``~`` defaults are resolved against a ``fact(server.Home)`` read.
#   ``git.repo`` ``shlex``-quotes its ``dest``, so a literal ``~/...`` would not
#   expand into a clone path; building every path from the resolved home keeps
#   the clone destination and the link targets absolute and consistent. A host
#   whose home cannot be resolved is skipped rather than linked against ``~``.
# * D3: the ``ls -F`` probe + ``state: absent`` removal + ``state: directory``
#   parent + ``state: link`` quartet collapses into one ``files.link(force=True,
#   create_remote_dir=True)`` per dotfile -- the operation reads the ``Link``
#   fact, removes a non-symlink in place of the one it wants, and creates the
#   parent directory, exactly the sequence the play spelled out. The probe's
#   ``failed_when: false``/``changed_when: false`` are subsumed: no separate
#   ``act`` is emitted, so there is nothing to swallow.
# * D4: ``repo_accept_hostkey`` has no reemote equivalent -- ``git.repo``
#   dropped the host-key (``ssh-keyscan``) option because there is no
#   ``known_hosts`` primitive. It is carried as an inert field; the default is
#   ``false`` and an ``https`` clone needs no host key, and an ``ssh://``
#   repository relies on the operator's own ``known_hosts``.
# * D5: ``repo_version`` maps onto ``git.repo``'s ``branch`` (a branch or tag);
#   the operation clones when the destination is not yet a repository and
#   switches/pulls when it is, which is what the Ansible ``git`` module's
#   ``version`` does on the default path.
# * D6: every request stays unprivileged (``sudo=False``), faithful to the
#   play's ``become: false``; this is the rare role that elevates nothing.
# * D7: type validation moves to ``DotfilesVars`` and the family scope to the
#   opening guard, so a wrongly typed variable is a pydantic rejection at
#   ``resolve_vars`` time, before any host is contacted.
# """

import posixpath
from collections.abc import Generator
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from ..core import op
from ..hosts import Host
from ..modules import files, git, server
from ..rolevars import VarsSet
from ..stages import Deploy, StageItem, fact

#: The families this migration targets: the two geerlingguy.dotfiles' CI
#: exercises (``ubuntu2204`` and ``rockylinux9``). The role has no OS dispatch
#: at all, so the guard is a scope decision rather than a branch -- a host in
#: any other family (Alpine included) returns before its first ``yield``.
TARGET_FAMILIES = ("Ubuntu", "RedHat")

#: The repo the role clones by default (``dotfiles_repo``).
DEFAULT_REPO = "https://github.com/geerlingguy/dotfiles.git"

#: The ref checked out by default (``dotfiles_repo_version``).
DEFAULT_REPO_VERSION = "master"

#: The checkout destination, relative to the login home
#: (``dotfiles_repo_local_destination``).
DEFAULT_REPO_DESTINATION = "~/Documents/dotfiles"

#: The directory the dotfiles are linked into (``dotfiles_home``).
DEFAULT_HOME = "~"

#: The dotfile names linked from the checkout into ``home``
#: (``dotfiles_files``).
DEFAULT_FILES = (".zshrc", ".gitignore", ".inputrc", ".vimrc")


# --- variables ---------------------------------------------------------------


class DotfilesVars(BaseModel):
    """The role's static inputs: ``defaults/main.yml``, unprefixed.

    Field names are bare -- :func:`~reemote.rolevars.resolve_vars` binds the
    inventory entry's ``dotfiles`` role mapping, so ``repo`` there sets
    :attr:`repo`. The model is frozen, so it stays hashable through the deploy
    body, and :attr:`files` is a ``tuple``, never a ``list`` (design doc
    section 8.1). The two path fields keep their upstream ``~`` defaults; the
    body expands them against the resolved login home (D2).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``dotfiles_repo``: the Git URL cloned into :attr:`repo_local_destination`.
    repo: str = DEFAULT_REPO
    #: ``dotfiles_repo_version``: the branch or tag checked out (D5).
    repo_version: str = DEFAULT_REPO_VERSION
    #: ``dotfiles_repo_accept_hostkey``: carried but inert -- reemote has no
    #: ``known_hosts`` primitive, so ``git.repo`` dropped the host-key helper
    #: (D4). Only meaningful for an ``ssh://`` repo, where it relies on the
    #: operator's own ``known_hosts``.
    repo_accept_hostkey: bool = False
    #: ``dotfiles_repo_local_destination``: where the repo is cloned (``~``
    #: expanded against the resolved home).
    repo_local_destination: str = DEFAULT_REPO_DESTINATION
    #: ``dotfiles_home``: the directory the dotfiles are linked into (``~``
    #: expanded against the resolved home).
    home: str = DEFAULT_HOME
    #: ``dotfiles_files``: the checkout-relative names to symlink into
    #: :attr:`home`; each becomes one :func:`~reemote.modules.files.link` request.
    files: tuple[str, ...] = DEFAULT_FILES

    @field_validator("files", mode="before")
    @classmethod
    def _normalize_sequence(cls, value: Any) -> Any:
        """A list becomes a tuple; a non-sequence falls through for pydantic to reject."""
        if isinstance(value, (list, tuple)):
            return tuple(value)
        return value

    @field_validator("files")
    @classmethod
    def _entries_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Every entry must be a non-empty, non-absolute checkout-relative name."""
        for item in value:
            if not isinstance(item, str) or not item:
                raise ValueError("files must hold non-empty dotfile names")
            if item.startswith(("/", "~")):
                raise ValueError("files entries must be repo-relative names, not paths")
        return value


# --- plan --------------------------------------------------------------------


@dataclass(frozen=True)
class DotfilesPlan:
    """One host's resolved clone destination and the links to create."""

    #: The Git URL to clone/keep ``origin`` pointed at.
    repo: str
    #: The absolute directory the repo is cloned into.
    dest: str
    #: The branch or tag checked out (``repo_version``).
    version: str
    #: ``(link_path, target)`` absolute pairs, one per requested dotfile, in the
    #: order given by :attr:`DotfilesVars.files`.
    links: tuple[tuple[str, str], ...]


def _expand_tilde(path: str, home: str) -> str:
    """Replace a leading ``~`` with the resolved absolute ``home`` (D2).

    ``~`` alone is the home; ``~/sub`` is the home joined to ``sub``; any
    other path (absolute, or a relative name) is returned untouched, so a
    caller who already supplies absolute paths is honoured verbatim.
    """
    if path == "~":
        return home
    if path.startswith("~/"):
        return home + path[1:]
    return path


def dotfiles_plan(hv: DotfilesVars, home: str) -> DotfilesPlan:
    """Resolve ``hv`` against the login ``home`` into a pure plan."""
    dest = _expand_tilde(hv.repo_local_destination, home)
    link_home = _expand_tilde(hv.home, home)
    links = tuple(
        (posixpath.join(link_home, name), posixpath.join(dest, name))
        for name in hv.files
    )
    return DotfilesPlan(repo=hv.repo, dest=dest, version=hv.repo_version, links=links)


# --- the role ----------------------------------------------------------------


def dotfiles(v: VarsSet[DotfilesVars]) -> Deploy:
    """Clone a dotfiles repository and symlink the requested files into a home.

    Args:
        v: The role's resolved variables, one :class:`DotfilesVars` per host
            (``resolve_vars(DotfilesVars, "dotfiles", inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`. It publishes no outputs -- no
        other role consumes them -- so it returns ``None`` on every path,
        including the family guard's early return and a host whose login home
        cannot be resolved.

    Raises:
        ValueError: A role variable is invalid -- a bad :attr:`DotfilesVars.files`
            entry (an empty name or a path rather than a checkout-relative
            name). Each is raised by pydantic while the variables are resolved,
            before any host is contacted; the deploy body itself never raises.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        hv = v.for_host(host)
        if host.family not in TARGET_FAMILIES:
            return

        # The role's one read: the login user's absolute home, which the ``~``
        # defaults are expanded against (D2). It leads, so a dry pass parks
        # here; a host whose home cannot be resolved is skipped rather than
        # cloning/linking against a literal ``~``.
        home = yield fact(server.Home)
        if not home:
            return

        plan = dotfiles_plan(hv, home)

        # ``Ensure dotfiles repository is cloned locally``: clone when the
        # destination is not yet a repository, otherwise switch to the branch
        # and pull (D5). Unprivileged -- the checkout lands in the user's home.
        yield op(
            git.repo,
            name="Ensure dotfiles repository is cloned locally",
            src=plan.repo,
            dest=plan.dest,
            branch=plan.version,
        )

        # The probe + ``state: absent`` + ``state: directory`` + ``state: link``
        # quartet as one idempotent link per name (D3): ``force=True`` replaces
        # a non-symlink, ``create_remote_dir=True`` makes the parent folder, and
        # a symlink already pointing at the checkout is left alone. Yielded
        # after the clone in the same wave, so the targets exist when linked.
        for link_path, target in plan.links:
            yield op(
                files.link,
                name=f"Ensure {posixpath.basename(link_path)} is linked",
                path=link_path,
                target=target,
                force=True,
                create_remote_dir=True,
            )

    return deploy


__all__ = [
    "DotfilesPlan",
    "DotfilesVars",
    "dotfiles",
    "dotfiles_plan",
]
