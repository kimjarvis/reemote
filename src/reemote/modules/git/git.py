# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The ``git`` module: the ``GitBranch``, ``GitConfig``, ``GitHeadDetached``,
# ``GitIsRepo``, ``GitLocalCommit``, ``GitRemoteBranchCommit``, ``GitRemoteUrl``,
# ``GitSshKeyConfigured``, ``GitStatus``, ``GitSubmodule``, ``GitTag`` and
# ``GitTrackingBranch`` facts plus the ``config``, ``repo`` and ``worktree``
# operations and their typed command descriptors.
#
# Fact side: ``GitBranch`` (the branch or tag ``git describe --all`` reports
# for a repository), ``GitConfig`` (the configuration items of a repository's
# local config, or of the login user's global/system config, as
# ``GitConfigItem`` entries),
# ``GitHeadDetached`` (whether ``HEAD`` is detached on a commit rather than a
# branch, a tri-state), ``GitIsRepo`` (whether a directory is a valid git work
# tree), ``GitLocalCommit`` (the SHA a local ref resolves to),
# ``GitRemoteBranchCommit`` (the tip SHA of a branch on a remote, via
# ``git ls-remote``), ``GitRemoteUrl`` (a remote's fetch or push URL),
# ``GitSshKeyConfigured`` (whether ``ssh -T`` authenticates to a git remote
# host), ``GitStatus`` (the working tree's staged, unstaged and untracked
# changes), ``GitSubmodule`` (each submodule's path, SHA and sync state, as
# ``GitSubmoduleStatus`` entries), ``GitTag`` (the repository's tags, as
# ``GitTagInfo`` entries) and ``GitTrackingBranch`` (the
# upstream tracking branch of the checked-out branch). ``GitHeadDetached``,
# ``GitIsRepo``, ``GitRemoteUrl``, ``GitSshKeyConfigured``, ``GitStatus`` and
# ``GitSubmodule`` are reemote-original -- there is no counterpart --
# and back the safe-pull, idempotency and pre-flight checks the migrated facts
# cannot. Every fact but ``GitSshKeyConfigured`` takes the repository path it
# reads, and each repo-scoped command carries the ``! test -d <repo> ||``
# guard, so a missing repository directory short-circuits to no output instead
# of failing the read. Like every fact they are phase-unaware: the ``process``
# coroutine just gathers the raw value.
#
# Operation side: ``git.config`` manages a git configuration item at the repository,
# user or system level, comparing against ``GitConfig`` and yielding the
# ``GitConfigCommand`` descriptor only on a difference; ``git.repo`` clones or updates a
# repository -- reconciling ``origin`` against ``src`` through
# ``GitConfig``/``GitBranch``/``GitTag``/``GitLocalCommit``/ ``GitRemoteBranchCommit``
# and yielding the ``GitCloneCommand``/``GitRemoteSetUrlCommand``/``GitFetchCommand``/
# ``GitCheckoutCommand``/``GitRepoPullCommand``/``GitSubmoduleUpdateCommand``
# descriptors; ``git.worktree`` manages git working trees -- adding one from a source
# repository, pulling an existing one, or removing it -- and yields the
# ``GitWorktreeAddCommand``/``GitWorktreeRemoveCommand``/``GitPullCommand`` descriptors.
# """

import posixpath
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, TypedDict

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import Host

# The SHA matcher: a full 40-character (SHA-1) or
# 64-character (SHA-256) lowercase hex digest. ``GitLocalCommit`` and
# ``GitRemoteBranchCommit`` keep an answer only when it fullmatches, so an
# error message or a truncated digest never passes as a commit SHA.
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# The ref prefixes ``git describe --all`` prints, which ``GitBranch``
# strips (the ``re.sub(r"(heads|tags)/", "", ...)`` form): a branch
# answers ``heads/<name>``, a tagged commit ``tags/<name>``.
_DESCRIBE_PREFIX_RE = re.compile(r"(heads|tags)/")

# The upstream separator in ``git status --branch --porcelain``'s header
# row (``## <branch>...<upstream> [<ahead/behind>...]``): the token after
# the ``...`` is ``GitTrackingBranch``'s answer, and ``\S+`` stops at the
# first space so the trailing status detail never reaches the match.
_TRACKING_RE = re.compile(r"\.{3}(\S+)\b")

# The ``git submodule status`` leading-character states, which
# ``GitSubmodule`` maps each row's prefix through: a space is an
# initialized submodule sitting at the recorded commit, ``-`` is one that is
# not initialized, ``+`` is a checked-out commit that differs from the
# recorded one, and ``U`` is a merge conflict. Any other prefix (a future git
# state) reads as ``unknown`` rather than raising.
_SUBMODULE_STATES = {
    " ": "synced",
    "-": "uninitialized",
    "+": "modified",
    "U": "conflicted",
}


# --- Shared helpers ----------------------------------------------------------


def _normalize_config_key(key: str) -> str:
    """Normalize a git config key the way ``git config -l`` reports it.

    Both [`git.config`][reemote.modules.git.git.config]'s comparison and the simulated ``git config`` write use it so a mixed-case
      key converges.

    Args:
        key (str): The ``key`` parameter.
    """
    parts = key.split(".")
    parts[0] = parts[0].lower()
    parts[-1] = parts[-1].lower()
    return ".".join(parts)


# --- Facts -------------------------------------------------------------------


class GitBranch:
    """The branch a repository is on, according to ``git describe --all``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git describe --all)
    ```

    **Returns:**

    ``str``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitBranch`][reemote.modules.git.git.GitBranch]: ``git describe --all`` prints the current ref as ``heads/<branch>`` (or ``tags/<tag>`` on a tagged
          commit) and the ``heads/``/``tags/`` prefix is stripped, so a checkout of ``develop``
          reads as::
        "develop"
        A missing repository directory short-circuits the ``! test -d <repo> ||`` guard to no output,
          which reads as ``""``. The repo path is ``shlex``-quoted. The ``requires_command`` gating is
          deliberately dropped: with the directory present, a *missing* ``git`` exits
          127, which ``run_shell`` reports as ``CommandNotFoundError`` rather than ``""``.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_DESCRIBE_PREFIX_RE``.
    """

    # ``git.GitBranch``: ``git describe --all`` prints the
    # current ref as ``heads/<branch>`` (or ``tags/<tag>`` on a tagged
    # commit) and the ``heads/``/``tags/`` prefix is stripped, so a checkout
    # of ``develop`` reads as::
    #
    #     "develop"
    #
    # A missing repository directory short-circuits the
    # ``! test -d <repo> ||`` guard to no output, which reads as ``""``.
    # The repo path is ``shlex``-quoted -- a deliberate deviation from
    # The baseline, which interpolates it raw. The ``requires_command``
    # gating is deliberately dropped: with the directory present, a *missing*
    # ``git`` exits 127, which ``run_shell`` reports as ``CommandNotFoundError``
    # rather than ``""``.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell describing the repo's current ref, guarded on the directory.

        The repo path is quoted, so a path carrying shell metacharacters is read literally
          rather than executed.
        """
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git describe --all)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Parse ``git describe --all`` output into the ref name.

        The ``heads/``/``tags/`` prefix is stripped from the joined output (the ``re.sub`` form);
          empty output reads as ``""``.
        """
        return _DESCRIBE_PREFIX_RE.sub("", "\n".join(output))

    @classmethod
    async def process(cls, host: Host, repo: str) -> str:
        branches = getattr(host, "git_branches", None)
        if branches is not None:
            # SimulatedHost seam: repo path -> branch name. str is
            # immutable, so no copy is needed; an unknown repo reads as
            # "", like the short-circuited directory guard.
            return branches.get(repo, "")
        # Real transport: `git describe --all` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitConfigItem(TypedDict):
    """``GitConfigItem`` response fields.

    Returned by [`GitConfig`][reemote.modules.git.git.GitConfig].

    Attributes:
        key (str): The configuration item's key, for example ``user.email``.
        values (list[str]): The key's values in listing order; a multi-valued key
            (``safe.directory``) keeps every entry.

    Note: Implementation details
        One configuration item [`GitConfig`][reemote.modules.git.git.GitConfig] reports.

        A TypedDict rather than a class instance, like ``AptSource``: entries are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One configuration item ``GitConfig`` reports.
    #
    # A TypedDict rather than a class instance, like ``AptSource``: entries
    # are ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly.

    key: str
    values: list[str]


class GitConfig:
    """The git configuration items, as a list of key/values entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | <code>str &#124; None</code> | Target-host path to the git repository whose local config is read; `None` reads the global or system scope selected by `system`. | `None` |
    | `system` | `bool` | Read the system configuration (`--system`) instead of the global configuration (`--global`); only used when `repo` is `None`. | `False` |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git config --local -l)
    ```

    **Returns:**

    ``list[GitConfigItem]``

    ::: reemote.modules.git.git.GitConfigItem
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitConfig`][reemote.modules.git.git.GitConfig]: ``git config -l`` prints ``key=value`` rows and the rows fold into one ``GitConfigItem`` per
          key, in first-appearance order -- a multi-valued key (``safe.directory``) keeps every
          value in its ``values`` list in listing order -- for example::
        [{"key": "user.email", "values": ["nick@gmail.com"]}]
        The entry list is a deliberate shape deviation from the key -> value-list dict
          (the TypedDict-entry guideline). Without a ``repo`` the login user's scope is
          read -- ``git config --global -l || true``, or ``git config --system -l || true`` with ``system=True`` -- where the ``|| true`` guard maps a
          missing git or config file to ``[]`` (an empty-dict default, projected onto
          entries). With a ``repo`` the repository's ``--local`` config is read, and a
          missing directory short-circuits the ``! test -d`` guard to ``[]`` as well. Rows
          without an ``=`` are skipped (a naive parser would raise ``ValueError`` on them;
          reemote hardens the parser). The repo path is ``shlex``-quoted.

        Transport uses ``run_shell`` transport.
    """

    # ``git.GitConfig``: ``git config -l`` prints
    # ``key=value`` rows and the rows fold into one ``GitConfigItem`` per
    # key, in first-appearance order -- a multi-valued key
    # (``safe.directory``) keeps every value in its ``values`` list in
    # listing order -- for example::
    #
    #     [{"key": "user.email", "values": ["nick@gmail.com"]}]
    #
    # The entry list is a deliberate shape deviation from the
    # key -> value-list dict (the TypedDict-entry guideline). Without a
    # ``repo`` the login user's scope is read -- ``git config
    # --global -l || true``, or ``git config --system -l || true`` with
    # ``system=True`` -- where the
    # ``|| true`` guard maps a missing git or config file to ``[]``
    # (an empty-dict default, projected onto entries). With a
    # ``repo`` the repository's
    # ``--local`` config is read, and a missing directory short-circuits the
    # ``! test -d`` guard to ``[]`` as well. Rows without an ``=`` are
    # skipped (a naive parser would raise ``ValueError`` on them; reemote hardens
    # the parser). The repo path is ``shlex``-quoted -- a deliberate
    # deviation from the baseline, which interpolates it raw.

    @classmethod
    def command(cls, repo: str | None = None, system: bool = False) -> str:
        """Shell listing the config items of the requested scope.

        ``repo=None`` reads the global (or with ``system=True`` the system) scope, swallowing a missing
          config with ``|| true``; a ``repo`` reads its local config behind the directory guard.
        """
        if repo is None:
            level = "--system" if system else "--global"
            return f"git config {level} -l || true"
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git config --local -l)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[GitConfigItem]:
        """Parse ``git config -l`` rows into the config item list.

        Each ``key=value`` row appends its value to the key's list (the split is on the *first*
          ``=``, so a value may contain ``=``); rows without an ``=`` are skipped. One
          entry is emitted per key, in first-appearance order.
        """
        items: dict[str, list[str]] = {}
        for line in output:
            key, sep, value = line.partition("=")
            if not sep:
                continue
            items.setdefault(key, []).append(value)
        return [{"key": key, "values": values} for key, values in items.items()]

    @classmethod
    async def process(
        cls, host: Host, repo: str | None = None, system: bool = False
    ) -> list[GitConfigItem]:
        scope = repo if repo is not None else ("system" if system else "global")
        configs = getattr(host, "git_configs", None)
        if configs is not None:
            # SimulatedHost seam: scope key -> config dict, where the scope
            # key is the repo path or the "global"/"system" sentinel. The
            # dict store (mutated by the simulated ``git.config``) is
            # projected into entries with copied value lists so callers
            # never mutate the simulated state; an unknown scope reads as
            # [] (an empty-dict default, projected).
            return [
                {"key": key, "values": list(values)}
                for key, values in configs.get(scope, {}).items()
            ]
        # Real transport: `git config -l` over asyncssh.
        stdout = await host.run_shell(cls.command(repo, system))
        return cls.parse(stdout.splitlines())


class GitHeadDetached:
    """Whether the repository's ``HEAD`` is detached, or None if undetermined.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && if git symbolic-ref -q HEAD >/dev/null 2>&1; then echo attached; elif git rev-parse --git-dir >/dev/null 2>&1; then echo detached; fi)
    ```

    **Returns:**

    ``bool`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``git symbolic-ref -q HEAD`` succeeds --
          printing ``refs/heads/<branch>`` -- while ``HEAD`` points at a branch, and fails silently when
          ``HEAD`` is detached on a bare commit, the state a tag checkout leaves behind
          and where a later ``git pull`` fails. The probe is wrapped so the three outcomes
          stay distinguishable, and the answer is that tri-state, for example::
        True   # detached: a tag or commit is checked out directly
        ``attached`` reads as ``False`` (``HEAD`` is on a branch), ``detached`` as ``True``, and
          *no* token -- a missing repository directory (the ``! test -d`` guard) or a
          directory that is not a repository (the ``git rev-parse --git-dir`` fallback also fails) -- reads
          as ``None``, so an absent or invalid repository is never mistaken for a
          detached one (an operation can then clone instead of skipping the pull). The
          repo path is ``shlex``-quoted, like every sibling fact.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # A reemote-original fact (there is no counterpart). ``git symbolic-ref
    # -q HEAD`` succeeds -- printing ``refs/heads/<branch>`` -- while ``HEAD``
    # points at a branch, and fails silently when ``HEAD`` is detached on a bare
    # commit, the state a tag checkout leaves behind and where a later ``git
    # pull`` fails. The probe is wrapped so the three outcomes stay
    # distinguishable, and the answer is that tri-state, for example::
    #
    #     True   # detached: a tag or commit is checked out directly
    #
    # ``attached`` reads as ``False`` (``HEAD`` is on a branch), ``detached`` as
    # ``True``, and *no* token -- a missing repository directory (the
    # ``! test -d`` guard) or a directory that is not a repository (the ``git
    # rev-parse --git-dir`` fallback also fails) -- reads as ``None``, so an
    # absent or invalid repository is never mistaken for a detached one (an
    # operation can then clone instead of skipping the pull). The repo path is
    # ``shlex``-quoted, like every sibling fact.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell printing ``attached``/``detached``, guarded on the directory.

        ``git symbolic-ref -q HEAD`` is the primary probe; a ``git rev-parse --git-dir`` fallback separates a detached ``HEAD`` from
          a directory that is not a repository at all, which prints neither token.
        """
        quoted = shlex.quote(repo)
        return (
            f"! test -d {quoted} || (cd {quoted} && "
            "if git symbolic-ref -q HEAD >/dev/null 2>&1; then echo attached; "
            "elif git rev-parse --git-dir >/dev/null 2>&1; then echo detached; fi)"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool | None:
        """Parse the ``attached``/``detached`` token into the tri-state.

        ``detached`` reads as ``True`` and ``attached`` as ``False``; any other first non-blank line --
          including no output at all -- reads as ``None`` (the repository state could not be
          determined).
        """
        for line in output:
            token = line.strip()
            if not token:
                continue
            if token == "detached":
                return True
            if token == "attached":
                return False
            return None
        return None

    @classmethod
    async def process(cls, host: Host, repo: str) -> bool | None:
        detached = getattr(host, "git_head_detached", None)
        if detached is not None:
            # SimulatedHost seam: repo path -> detached bool. An absent repo
            # reads as None (undetermined), like the wrapped probe printing
            # no token for a missing or invalid repository.
            return detached.get(repo)
        # Real transport: the `git symbolic-ref` probe over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitIsRepo:
    """Whether a directory is a valid git working-tree repository.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git rev-parse --is-inside-work-tree 2>/dev/null)
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``git rev-parse --is-inside-work-tree`` asks git itself to
          resolve the working tree, so it *validates* the repository instead of merely
          trusting that a ``.git`` directory exists -- a corrupt or half-initialized
          ``.git`` answers nothing::
        True
        The answer is ``True`` only when the first output line is exactly ``true``. A
          missing repository directory (the ``! test -d`` guard), a directory that is not a
          repository, a *bare* repository (which has no work tree, so ``--is-inside-work-tree`` prints
          ``false``) and a corrupt ``.git`` all read as ``False`` (``2>/dev/null`` swallows git's
          ``fatal:`` diagnostic). This is a more precise validity check than probing for a
          ``.git`` directory, so an operation can refuse to act on a broken checkout. The
          repo path is ``shlex``-quoted, like every sibling fact.

        Transport uses ``run_shell`` transport.
    """

    # A reemote-original fact (there is no counterpart). ``git rev-parse
    # --is-inside-work-tree`` asks git itself to resolve the working tree, so it
    # *validates* the repository instead of merely trusting that a ``.git``
    # directory exists -- a corrupt or half-initialized ``.git`` answers
    # nothing::
    #
    #     True
    #
    # The answer is ``True`` only when the first output line is exactly ``true``.
    # A missing repository directory (the ``! test -d`` guard), a directory that
    # is not a repository, a *bare* repository (which has no work tree, so
    # ``--is-inside-work-tree`` prints ``false``) and a corrupt ``.git`` all read
    # as ``False`` (``2>/dev/null`` swallows git's ``fatal:`` diagnostic). This
    # is a more precise validity check than probing for a ``.git`` directory, so
    # an operation can refuse to act on a broken checkout. The repo path is
    # ``shlex``-quoted, like every sibling fact.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell resolving the work tree, guarded on the directory.

        ``2>/dev/null`` swallows the ``fatal: not a git repository`` a non-repository writes, leaving ``process`` to report
          ``False``.
        """
        quoted = shlex.quote(repo)
        return (
            f"! test -d {quoted} || "
            f"(cd {quoted} && git rev-parse --is-inside-work-tree 2>/dev/null)"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Parse ``git rev-parse --is-inside-work-tree`` into a bool.

        ``True`` only when the first non-blank line is exactly ``true``; anything else --
          including no output -- reads as ``False``.
        """
        for line in output:
            token = line.strip()
            if not token:
                continue
            return token == "true"
        return False

    @classmethod
    async def process(cls, host: Host, repo: str) -> bool:
        repos = getattr(host, "git_repos", None)
        if repos is not None:
            # SimulatedHost seam: the set of paths that are valid work-tree
            # repositories. Membership is the answer; an absent repo reads as
            # False, like the guard/rev-parse printing no `true`.
            return repo in repos
        # Real transport: `git rev-parse --is-inside-work-tree` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitLocalCommit:
    """The SHA of a local ref (default ``HEAD``) in a repository, or None.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |
    | `ref` | `str` | Local ref or revision resolved by `git rev-parse`. | `'HEAD'` |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git rev-parse <ref> 2>/dev/null) || true
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitLocalCommit`][reemote.modules.git.git.GitLocalCommit]: ``git rev-parse <ref>`` prints the commit digest the ref resolves to, and the first
          line is kept only when it fullmatches a 40-character (SHA-1) or 64-character
          (SHA-256) lowercase hex digest, for example::
        "1a2b3c4d5e6f7890abcdef1234567890abcdef12"
        A missing repository directory (the ``! test -d`` guard), an unknown ref (``2>/dev/null``
          plus the trailing ``|| true`` swallow the failure) or any non-SHA answer reads as
          ``None``, exactly like the fixtures. The repo path and the ref are
          ``shlex``-quoted.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_SHA_RE``,
          returning ``None`` when input is empty or unmatched.
    """

    # ``git.GitLocalCommit``: ``git rev-parse <ref>``
    # prints the commit digest the ref resolves to, and the first line is
    # kept only when it fullmatches a 40-character (SHA-1) or 64-character
    # (SHA-256) lowercase hex digest, for example::
    #
    #     "1a2b3c4d5e6f7890abcdef1234567890abcdef12"
    #
    # A missing repository directory (the ``! test -d`` guard), an unknown
    # ref (``2>/dev/null`` plus the trailing ``|| true`` swallow the
    # failure) or any non-SHA answer reads as ``None``, exactly like
    # the fixtures. The repo path and the ref are ``shlex``-quoted --
    # a deliberate deviation from the baseline, which interpolates both raw.

    @classmethod
    def command(cls, repo: str, ref: str = "HEAD") -> str:
        """Shell resolving the ref's SHA, swallowing every failure mode.

        The directory guard, ``2>/dev/null`` and ``|| true`` keep a missing repo, an unknown ref and a
          missing git all at no output.
        """
        quoted = shlex.quote(repo)
        return (
            f"! test -d {quoted} || "
            f"(cd {quoted} && git rev-parse {shlex.quote(ref)} 2>/dev/null) || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Parse ``git rev-parse`` output into the SHA string, or None.

        Only the first line is considered: it must fullmatch the SHA digest shape (40 or
          64 lowercase hex characters); anything else -- including no output at all -- reads
          as ``None``.
        """
        for line in output:
            stripped = line.strip()
            return stripped if _SHA_RE.fullmatch(stripped) else None
        return None

    @classmethod
    async def process(cls, host: Host, repo: str, ref: str = "HEAD") -> str | None:
        commits = getattr(host, "git_local_commits", None)
        if commits is not None:
            # SimulatedHost seam: repo path -> ref -> SHA. str is
            # immutable, so no copy is needed; an unknown repo or ref
            # reads as None, like the swallowed rev-parse failure.
            return commits.get(repo, {}).get(ref)
        # Real transport: `git rev-parse` over asyncssh.
        stdout = await host.run_shell(cls.command(repo, ref))
        return cls.parse(stdout.splitlines())


class GitRemoteBranchCommit:
    """The tip SHA of a branch on a remote, via ``git ls-remote``, or None.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |
    | `remote` | `str` | Name of the remote to query. | `'origin'` |
    | `branch` | <code>str &#124; None</code> | Remote branch name to query; `None` or an empty string asks for the remote's `HEAD`. | `None` |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git ls-remote <remote> <branch> 2>/dev/null | head -n1)
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitRemoteBranchCommit`][reemote.modules.git.git.GitRemoteBranchCommit]: ``git ls-remote <remote> <branch>`` prints ``<sha>\\\\t<ref>`` rows and the first column of the first row
          (``| head -n1``) is kept when it fullmatches the SHA digest shape, for example::
        "1a2b3c4d5e6f7890abcdef1234567890abcdef12"
        ``branch`` defaults to ``None``, which asks for the remote's ``HEAD``; a falsy
          branch (``None`` or ``""``) takes that default. A missing repository
          directory (the ``! test -d`` guard), a missing ``git`` (its exit 127 masked by the
          pipeline into ``head -n1``), an unreachable remote or an unknown branch (``2>/dev/null``)
          reads as ``None``, as does a first column that is not a full digest. The repo
          path, remote name and ref are ``shlex``-quoted.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_SHA_RE``,
          returning ``None`` when input is empty or unmatched.
    """

    # ``git.GitRemoteBranchCommit``: ``git ls-remote
    # <remote> <branch>`` prints ``<sha>\\t<ref>`` rows and the first column
    # of the first row (``| head -n1``) is kept when it fullmatches the SHA
    # digest shape, for example::
    #
    #     "1a2b3c4d5e6f7890abcdef1234567890abcdef12"
    #
    # ``branch`` defaults to ``None``, which asks for the remote's ``HEAD``;
    # a falsy branch (``None`` or ``""``) takes that default, exactly like
    # The baseline truthiness check. A missing repository directory (the
    # ``! test -d`` guard), a missing ``git`` (its exit 127 masked by the
    # pipeline into ``head -n1``), an unreachable remote or an unknown branch
    # (``2>/dev/null``) reads as ``None``, as does a first column that is
    # not a full digest. The repo path, remote name and ref are
    # ``shlex``-quoted -- a deliberate deviation from the baseline, which
    # interpolates them raw.

    @classmethod
    def command(cls, repo: str, remote: str = "origin", branch: str | None = None) -> str:
        """Shell listing the remote's ref, guarded on the directory.

        A falsy ``branch`` asks for the remote's ``HEAD``, mirroring the ``ref = branch if branch else "HEAD"`` default.
        """
        ref = branch if branch else "HEAD"
        quoted = shlex.quote(repo)
        return (
            f"! test -d {quoted} || (cd {quoted} && git ls-remote "
            f"{shlex.quote(remote)} {shlex.quote(ref)} 2>/dev/null | head -n1)"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Parse ``git ls-remote`` output into the tip SHA, or None.

        Only the first row's first tab-separated column is considered, and only when it
          fullmatches the SHA digest shape; anything else -- including no output at all --
          reads as ``None``.
        """
        for line in output:
            digest = line.strip().split("\t", 1)[0]
            return digest if _SHA_RE.fullmatch(digest) else None
        return None

    @classmethod
    async def process(
        cls, host: Host, repo: str, remote: str = "origin", branch: str | None = None
    ) -> str | None:
        # Resolve the effective ref first, even on the simulated path, so
        # a falsy branch keys the seam as "HEAD" on both transports.
        ref = branch if branch else "HEAD"
        commits = getattr(host, "git_remote_commits", None)
        if commits is not None:
            # SimulatedHost seam: repo path -> remote name -> ref -> SHA.
            # str is immutable, so no copy is needed; an unknown repo,
            # remote or ref reads as None, like the swallowed ls-remote
            # failure.
            return commits.get(repo, {}).get(remote, {}).get(ref)
        # Real transport: `git ls-remote` over asyncssh.
        stdout = await host.run_shell(cls.command(repo, remote, branch))
        return cls.parse(stdout.splitlines())


class GitRemoteUrl:
    """A remote's fetch (or push) URL, or None when it cannot be resolved.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |
    | `remote` | `str` | Name of the remote to query. | `'origin'` |
    | `push` | `bool` | Read the push URL (`--push`) instead of the fetch URL. | `False` |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git remote get-url <remote> 2>/dev/null)
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``git remote get-url <remote>`` prints the URL a
          repository fetches from -- or, with ``push=True``, the one it pushes to (``--push``) --
          for example::
        "git@github.com:acme/app.git"
        ``remote`` defaults to ``origin``. A missing repository directory (the ``! test -d``
          guard), an unknown remote (``git remote get-url`` exits 2 with ``error: No such remote``, swallowed by ``2>/dev/null``)
          and any other failure all read as ``None``, so an operation can compare the
          answer against the URL it expects and re-point a migrated remote instead of
          pulling from the wrong one. The repo path and the remote name are
          ``shlex``-quoted, like every sibling fact.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # A reemote-original fact (there is no counterpart). ``git remote
    # get-url <remote>`` prints the URL a repository fetches from -- or, with
    # ``push=True``, the one it pushes to (``--push``) -- for example::
    #
    #     "git@github.com:acme/app.git"
    #
    # ``remote`` defaults to ``origin``. A missing repository directory (the
    # ``! test -d`` guard), an unknown remote (``git remote get-url`` exits 2
    # with ``error: No such remote``, swallowed by ``2>/dev/null``) and any
    # other failure all read as ``None``, so an operation can compare the
    # answer against the URL it expects and re-point a migrated remote instead
    # of pulling from the wrong one. The repo path and the remote name are
    # ``shlex``-quoted, like every sibling fact.

    @classmethod
    def command(cls, repo: str, remote: str = "origin", push: bool = False) -> str:
        """Shell printing the remote's URL, guarded on the directory.

        ``--push`` selects the push URL; ``2>/dev/null`` swallows the ``error: No such remote`` an unknown remote
          writes, leaving ``process`` to report ``None``.
        """
        quoted = shlex.quote(repo)
        flag = " --push" if push else ""
        return (
            f"! test -d {quoted} || (cd {quoted} && "
            f"git remote get-url{flag} {shlex.quote(remote)} 2>/dev/null)"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Parse ``git remote get-url`` output into the URL string, or None.

        The first non-blank line, stripped, is the URL; empty output -- an unknown remote
          or a missing repository -- reads as ``None``.
        """
        for line in output:
            token = line.strip()
            if not token:
                continue
            return token
        return None

    @classmethod
    async def process(
        cls, host: Host, repo: str, remote: str = "origin", push: bool = False
    ) -> str | None:
        kind = "push" if push else "fetch"
        urls = getattr(host, "git_remote_urls", None)
        if urls is not None:
            # SimulatedHost seam: repo path -> remote name -> "fetch"/"push"
            # -> URL. str is immutable, so no copy is needed; an unknown
            # repo, remote or kind reads as None, like the swallowed
            # `git remote get-url` failure.
            return urls.get(repo, {}).get(remote, {}).get(kind)
        # Real transport: `git remote get-url` over asyncssh.
        stdout = await host.run_shell(cls.command(repo, remote, push))
        return cls.parse(stdout.splitlines())


class GitSshKeyConfigured:
    """Whether ``ssh -T`` authenticates the user to a git remote host.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `remote_host` | `str` | Host name of the git remote to test SSH authentication against. | <em>required</em> |
    | `user` | `str` | SSH user name used to connect to `remote_host`. | `'git'` |
    | `timeout` | `int` | SSH connection timeout in seconds (`ConnectTimeout`). | `10` |

    **Commands:**

    ```bash
    ssh -T -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=<timeout> <user>@<remote_host> >/dev/null 2>&1; rc=$?; test "$rc" -eq 127 && exit 127; test "$rc" -ne 255 && echo authenticated || echo unauthenticated
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        This is the one fact here that is *not* repository-scoped: it probes the login user's SSH configuration
          against a remote host before a clone or pull depends on it. ``ssh -T <user>@<host>`` attempts a
          non-interactive authentication; the probe normalizes ssh's exit status
          in-shell because a *successful* git handshake still exits non-zero (GitHub
          answers ``1`` -- it grants no shell -- while printing its welcome banner on
          stderr), and only ``255`` means the connection or the authentication itself
          failed::
        True
        The answer is ``True`` when the probe prints ``authenticated`` (any exit status but
          ``255``) and ``False`` when it prints ``unauthenticated`` (``255``: unreachable host,
          refused key, no agent). ``BatchMode=yes`` forbids password prompts so the fact never
          blocks, and ``StrictHostKeyChecking=accept-new`` records an unseen host key instead of failing on it. A
          missing ``ssh`` exits ``127``, which the probe re-raises so ``run_shell`` reports
          ``CommandNotFoundError`` rather than a false ``False``. The ``user``@``remote_host`` target is
          ``shlex``-quoted.

        Transport uses ``run_shell`` transport.
    """

    # A reemote-original fact (there is no counterpart), and the one fact
    # here that is *not* repository-scoped: it probes the login user's SSH
    # configuration against a remote host before a clone or pull depends on it.
    # ``ssh -T <user>@<host>`` attempts a non-interactive authentication; the
    # probe normalizes ssh's exit status in-shell because a *successful* git
    # handshake still exits non-zero (GitHub answers ``1`` -- it grants no
    # shell -- while printing its welcome banner on stderr), and only ``255``
    # means the connection or the authentication itself failed::
    #
    #     True
    #
    # The answer is ``True`` when the probe prints ``authenticated`` (any exit
    # status but ``255``) and ``False`` when it prints ``unauthenticated``
    # (``255``: unreachable host, refused key, no agent). ``BatchMode=yes``
    # forbids password prompts so the fact never blocks, and
    # ``StrictHostKeyChecking=accept-new`` records an unseen host key instead of
    # failing on it. A missing ``ssh`` exits ``127``, which the probe re-raises
    # so ``run_shell`` reports ``CommandNotFoundError`` rather than a false
    # ``False``. The ``user``@``remote_host`` target is ``shlex``-quoted.

    @classmethod
    def command(cls, remote_host: str, user: str = "git", timeout: int = 10) -> str:
        """Shell printing ``authenticated``/``unauthenticated`` for the host.

        ``ssh -T`` runs in batch mode with a connect timeout; its exit status is captured
          (``rc``) and mapped -- ``127`` propagates a missing ssh, ``255`` is the only
          failure, anything else reads as authenticated.
        """
        target = shlex.quote(f"{user}@{remote_host}")
        return (
            f"ssh -T -o BatchMode=yes -o StrictHostKeyChecking=accept-new "
            f"-o ConnectTimeout={int(timeout)} {target} >/dev/null 2>&1; "
            'rc=$?; test "$rc" -eq 127 && exit 127; '
            'test "$rc" -ne 255 && echo authenticated || echo unauthenticated'
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Parse the ``authenticated``/``unauthenticated`` token into a bool.

        ``True`` only when the first non-blank line is ``authenticated``; anything else -- including
          no output -- reads as ``False``.
        """
        for line in output:
            token = line.strip()
            if not token:
                continue
            return token == "authenticated"
        return False

    @classmethod
    async def process(
        cls, host: Host, remote_host: str, user: str = "git", timeout: int = 10
    ) -> bool:
        target = f"{user}@{remote_host}"
        authenticated = getattr(host, "git_ssh_authenticated", None)
        if authenticated is not None:
            # SimulatedHost seam: the set of "user@host" targets whose SSH
            # authentication succeeds. Membership is the answer; an absent
            # target reads as False, like the probe printing unauthenticated.
            return target in authenticated
        # Real transport: the `ssh -T` probe over asyncssh.
        stdout = await host.run_shell(cls.command(remote_host, user, timeout))
        return cls.parse(stdout.splitlines())


class GitStatusSummary(TypedDict):
    """``GitStatusSummary`` response fields.

    Returned by [`GitStatus`][reemote.modules.git.git.GitStatus].

    Attributes:
        dirty (bool): ``True`` when any of the three path lists is non-empty.
        staged (list[str]): Paths with an index (``git add``-ed) change.
        unstaged (list[str]): Paths with a work-tree change not yet staged. A path
            both staged and modified in the work tree appears in both lists.
        untracked (list[str]): Paths git does not track (the porcelain ``??``
            rows).

    Note: Implementation details
        The working-tree state [`GitStatus`][reemote.modules.git.git.GitStatus] reports for a repository.

        A TypedDict rather than a class instance, like ``AptSource``: the answer is an
          ordinary dict, so equality against a literal dict works and ``json.dumps`` serializes
          it directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The working-tree state ``GitStatus`` reports for a repository.
    #
    # A TypedDict rather than a class instance, like ``AptSource``: the answer
    # is an ordinary dict, so equality against a literal dict works and
    # ``json.dumps`` serializes it directly.

    dirty: bool
    staged: list[str]
    unstaged: list[str]
    untracked: list[str]


class GitStatus:
    """The working tree's staged, unstaged and untracked changes.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git status --porcelain)
    ```

    **Returns:**

    ::: reemote.modules.git.git.GitStatusSummary
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``git status --porcelain`` prints one row per
          changed path as two status columns (index, then work tree) plus the path, and
          ``??`` marks an untracked file; the rows are folded into a ``GitStatusSummary``, for
          example::
        {"dirty": True, "staged": [], "unstaged": ["app.py"], "untracked": []}
        A row whose index column is not a space is staged, one whose work-tree column
          is not a space is unstaged (a path can be both), and ``??`` is untracked;
          ``dirty`` is ``True`` when any list is non-empty. A rename row keeps its ``orig -> new``
          path verbatim. A missing repository directory short-circuits the ``! test -d`` guard
          to no output, which reads as a clean summary (``dirty=False``, empty lists), as does a
          repository with no changes -- so an operation can refuse to pull over a dirty
          tree. The repo path is ``shlex``-quoted, like every sibling fact.

        Transport uses ``run_shell`` transport.
    """

    # A reemote-original fact (there is no counterpart). ``git status
    # --porcelain`` prints one row per changed path as two status columns
    # (index, then work tree) plus the path, and ``??`` marks an untracked
    # file; the rows are folded into a ``GitStatusSummary``, for example::
    #
    #     {"dirty": True, "staged": [], "unstaged": ["app.py"], "untracked": []}
    #
    # A row whose index column is not a space is staged, one whose work-tree
    # column is not a space is unstaged (a path can be both), and ``??`` is
    # untracked; ``dirty`` is ``True`` when any list is non-empty. A rename row
    # keeps its ``orig -> new`` path verbatim. A missing repository directory
    # short-circuits the ``! test -d`` guard to no output, which reads as a
    # clean summary (``dirty=False``, empty lists), as does a repository with
    # no changes -- so an operation can refuse to pull over a dirty tree. The
    # repo path is ``shlex``-quoted, like every sibling fact.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell printing the porcelain working-tree status, guarded on the dir.

        """
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git status --porcelain)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> GitStatusSummary:
        """Parse ``git status --porcelain`` rows into a summary.

        Each row's first two columns are the index and work-tree status and its fourth
          column onward the path (``XY<space>PATH``): ``??`` is untracked, a non-space index column
          is staged, a non-space work-tree column is unstaged. Short or blank rows are
          skipped; empty output reads as a clean summary.
        """
        staged: list[str] = []
        unstaged: list[str] = []
        untracked: list[str] = []
        for line in output:
            if len(line) < 4 or not line.strip():
                continue
            index, worktree, path = line[0], line[1], line[3:]
            if index == "?" and worktree == "?":
                untracked.append(path)
                continue
            if index != " ":
                staged.append(path)
            if worktree != " ":
                unstaged.append(path)
        return {
            "dirty": bool(staged or unstaged or untracked),
            "staged": staged,
            "unstaged": unstaged,
            "untracked": untracked,
        }

    @classmethod
    async def process(cls, host: Host, repo: str) -> GitStatusSummary:
        statuses = getattr(host, "git_statuses", None)
        if statuses is not None:
            # SimulatedHost seam: repo path -> status summary. Copy the
            # summary and its three lists so callers never mutate the
            # simulated state; an unknown repo reads as a clean summary,
            # like the short-circuited directory guard.
            status = statuses.get(repo)
            if status is None:
                return {"dirty": False, "staged": [], "unstaged": [], "untracked": []}
            return {
                **status,
                "staged": list(status["staged"]),
                "unstaged": list(status["unstaged"]),
                "untracked": list(status["untracked"]),
            }
        # Real transport: `git status --porcelain` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitSubmoduleStatus(TypedDict):
    """``GitSubmoduleStatus`` response fields.

    Returned by [`GitSubmodule`][reemote.modules.git.git.GitSubmodule].

    Attributes:
        path (str): The submodule's path within the repository.
        sha (str): The commit the submodule is checked out at.
        state (str): One of ``synced``, ``uninitialized``, ``modified``, ``conflicted`` or ``unknown``.
        describe (str | None): The ``git describe`` detail git appends in parentheses, or
            ``None`` when the row carries none (an uninitialized submodule).

    Note: Implementation details
        One submodule row [`GitSubmodule`][reemote.modules.git.git.GitSubmodule] reports.

        A TypedDict rather than a class instance, like ``AptSource``: rows are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One submodule row ``GitSubmodule`` reports.
    #
    # A TypedDict rather than a class instance, like ``AptSource``: rows are
    # ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly.

    path: str
    sha: str
    state: str
    describe: str | None


class GitSubmodule:
    """The repository's submodules and their synchronization state.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git submodule status)
    ```

    **Returns:**

    ``list[GitSubmoduleStatus]``

    ::: reemote.modules.git.git.GitSubmoduleStatus
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``git submodule status`` prints one row per
          submodule as a leading state character, the recorded SHA, the path and -- for
          an initialized submodule -- a ``git describe`` detail in parentheses; the rows fold
          into a list of ``GitSubmoduleStatus`` dicts, for example::
        [{"path": "vendor/lib", "sha": "1a2b...", "state": "synced", "describe":
          "heads/main"}]
        The leading character maps through ``_SUBMODULE_STATES``: a space is ``synced`` (initialized,
          at the recorded commit), ``-`` is ``uninitialized``, ``+`` is ``modified`` (checked out
          elsewhere) and ``U`` is ``conflicted``; any other character reads as ``unknown``. A
          missing repository directory short-circuits the ``! test -d`` guard to no output,
          which reads as ``[]``, as does a repository with no submodules -- so an
          operation can run ``submodule update`` only when a row is out of sync. The repo path is
          ``shlex``-quoted, like every sibling fact.

        Transport uses ``run_shell`` transport.
    """

    # A reemote-original fact (there is no counterpart). ``git submodule
    # status`` prints one row per submodule as a leading state character, the
    # recorded SHA, the path and -- for an initialized submodule -- a
    # ``git describe`` detail in parentheses; the rows fold into a list of
    # ``GitSubmoduleStatus`` dicts, for example::
    #
    #     [{"path": "vendor/lib", "sha": "1a2b...", "state": "synced",
    #       "describe": "heads/main"}]
    #
    # The leading character maps through ``_SUBMODULE_STATES``: a space is
    # ``synced`` (initialized, at the recorded commit), ``-`` is
    # ``uninitialized``, ``+`` is ``modified`` (checked out elsewhere) and
    # ``U`` is ``conflicted``; any other character reads as ``unknown``. A
    # missing repository directory short-circuits the ``! test -d`` guard to no
    # output, which reads as ``[]``, as does a repository with no submodules --
    # so an operation can run ``submodule update`` only when a row is out of
    # sync. The repo path is ``shlex``-quoted, like every sibling fact.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell printing the submodule status rows, guarded on the directory.

        """
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git submodule status)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[GitSubmoduleStatus]:
        """Parse ``git submodule status`` rows into the submodule list.

        Each row is ``<state><sha> <path>[(<describe>)]``: the first character is the state prefix, the token after it
          up to the first space the SHA, and the remainder the path plus an optional
          trailing parenthesized describe (split on the *last* ``(``, so a path containing
          one is kept whole). Blank rows are skipped; empty output reads as ``[]``.
        """
        submodules: list[GitSubmoduleStatus] = []
        for line in output:
            if not line.strip():
                continue
            prefix, remainder = line[0], line[1:]
            sha, _, rest = remainder.partition(" ")
            path_part, sep, describe_part = rest.rpartition(" (")
            if sep and describe_part.endswith(")"):
                path, describe = path_part, describe_part[:-1]
            else:
                path, describe = rest, None
            submodules.append(
                {
                    "path": path,
                    "sha": sha,
                    "state": _SUBMODULE_STATES.get(prefix, "unknown"),
                    "describe": describe,
                }
            )
        return submodules

    @classmethod
    async def process(cls, host: Host, repo: str) -> list[GitSubmoduleStatus]:
        submodules = getattr(host, "git_submodules", None)
        if submodules is not None:
            # SimulatedHost seam: repo path -> submodule row list. Copy each
            # row so callers never mutate the simulated state; an unknown
            # repo reads as [], like the short-circuited directory guard.
            return [{**entry} for entry in submodules.get(repo, [])]
        # Real transport: `git submodule status` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitTagInfo(TypedDict):
    """``GitTagInfo`` response fields.

    Returned by [`GitTag`][reemote.modules.git.git.GitTag].

    Attributes:
        name (str): The tag name, for example ``v1.0.0``.

    Note: Implementation details
        One tag [`GitTag`][reemote.modules.git.git.GitTag] reports. Named with the Info suffix because the bare [`GitTag`][reemote.modules.git.git.GitTag]
          slot is the fact class (the ApkPackageInfo precedent).

        A TypedDict rather than a class instance, like ``AptSource``: entries are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One tag ``GitTag`` reports. Named with the Info suffix because the
    # bare ``GitTag`` slot is the fact class (the ApkPackageInfo precedent).
    #
    # A TypedDict rather than a class instance, like ``AptSource``: entries
    # are ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly.

    name: str


class GitTag:
    """The repository's tags, as ``GitTagInfo`` entries in ``git tag`` order.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git tag)
    ```

    **Returns:**

    ``list[GitTagInfo]``

    ::: reemote.modules.git.git.GitTagInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitTag`][reemote.modules.git.git.GitTag]: ``git tag`` lists one tag per line, sorted by name, and each line becomes
          one ``GitTagInfo`` entry, in listing order, for example::
        [{"name": "v1.0.0"}, {"name": "v1.0.1"}]
        The entry list is a deliberate shape deviation from the bare name list (the
          TypedDict-entry guideline). A missing repository directory short-circuits the
          ``! test -d <repo> ||`` guard to no output, which reads as ``[]``. The repo path is
          ``shlex``-quoted.

        Transport uses ``run_shell`` transport.
    """

    # ``git.GitTag``: ``git tag`` lists one tag per line,
    # sorted by name, and each line becomes one ``GitTagInfo`` entry, in
    # listing order, for example::
    #
    #     [{"name": "v1.0.0"}, {"name": "v1.0.1"}]
    #
    # The entry list is a deliberate shape deviation from the bare
    # name list (the TypedDict-entry guideline).
    # A missing repository directory short-circuits the
    # ``! test -d <repo> ||`` guard to no output, which reads as ``[]``.
    # The repo path is ``shlex``-quoted -- a deliberate deviation from
    # The baseline, which interpolates it raw.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell listing the repo's tags, guarded on the directory.

        """
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git tag)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[GitTagInfo]:
        """Parse ``git tag`` output into the tag entry list.

        Every line becomes one ``{"name": line}`` entry, in listing order (the output lines are
          returned unchanged); empty output reads as ``[]``.
        """
        return [{"name": line} for line in output]

    @classmethod
    async def process(cls, host: Host, repo: str) -> list[GitTagInfo]:
        tags = getattr(host, "git_tags", None)
        if tags is not None:
            # SimulatedHost seam: repo path -> tag entry list. Copy each
            # entry so callers never mutate the simulated state; an unknown
            # repo reads as [], like the short-circuited directory guard.
            return [{**entry} for entry in tags.get(repo, [])]
        # Real transport: `git tag` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


class GitTrackingBranch:
    """The upstream tracking branch of the checked-out branch, or None.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `repo` | `str` | Target-host path to the git repository. | <em>required</em> |

    **Commands:**

    ```bash
    ! test -d <repo> || (cd <repo> && git status --branch --porcelain)
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        [`git.GitTrackingBranch`][reemote.modules.git.git.GitTrackingBranch]: ``git status --branch --porcelain`` heads its output with ``## <branch>...<upstream>`` (plus an optional ``[ahead N, behind M]``
          detail) and the token after the ``...`` separator is the upstream, for
          example::
        "origin/master"
        A branch without an upstream (``## branch1``) carries no separator and reads as
          ``None`` -- the fixture -- as does a missing repository directory (the ``! test -d``
          guard short-circuits to no output). Only the first output line is searched,
          and the ``\\\\S+`` token stops at the first space, so the trailing status detail
          never reaches the match. The repo path is ``shlex``-quoted.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``_TRACKING_RE``,
          returning ``None`` when input is empty or unmatched.
    """

    # ``git.GitTrackingBranch``: ``git status --branch
    # --porcelain`` heads its output with ``## <branch>...<upstream>`` (plus
    # an optional ``[ahead N, behind M]`` detail) and the token after the
    # ``...`` separator is the upstream, for example::
    #
    #     "origin/master"
    #
    # A branch without an upstream (``## branch1``) carries no separator and
    # reads as ``None`` -- the fixture -- as does a missing repository
    # directory (the ``! test -d`` guard short-circuits to no output). Only
    # the first output line is searched, and the ``\\S+`` token stops at the
    # first space, so the trailing status detail never reaches the match.
    # The repo path is ``shlex``-quoted -- a deliberate deviation from
    # The baseline, which interpolates it raw.

    @classmethod
    def command(cls, repo: str) -> str:
        """Shell printing the porcelain branch header, guarded on the dir.

        """
        quoted = shlex.quote(repo)
        return f"! test -d {quoted} || (cd {quoted} && git status --branch --porcelain)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Parse the porcelain branch header into the upstream, or None.

        Only the first line is searched for the ``...<upstream>`` token (the ``re.search`` form); a line
          without the separator -- or no output at all -- reads as ``None``.
        """
        for line in output:
            match = _TRACKING_RE.search(line)
            return match.group(1) if match else None
        return None

    @classmethod
    async def process(cls, host: Host, repo: str) -> str | None:
        tracking = getattr(host, "git_tracking_branches", None)
        if tracking is not None:
            # SimulatedHost seam: repo path -> upstream branch. str is
            # immutable, so no copy is needed; an unknown repo reads as
            # None, like a branch without an upstream.
            return tracking.get(repo)
        # Real transport: `git status --branch --porcelain` over asyncssh.
        stdout = await host.run_shell(cls.command(repo))
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


class _DirectoryExists:
    """Whether a directory exists at the path (git-local [`files.Directory`][reemote.modules.files.files.Directory]).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the directory whose existence is checked. | <em>required</em> |

    A private, in-namespace stand-in for [`files.Directory`][reemote.modules.files.files.Directory]: [`git.worktree`][reemote.modules.git.git.worktree] must learn whether the
      worktree directory (and the source repository's ``.git``) exist, but the
      zero-cross-module-import invariant forbids reaching into the ``files`` namespace for
      its ``Directory`` fact -- the [`apt.sources_file`][reemote.modules.apt.apt.sources_file] pattern of an in-namespace fact instead of a
      cross-module import. Only the boolean existence matters here, not ``Directory``'s full
      metadata dict, so this reads the *same* ``directory_stats`` seam and answers ``True`` only for
      a real directory: a path that exists but is not a directory (``False`` in the seam),
      or is absent (no key), reads ``False``. On the real transport it runs ``test -d``,
      whose non-zero exit on a missing or non-directory path maps to ``False`` exactly
      like the seam.

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """

    @classmethod
    async def process(cls, host: Host, path: str) -> bool:
        stats = getattr(host, "directory_stats", None)
        if stats is not None:
            # SimulatedHost seam (shared with files.Directory): a path maps
            # to a metadata dict for a directory, False for an existing
            # non-directory, or is absent for a missing path.
            return isinstance(stats.get(path), dict)
        # Real transport: `test -d` over asyncssh (check is off in run_shell).
        stdout = await host.run_shell(f"test -d {shlex.quote(path)} && echo yes")
        return stdout.strip() == "yes"


@dataclass(frozen=True)
class GitWorktreeAddCommand(Command):
    """``cd <repo> && git worktree add ...``: register a new working tree.

    The create mutation [`git.worktree`][reemote.modules.git.git.worktree] yields. Mirrors the argument order exactly: ``-b <new_branch>``
      (or ``--detach`` when no new branch) comes first, then ``--force``, then the worktree path,
      then the optional ``commitish``. Every user-supplied operand is ``shlex``-quoted, a
      deliberate deviation from raw string interpolation -- plain paths quote to
      themselves, so normal values render unchanged while a path carrying shell
      metacharacters is read literally.

    Yielded by [`worktree`][reemote.modules.git.git.worktree] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``repo``, ``worktree``, ``new_branch``, ``detached``, ``force``, ``commitish``.
    """

    repo: str
    worktree: str
    new_branch: str | None = None
    detached: bool = False
    force: bool = False
    commitish: str | None = None

    def shell(self) -> str:
        parts = ["cd", shlex.quote(self.repo), "&&", "git", "worktree", "add"]
        if self.new_branch:
            parts.extend(["-b", shlex.quote(self.new_branch)])
        elif self.detached:
            parts.append("--detach")
        if self.force:
            parts.append("--force")
        parts.append(shlex.quote(self.worktree))
        if self.commitish:
            parts.append(shlex.quote(self.commitish))
        return " ".join(parts)


@dataclass(frozen=True)
class GitWorktreeRemoveCommand(Command):
    """``cd <worktree> && git worktree remove .``: unregister a working tree.

    The removal mutation [`git.worktree`][reemote.modules.git.git.worktree] yields for ``present=False``.

    Yielded by [`worktree`][reemote.modules.git.git.worktree] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``worktree``, ``force``.
    """

    worktree: str
    force: bool = False

    def shell(self) -> str:
        parts = [
            "cd",
            shlex.quote(self.worktree),
            "&&",
            "git",
            "worktree",
            "remove",
            ".",
        ]
        if self.force:
            parts.append("--force")
        return " ".join(parts)


@dataclass(frozen=True)
class GitPullCommand(Command):
    """``cd <worktree> && git pull``: update an existing working tree.

    The pull mutation [`git.worktree`][reemote.modules.git.git.worktree] yields for an existing tree linked to a tracking branch
      (or given an explicit ``from_remote_branch``). ``rebase`` inserts ``--rebase``; ``from_remote_branch`` -- a ``(remote, branch)``
      tuple. A pull driven by the tree's own tracking branch renders a bare ``git pull`` (the
      remote/branch are *not* appended).

    Yielded by [`worktree`][reemote.modules.git.git.worktree] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``worktree``, ``rebase``, ``from_remote_branch``.
    """

    worktree: str
    rebase: bool = False
    from_remote_branch: tuple[str, str] | None = None

    def shell(self) -> str:
        parts = ["cd", shlex.quote(self.worktree), "&&", "git", "pull"]
        if self.rebase:
            parts.append("--rebase")
        if self.from_remote_branch:
            remote, branch = self.from_remote_branch
            parts.extend([shlex.quote(remote), shlex.quote(branch)])
        return " ".join(parts)


async def worktree(
    ctx: OpContext,
    worktree: str,
    repo: str | None = None,
    detached: bool = False,
    new_branch: str | None = None,
    commitish: str | None = None,
    pull: bool = True,
    rebase: bool = False,
    from_remote_branch: tuple[str, str] | None = None,
    present: bool = True,
    assume_repo_exists: bool = False,
    force: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage git working trees.

    Args:
        ctx (OpContext): Execution context for the operation.
        worktree (str): The working-tree directory to manage.
        repo (str | None, optional): The main repository directory the worktree is
            added from (required when creating; unused when removing). Defaults to None.
        detached (bool, optional): Create the working tree with a detached ``HEAD``.
            Defaults to False.
        new_branch (str | None, optional): A local branch created together with the
            worktree. Defaults to None.
        commitish (str | None, optional): The commit/branch/tag the worktree is
            created from. Defaults to None.
        pull (bool, optional): Pull changes for an existing worktree linked to a
            remote branch. Defaults to True.
        rebase (bool, optional): When pulling, use ``--rebase``. Defaults to False.
        from_remote_branch (tuple[str, str] | None, optional): A ``(remote, branch)`` 2-tuple
            naming the remote branch to pull from. Defaults to None.
        present (bool, optional): Whether the working tree should exist. Defaults to
            True.
        assume_repo_exists (bool, optional): Skip the ``repo/.git`` validity check.
            Defaults to False.
        force (bool, optional): Pass ``--force`` when adding or removing the worktree.
            Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated worktree add/remove and pull commands.

    Descriptor types yielded on changes: ``GitWorktreeAddCommand``, ``GitWorktreeRemoveCommand``, ``GitPullCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, git

        # Add a worktree on a new branch of the main repository; elevate because
        # the add writes under the repository's .git
        # ->  cd /srv/app && git worktree add -b hotfix /srv/app-hotfix
        yield op(
            git.worktree,
            name="Add the hotfix worktree",
            worktree="/srv/app-hotfix",
            repo="/srv/app",
            new_branch="hotfix",
            pull=False,
            sudo=True,
        )

        # Add a detached worktree pinned to a tag, skipping the repo/.git check
        # ->  cd /srv/app && git worktree add --detach /srv/app-1.2.0 v1.2.0
        yield op(
            git.worktree,
            name="Add the release worktree",
            worktree="/srv/app-1.2.0",
            repo="/srv/app",
            detached=True,
            commitish="v1.2.0",
            assume_repo_exists=True,
            pull=False,
            sudo=True,
        )

        # Pull an existing worktree from an explicit remote branch (--rebase here)
        # ->  cd /srv/app-hotfix && git pull --rebase origin hotfix
        yield op(
            git.worktree,
            name="Update the hotfix worktree",
            worktree="/srv/app-hotfix",
            from_remote_branch=("origin", "hotfix"),
            rebase=True,
            sudo=True,
        )

        # Remove the worktree once the branch is merged
        # ->  cd /srv/app-hotfix && git worktree remove . --force
        yield op(
            git.worktree,
            name="Remove the hotfix worktree",
            worktree="/srv/app-hotfix",
            present=False,
            force=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_DirectoryExists``, [`GitTrackingBranch`][reemote.modules.git.git.GitTrackingBranch], [`GitLocalCommit`][reemote.modules.git.git.GitLocalCommit], [`GitRemoteBranchCommit`][reemote.modules.git.git.GitRemoteBranchCommit].
        Descriptors are constructed in code order (``GitWorktreeAddCommand`` then ``GitWorktreeRemoveCommand`` then ``GitPullCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # ``git.worktree``. The operation branches on the
    # worktree's existence (read through the git-local ``_DirectoryExists``
    # fact), so it is idempotent across the three directions:
    #
    # * Create (``present`` and the directory is absent): validates the
    #   source repository -- ``repo`` must be given (``ValueError``) and,
    #   unless ``assume_repo_exists``, ``repo/.git`` must be a directory
    #   (``OperationError``, the established message) -- then yields one
    #   ``GitWorktreeAddCommand``.
    # * Remove (``present=False`` and the directory exists): yields one
    #   ``GitWorktreeRemoveCommand``.
    # * Pull (``present`` and the directory exists): when ``pull`` is set and
    #   the tree is linked to a tracking branch (``GitTrackingBranch``) or an
    #   explicit ``from_remote_branch`` is given, it short-circuits the pull
    #   when the tree's ``GitLocalCommit`` already equals the remote tip
    #   (``GitRemoteBranchCommit``) -- the ``skip_pull`` short-circuit -- otherwise it
    #   yields one ``GitPullCommand``. With ``pull=False``, no tracking branch
    #   and no ``from_remote_branch``, it is a no-op.
    # * Absent and ``present=False`` is a no-op.
    #
    # Creating or removing a worktree writes under the repository's ``.git``,
    # which is often root-owned, so flag the request ``sudo=True`` when the
    # login user cannot write there.
    #
    # Deliberate deviations: the ``user``/``group`` options (and
    # the up-to-four ``chown`` commands they emit for the worktree, its
    # ``.git/worktrees`` metadata and the new branch's refs/logs) are dropped
    # -- reemote has no ``chown`` primitive and routes ownership through the
    # inventory ``privilege`` plus the ``sudo``/``su`` meta-parameters, not a
    # per-operation ``chown``. The ``repo is None`` check runs *before* the
    # ``repo/.git`` probe (the baseline joins ``None`` with ``.git`` first and would
    # crash), and argument-shape errors raise ``ValueError`` (reemote's
    # argument-validation idiom) while the invalid-repository state error
    # keeps the ``OperationError``. Because reemote operations are
    # phase-unaware, those errors surface in *both* the prepare and apply
    # phases. ``**kwargs`` absorbs any further global arguments (``op()`` already
    # strips ``name``/``sudo``/``su``).
    reasons: list[str] = []
    exists = await ctx.facts.get(_DirectoryExists, worktree)

    if present and not exists:
        # Create the worktree from the source repository.
        if repo is None:
            raise ValueError("repo must be specified when creating a worktree")
        if not assume_repo_exists:
            repo_git = posixpath.join(repo, ".git")
            if not await ctx.facts.get(_DirectoryExists, repo_git):
                raise OperationError(
                    f"The following folder is not a valid GIT repository : {repo}"
                )
        ctx.changed = True
        reasons.append(f"worktree {worktree} missing, will add")
        yield GitWorktreeAddCommand(
            repo=repo,
            worktree=worktree,
            new_branch=new_branch,
            detached=detached,
            force=force,
            commitish=commitish,
        )
    elif exists and not present:
        # Remove the existing worktree.
        ctx.changed = True
        reasons.append(f"worktree {worktree} present, will remove")
        yield GitWorktreeRemoveCommand(worktree=worktree, force=force)
    elif exists and present:
        # The worktree exists and is wanted: pull/rebase it.
        if not pull:
            reasons.append("pull is disabled")
        else:
            tracking = await ctx.facts.get(GitTrackingBranch, worktree)
            if not tracking and not from_remote_branch:
                reasons.append(
                    f"worktree {worktree} is not linked to a tracking branch"
                )
            else:
                if from_remote_branch is not None and len(from_remote_branch) != 2:
                    raise ValueError(
                        "The remote branch must be a 2-tuple (remote, branch) "
                        'such as ("origin", "master")'
                    )
                remote_name: str | None = None
                remote_branch: str | None = None
                if from_remote_branch:
                    remote_name, remote_branch = from_remote_branch
                elif tracking and "/" in tracking:
                    remote_name, remote_branch = tracking.split("/", 1)

                skip_pull = False
                if remote_name and remote_branch:
                    local_commit = await ctx.facts.get(GitLocalCommit, worktree)
                    remote_commit = await ctx.facts.get(
                        GitRemoteBranchCommit, worktree, remote_name, remote_branch
                    )
                    if (
                        local_commit
                        and remote_commit
                        and local_commit == remote_commit
                    ):
                        skip_pull = True

                if skip_pull:
                    reasons.append(f"worktree {worktree} is already up to date")
                else:
                    ctx.changed = True
                    reasons.append(f"worktree {worktree} will be pulled")
                    yield GitPullCommand(
                        worktree=worktree,
                        rebase=rebase,
                        from_remote_branch=from_remote_branch,
                    )
    else:
        # Absent and not wanted: nothing to do.
        reasons.append(f"worktree {worktree} already absent")

    ctx.reason = "; ".join(reasons)


@dataclass(frozen=True)
class GitConfigCommand(Command):
    """``git config [--add] <key> <value>``: set or add a config item.

    The mutation [`git.config`][reemote.modules.git.git.config] yields. Mirrors the argument shape: the scope selector comes
      first -- ``git config --global`` (or ``--system``) for a repo-less login-user config, or ``cd <repo> && git config --local`` for a
      repository -- then ``--add`` for a multi-valued key, then the key and the value.
      reemote quotes both through ``shlex``, so a value carrying shell metacharacters is
      read literally rather than double-quote-expanded; plain values quote to
      themselves, so ordinary keys and values render unchanged.

    Yielded by [`config`][reemote.modules.git.git.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``key``, ``value``, ``multi_value``, ``repo``, ``system``.
    """

    key: str
    value: str
    multi_value: bool = False
    repo: str | None = None
    system: bool = False

    def shell(self) -> str:
        if self.repo is None:
            level = "--system" if self.system else "--global"
            parts = ["git", "config", level]
        else:
            parts = [
                "cd",
                shlex.quote(self.repo),
                "&&",
                "git",
                "config",
                "--local",
            ]
        if self.multi_value:
            parts.append("--add")
        parts.extend([shlex.quote(self.key), shlex.quote(self.value)])
        return " ".join(parts)


async def config(
    ctx: OpContext,
    key: str,
    value: str,
    multi_value: bool = False,
    repo: str | None = None,
    system: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage git config at repository, user or system level.

    Args:
        ctx (OpContext): Execution context for the operation.
        key (str): The config key to ensure.
        value (str): The value this key should have.
        multi_value (bool, optional): Add the value (``--add``) rather than set it,
            for keys that carry several values. Defaults to False.
        repo (str | None, optional): Edit this repository's ``--local`` config; defaults
            to the login user's ``--global`` config when unset. Defaults to None.
        system (bool, optional): With no ``repo``, work at ``--system`` level instead of
            ``--global``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The config-set command, when the value differs.

    Descriptor types yielded on changes: ``GitConfigCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, git

        # Set a key in the login user's global config
        # ->  git config --global user.name 'Kim Jarvis'
        yield op(
            git.config,
            name="Set the global user name",
            key="user.name",
            value="Kim Jarvis",
        )

        # Add a value to a multi-valued key instead of replacing its list (--add)
        yield op(
            git.config,
            name="Trust the deploy directory",
            key="safe.directory",
            value="/srv/app",
            multi_value=True,
        )

        # Write a repository's --local config; elevate when the checkout is not
        # owned by the login user
        # ->  cd /srv/app && git config --local core.autocrlf input
        yield op(
            git.config,
            name="Normalise line endings in the app repo",
            key="core.autocrlf",
            value="input",
            repo="/srv/app",
            sudo=True,
        )

        # Work at --system level instead of --global (needs root)
        yield op(
            git.config,
            name="Set the system-wide editor",
            key="core.editor",
            value="vim",
            system=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`GitConfig`][reemote.modules.git.git.GitConfig], ``_DirectoryExists``.
        Descriptors are constructed in code order (``GitConfigCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``git.config``. Idempotence follows the baseline: a
    # single-valued key is written only when its current value list is not
    # exactly ``[value]``; a ``multi_value`` key is written only when ``value``
    # is absent from the current list. Otherwise the operation is a no-op
    # carrying the ``git config <key> is set to <value>`` reason. Keys compare
    # through ``_normalize_config_key`` on both the stored entries and the
    # requested key, so a mixed-case key matches the canonical spelling git
    # stores while a subsection's case stays significant.
    #
    # For a ``repo`` scope the baseline reads the existing config only when
    # ``repo/.git`` is a directory (its ``files.Directory`` gate), so reemote
    # probes the git-local ``_DirectoryExists`` fact first and reads
    # ``GitConfig`` only behind that gate; when the repository directory is
    # absent the existing config reads as ``[]`` and the write still runs,
    # exactly as the baseline does. A repo-less scope reads ``GitConfig`` directly,
    # where ``system`` selects the ``--system`` level over the ``--global``
    # default.
    #
    # Setting a repository's ``--local`` config or the ``--system`` config
    # often needs root or the repository owner, so flag the request
    # ``sudo=True`` when the login user cannot write there.
    #
    # Deliberate deviation: the value is ``shlex``-quoted rather
    # than wrapped in literal double quotes (see ``GitConfigCommand``), so a
    # value carrying shell metacharacters is read literally. ``**kwargs``
    # absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    #
    # Deliberately NOT spool-and-install: the payload is a CLI invocation, not
    # the file's text -- ``git config`` owns the config file and also resolves
    # which file a scope names (``~/.gitconfig`` or the XDG path for
    # ``--global``, a build-dependent path for ``--system``, the gitdir's
    # ``config`` for ``--local``), parses git's INI subsections and
    # ``include``/``includeIf`` directives, merges multi-valued keys and
    # writes through a lockfile, none of which a hand-rolled content
    # transform can reproduce. The spool family is for whole-content edits
    # of a protected file (``apt.repo`` is that shape); a tool-owned
    # mutation stays in place, like ``apt.ppa``.
    existing_items: list[GitConfigItem] = []
    if not repo:
        existing_items = await ctx.facts.get(GitConfig, system=system)
    elif await ctx.facts.get(_DirectoryExists, posixpath.join(repo, ".git")):
        existing_items = await ctx.facts.get(GitConfig, repo=repo)
    existing_config = {
        _normalize_config_key(item["key"]): item["values"]
        for item in existing_items
    }
    normalized_key = _normalize_config_key(key)

    if not multi_value and existing_config.get(normalized_key) != [value]:
        ctx.changed = True
        ctx.reason = f"git config {key} will be set to {value}"
        yield GitConfigCommand(
            key=key, value=value, multi_value=False, repo=repo, system=system
        )
    elif multi_value and value not in existing_config.get(normalized_key, []):
        ctx.changed = True
        ctx.reason = f"git config {key} will add {value}"
        yield GitConfigCommand(
            key=key, value=value, multi_value=True, repo=repo, system=system
        )
    else:
        ctx.reason = f"git config {key} is set to {value}"


@dataclass(frozen=True)
class GitCloneCommand(Command):
    """``git clone <src> [--depth N] [--branch B] <dest>``: clone a fresh repo.

    The create mutation [`git.repo`][reemote.modules.git.git.repo] yields when ``dest`` is not yet a repository. Mirrors
      the argument order (``--depth`` before ``--branch`` before the destination). Every
      user-supplied operand is ``shlex``-quoted, a deliberate deviation from raw string
      interpolation -- plain URLs and paths quote to themselves, so normal values render unchanged while one carrying shell metacharacters is read literally.

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``src``, ``dest``, ``branch``, ``depth``.
    """

    src: str
    dest: str
    branch: str | None = None
    depth: int | None = None

    def shell(self) -> str:
        parts = ["git", "clone", shlex.quote(self.src)]
        if self.depth is not None:
            parts.extend(["--depth", str(self.depth)])
        if self.branch:
            parts.extend(["--branch", shlex.quote(self.branch)])
        parts.append(shlex.quote(self.dest))
        return " ".join(parts)


@dataclass(frozen=True)
class GitRemoteSetUrlCommand(Command):
    """``cd <dest> && git remote set-url origin <url>``: re-point a clone.

    The reconciliation mutation [`git.repo`][reemote.modules.git.git.repo] yields when an existing repository's ``origin``
      fetch URL -- read through [`GitConfig`][reemote.modules.git.git.GitConfig]'s ``remote.origin.url`` key, the GH #1763 check -- is present
      but differs from the requested ``src``, so a later fetch/checkout/pull operates
      against the new source instead of silently continuing to track the old one. Only
      the ``origin`` remote is ever re-pointed.

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``url``.
    """

    dest: str
    url: str

    def shell(self) -> str:
        return " ".join(
            [
                "cd",
                shlex.quote(self.dest),
                "&&",
                "git",
                "remote",
                "set-url",
                "origin",
                shlex.quote(self.url),
            ]
        )


@dataclass(frozen=True)
class GitFetchCommand(Command):
    """``cd <dest> && git fetch [--depth N] [--tags] [--force]``: fetch refs.

    The fetch mutation [`git.repo`][reemote.modules.git.git.repo] yields before a branch checkout, so the target branch
      or tag is present locally before ``GitCheckoutCommand`` tries to check it out. Mirrors the
      argument order (``--depth`` first, then ``--tags`` when ``fetch_tags`` is set, then ``--force`` when
      ``force`` is set).

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``depth``, ``tags``, ``force``.
    """

    dest: str
    depth: int | None = None
    tags: bool = False
    force: bool = False

    def shell(self) -> str:
        parts = ["cd", shlex.quote(self.dest), "&&", "git", "fetch"]
        if self.depth is not None:
            parts.extend(["--depth", str(self.depth)])
        if self.tags:
            parts.append("--tags")
        if self.force:
            parts.append("--force")
        return " ".join(parts)


@dataclass(frozen=True)
class GitCheckoutCommand(Command):
    """``cd <dest> && git checkout <branch> [--force]``: switch the HEAD.

    The checkout mutation [`git.repo`][reemote.modules.git.git.repo] yields, either after a ``GitFetchCommand`` when the requested
      ``branch`` differs from the repository's current one, or on its own when ``branch``
      names a tag (the ``is_tag`` path, which checks the tag out detached). ``force`` appends
      ``--force``, mirroring the ``force`` flag list. The branch is ``shlex``-quoted, a
      deliberate deviation from raw string interpolation.

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``branch``, ``force``.
    """

    dest: str
    branch: str
    force: bool = False

    def shell(self) -> str:
        parts = [
            "cd",
            shlex.quote(self.dest),
            "&&",
            "git",
            "checkout",
            shlex.quote(self.branch),
        ]
        if self.force:
            parts.append("--force")
        return " ".join(parts)


@dataclass(frozen=True)
class GitRepoPullCommand(Command):
    """``cd <dest> && git pull [--depth N] [--rebase] [--force]``: update a clone.

    The pull mutation [`git.repo`][reemote.modules.git.git.repo] yields for an existing repository whose local branch tip
      does not already match the remote tip (the ``skip_pull`` short-circuit). Mirrors the
      argument order (``--depth`` first, then ``--rebase``, then ``--force``). Unlike the ``GitPullCommand``
      [`git.worktree`][reemote.modules.git.git.worktree] yields, a repository pull never names a remote or branch: git resolves the
      checked-out branch's own upstream, exactly as [`git.repo`][reemote.modules.git.git.repo] does.

    The ``branch`` field is *not* rendered into the shell. It carries the effective
      branch the operation compared (``branch or current_branch``) so the ``SimulatedHost`` seam knows which ``git_local_commits``
      row to fast-forward to the ``git_remote_commits`` tip, letting a repeat [`git.repo`][reemote.modules.git.git.repo] read local ==
      remote and short-circuit as a no-op.

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``branch``, ``depth``, ``rebase``, ``force``.
    """

    dest: str
    branch: str | None = None
    depth: int | None = None
    rebase: bool = False
    force: bool = False

    def shell(self) -> str:
        parts = ["cd", shlex.quote(self.dest), "&&", "git", "pull"]
        if self.depth is not None:
            parts.extend(["--depth", str(self.depth)])
        if self.rebase:
            parts.append("--rebase")
        if self.force:
            parts.append("--force")
        return " ".join(parts)


@dataclass(frozen=True)
class GitSubmoduleUpdateCommand(Command):
    """``cd <dest> && git submodule update --init [--recursive]``: sync submodules.

    The submodule mutation [`git.repo`][reemote.modules.git.git.repo] yields whenever ``update_submodules`` is set, independent of
      whether a clone/fetch/checkout/pull also ran. ``recursive`` appends ``--recursive``, mirroring
      ``recursive_submodules``. The command is stateless from the simulation's point of view (no git fact
      here reads submodule state), so ``recursive_submodules`` only ever matters when ``update_submodules`` is also
      set, just.

    Yielded by [`repo`][reemote.modules.git.git.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``recursive``.
    """

    dest: str
    recursive: bool = False

    def shell(self) -> str:
        parts = [
            "cd",
            shlex.quote(self.dest),
            "&&",
            "git",
            "submodule",
            "update",
            "--init",
        ]
        if self.recursive:
            parts.append("--recursive")
        return " ".join(parts)


async def repo(
    ctx: OpContext,
    src: str,
    dest: str,
    branch: str | None = None,
    pull: bool = True,
    rebase: bool = False,
    update_submodules: bool = False,
    recursive_submodules: bool = False,
    depth: int | None = None,
    *,
    fetch_tags: bool = False,
    force: bool = False,
    clone: bool = True,
    update: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Clone or update a git repository.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): The git source URL to clone from or keep ``origin`` pointed at.
        dest (str): The directory to clone into / update.
        branch (str | None, optional): The branch or tag to check out. Defaults to
            None.
        pull (bool, optional): Pull changes for an existing repository. Defaults to
            True.
        rebase (bool, optional): When pulling, use ``--rebase``. Defaults to False.
        update_submodules (bool, optional): Run ``git submodule update --init`` afterwards. Defaults to
            False.
        recursive_submodules (bool, optional): Add ``--recursive`` to that submodule update.
            Defaults to False.
        depth (int | None, optional): Truncate clone, fetch and pull history to N
            commits (``--depth N`` on each). Defaults to None.
        fetch_tags (bool, optional): Fetch all tags (``--tags``) before a branch
            checkout. Defaults to False.
        force (bool, optional): Pass ``--force`` to fetch, checkout and pull. Defaults
            to False.
        clone (bool, optional): Clone when ``dest`` is not a repository. When False,
            a missing repository raises ``OperationError`` instead. Defaults to True.
        update (bool, optional): Reconcile ``origin``, fetch and pull. When False,
            existing repositories are only checked out locally; the requested branch or
            tag must already be available. An explicitly requested submodule update
            still runs. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated clone, remote-update, fetch, checkout, pull and submodule-update
      commands.

    Descriptor types yielded on changes: ``GitCloneCommand``, ``GitSubmoduleUpdateCommand``, ``GitCheckoutCommand``, ``GitRemoteSetUrlCommand``, ``GitFetchCommand``,
      ``GitRepoPullCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, git

        # Clone when dest is not a repository yet, otherwise switch branch
        # and pull; elevate because cloning writes under a root-owned /srv
        # ->  git clone --branch main https://github.com/acme/app.git /srv/app
        yield op(
            git.repo,
            name="Deploy the app repository",
            src="https://github.com/acme/app.git",
            dest="/srv/app",
            branch="main",
            sudo=True,
        )

        # Shallow clone and never pull: an existing checkout is only reconciled
        # against src (--depth 1 lands on clone, fetch and pull alike)
        yield op(
            git.repo,
            name="Fast CI checkout",
            src="https://github.com/acme/app.git",
            dest="/srv/ci/app",
            branch="main",
            depth=1,
            pull=False,
        )

        # Update an existing clone with a rebase instead of a merge
        # ->  cd /srv/app && git pull --rebase
        yield op(
            git.repo,
            name="Update the app repository",
            src="https://github.com/acme/app.git",
            dest="/srv/app",
            branch="main",
            rebase=True,
            sudo=True,
        )

        # Require an existing checkout and switch only to an already-local ref
        # ->  cd /srv/app && git checkout release
        yield op(
            git.repo,
            name="Switch to the local release branch without fetching",
            src="https://github.com/acme/app.git",
            dest="/srv/app",
            branch="release",
            clone=False,
            update=False,
            sudo=True,
        )

        # Check a tag out detached and sync the submodules it pins
        # ->  cd /srv/app && git submodule update --init --recursive
        yield op(
            git.repo,
            name="Release 1.2.0 with submodules",
            src="https://github.com/acme/app.git",
            dest="/srv/app",
            branch="v1.2.0",
            fetch_tags=True,
            update_submodules=True,
            recursive_submodules=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_DirectoryExists``, [`GitBranch`][reemote.modules.git.git.GitBranch], [`GitTag`][reemote.modules.git.git.GitTag], [`GitConfig`][reemote.modules.git.git.GitConfig],
          [`GitLocalCommit`][reemote.modules.git.git.GitLocalCommit], [`GitRemoteBranchCommit`][reemote.modules.git.git.GitRemoteBranchCommit].
        Descriptors are constructed in code order (``GitCloneCommand`` then ``GitSubmoduleUpdateCommand`` then ``GitCheckoutCommand``
          then ``GitRemoteSetUrlCommand`` then ``GitFetchCommand`` then ``GitRepoPullCommand``) and their ``shell()``/``transfer()`` methods
          render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``git.repo``. The operation branches on whether
    # ``dest/.git`` is a directory (read through the git-local
    # ``_DirectoryExists`` fact), so it is idempotent in both directions:
    #
    # * Clone (not a repository yet): with ``clone=True`` (the default),
    #   yields one ``GitCloneCommand`` carrying ``branch`` (``--branch``) and
    #   ``depth`` (``--depth``). With ``clone=False``, raises ``OperationError``.
    # * Update (already a repository): with ``update=True`` (the default),
    #   reconciles ``origin`` against ``src``
    #   -- reading ``GitConfig``'s ``remote.origin.url``, the GH #1763
    #   check -- and yields one ``GitRemoteSetUrlCommand`` only when that URL
    #   exists and differs from ``src``; then, when ``branch`` is given and
    #   differs from ``GitBranch``, yields one ``GitFetchCommand`` (carrying
    #   ``depth``/``fetch_tags``/``force``) and one ``GitCheckoutCommand``
    #   (carrying ``force``); the preceding fetch runs only when ``update=True``.
    #   Then, when ``branch`` names a tag (found in ``GitTag``), yields a second
    #   ``GitCheckoutCommand`` detached onto it and marks the repository a tag
    #   checkout; finally, when ``update`` and ``pull`` are set and it is not a
    #   tag checkout, it compares ``GitLocalCommit``
    #   against ``GitRemoteBranchCommit`` for the effective branch (the
    #   ``skip_pull``) and yields one ``GitRepoPullCommand`` (carrying
    #   ``depth``/``rebase``/``force``) only when the two differ or cannot be
    #   resolved. ``origin`` never resets the comparison when the remote URL
    #   just changed -- the baseline skips ``skip_pull`` in that case, since the
    #   cached remote tip was gathered against the old origin.
    #
    # With ``update=False``, origin reconciliation, fetch, remote-tip lookup and
    # pull are all suppressed, but local branch/tag checkout still runs. A ref
    # that is not already local therefore fails at ``git checkout`` rather than
    # being fetched. ``update_submodules`` is independent of all of the above and
    # always yields its ``GitSubmoduleUpdateCommand`` when set.
    #
    # Cloning, fetching, checking out, pulling and updating submodules all
    # write under ``dest``, which is often root- or another-user-owned, so
    # flag the request ``sudo=True`` when the login user cannot write there.
    #
    # Deliberate deviations: the ``user``/``group`` options (and
    # the final ``chown -R`` command plus its ``safe.directory``
    # git-config prefix, which it only ever applies when ``user``/``group``
    # are set) are dropped -- reemote has no ``chown`` primitive and routes
    # ownership through the inventory ``privilege`` plus the ``sudo``/``su``
    # meta-parameters, the same decision already recorded for
    # ``git.worktree``. The ``ssh_keyscan`` option (a host-key helper
    # that reads the ``Home``/``FindInFile``
    # facts and yields ``ssh-keyscan``/``ssh-keygen -R`` commands against
    # ``~/.ssh/known_hosts``) is also dropped -- reemote has no ``ssh``
    # namespace or known_hosts primitive. The initial
    # ensure-directory step is dropped too
    # (no such operation exists to reuse), which is why ``GitCloneCommand``
    # names ``dest`` itself instead of cloning into ``.`` from inside a
    # pre-created directory. The operation fixtures still render
    # identically for every other command. Because reemote operations are
    # phase-unaware, an invalid ``branch``/``src`` combination is not
    # pre-validated -- git itself reports the failure when the command runs.
    # ``**kwargs`` absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    reasons: list[str] = []
    git_dir = posixpath.join(dest, ".git")
    is_repo = await ctx.facts.get(_DirectoryExists, git_dir)

    if not is_repo:
        if not clone:
            raise OperationError(f"Repository {dest} does not exist and clone=False")
        ctx.changed = True
        reasons.append(f"{dest} is not a repository, will clone from {src}")
        yield GitCloneCommand(src=src, dest=dest, branch=branch, depth=depth)
    else:
        remote_changed = False
        if update:
            existing_config = await ctx.facts.get(GitConfig, repo=dest)
            config_values = {
                _normalize_config_key(item["key"]): item["values"]
                for item in existing_config
            }
            existing_remote = config_values.get("remote.origin.url")
            remote_changed = existing_remote is not None and existing_remote != [src]
            if remote_changed:
                ctx.changed = True
                reasons.append(f"origin url will be set to {src}")
                yield GitRemoteSetUrlCommand(dest=dest, url=src)
        else:
            reasons.append("updates are disabled")

        current_branch = await ctx.facts.get(GitBranch, dest)
        if branch is not None and current_branch != branch:
            ctx.changed = True
            reasons.append(f"on {current_branch or 'unknown branch'}, will switch to {branch}")
            if update:
                yield GitFetchCommand(dest=dest, depth=depth, tags=fetch_tags, force=force)
            yield GitCheckoutCommand(dest=dest, branch=branch, force=force)

        tags = await ctx.facts.get(GitTag, dest)
        is_tag = bool(branch) and any(tag["name"] == branch for tag in tags)
        if is_tag:
            ctx.changed = True
            reasons.append(f"{branch} is a tag, will check it out")
            yield GitCheckoutCommand(dest=dest, branch=branch, force=force)

        if update and pull and not is_tag:
            skip_pull = False
            effective_branch = branch or current_branch
            if not remote_changed and effective_branch:
                local_commit = await ctx.facts.get(GitLocalCommit, dest, effective_branch)
                remote_commit = await ctx.facts.get(
                    GitRemoteBranchCommit, dest, branch=effective_branch
                )
                if local_commit and remote_commit and local_commit == remote_commit:
                    skip_pull = True
            if skip_pull:
                reasons.append(f"git repository {dest} is already up to date")
            else:
                ctx.changed = True
                reasons.append(f"git repository {dest} will be pulled")
                yield GitRepoPullCommand(
                    dest=dest,
                    branch=effective_branch,
                    depth=depth,
                    rebase=rebase,
                    force=force,
                )

    if update_submodules:
        ctx.changed = True
        reasons.append(
            f"{dest} submodules will be updated recursively"
            if recursive_submodules
            else f"{dest} submodules will be updated"
        )
        yield GitSubmoduleUpdateCommand(dest=dest, recursive=recursive_submodules)

    ctx.reason = "; ".join(reasons)


__all__ = [
    "GitBranch",
    "GitCheckoutCommand",
    "GitCloneCommand",
    "GitConfig",
    "GitConfigCommand",
    "GitConfigItem",
    "GitFetchCommand",
    "GitHeadDetached",
    "GitIsRepo",
    "GitLocalCommit",
    "GitPullCommand",
    "GitRemoteBranchCommit",
    "GitRemoteSetUrlCommand",
    "GitRemoteUrl",
    "GitRepoPullCommand",
    "GitSshKeyConfigured",
    "GitStatus",
    "GitStatusSummary",
    "GitSubmodule",
    "GitSubmoduleStatus",
    "GitSubmoduleUpdateCommand",
    "GitTag",
    "GitTagInfo",
    "GitTrackingBranch",
    "GitWorktreeAddCommand",
    "GitWorktreeRemoveCommand",
    "config",
    "repo",
    "worktree",
]
