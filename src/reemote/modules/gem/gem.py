# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``gem`` module: facts and operations in one source.
#
# Fact side: ``GemPackages`` reports the installed RubyGems packages as
# ``GemPackageInfo`` entries (gem name plus one installed version), parsed
# from the ``name (versions)`` rows of ``gem list --local`` -- one entry per
# name/version pair, because gem keeps every installed version side by side.
# A ``default:`` annotation survives parsing as the entry's ``default`` flag.
# Like every fact it is phase-unaware: its ``process`` coroutine just
# gathers the raw value.
#
# Operation side: ``gem.packages`` installs, upgrades or removes gems -- bare
# names or ``<pkg>=<version>`` pins -- system-wide or into the invoking user's
# gem directory, through its ``GemInstallCommand``/``GemRemoveCommand``
# descriptors. ``GemUpdateCommand`` stays exported for compatibility, but the
# operation now upgrades by installing the newest exact remote version.
# Operations are async generators that
# receive an ``OpContext``, await facts, set ``ctx.changed``/``ctx.reason``,
# and yield command descriptors; they never touch the host directly.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, ClassVar, NotRequired, TypedDict

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import Host

# --- Shared helpers ----------------------------------------------------------


def _split_version(package: str) -> tuple[str, str | None]:
    """Split ``pkg=version`` into ``(name, version)``; version is None if absent.

    The spelling is reemote's one user-facing pin format, shared with
      ``apt``/``dnf``/``apk``/``npm`` (whose ``_split_version`` this is the copy of): split at the
      *last* ``=`` so a version string carrying ``=`` stays whole, and return both
      halves verbatim. Pure and testable.

    Args:
        package (str): The ``package`` parameter.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


def _gem_package_spec(package: str) -> str:
    """Translate a ``<pkg>=<version>`` request into gem's ``<pkg>:<version>``.

    An unpinned name is returned verbatim. Pure and testable.

    Args:
        package (str): The ``package`` parameter.
    """
    name, version = _split_version(package)
    return f"{name}:{version}" if version is not None else name


def _gem_split_spec(token: str) -> tuple[str, str | None]:
    """Split gem's ``<pkg>:<version>`` token into ``(name, version)``.

    The exact inverse of ``_gem_package_spec``, splitting at the *last* ``:``. A gem name never
      carries a colon (the character class RubyGems validates a name against excludes
      it), so the split is unambiguous. ``SimulatedHost``'s gem seam uses it to record which name
      and version a ``gem install`` token touches; the library's own comparison goes the other
      way, from the user-facing ``=`` pin.

    Args:
        token (str): The ``token`` parameter.
    """
    name, sep, version = token.rpartition(":")
    if not sep or not name:
        return token, None
    return name, version


def _gem_user_dir_command(gem_bin: str = "gem") -> str:
    """Resolve the invoking user's gem directory across RubyGems versions.

    Args:
        gem_bin (str, optional): The ``gem_bin`` parameter. Defaults to 'gem'.
    """
    binary = shlex.quote(gem_bin)
    sed = shlex.quote(_USER_DIR_SED)
    return (
        f'GEM_USER_DIR="$({binary} env user_gemhome 2>/dev/null)"; '
        f'[ -z "$GEM_USER_DIR" ] && '
        f'GEM_USER_DIR="$({binary} env | sed -n {sed})"; '
        "printf '%s\\n' \"$GEM_USER_DIR\""
    )


def _gem_home_command(gem_bin: str = "gem") -> str:
    """Resolve the store the gem commands mutate, configuration default first.

    Args:
        gem_bin (str, optional): The ``gem_bin`` parameter. Defaults to 'gem'.
    """
    binary = shlex.quote(gem_bin)
    sed = shlex.quote(_INSTALL_DIR_SED)
    return (
        f'GEM_HOME_DIR="$({binary} env | sed -n {sed})"; '
        f'[ -z "$GEM_HOME_DIR" ] && '
        f'GEM_HOME_DIR="$({binary} env home)"; '
        "printf '%s\\n' \"$GEM_HOME_DIR\""
    )


def _gem_privileged_shell(shell: str) -> str:
    """Self-wrap one compound gem shell so elevation covers the whole script.

    ``sudo`` and ``doas`` exec their command directly rather than through a shell, so an
      elevated read of a compound -- assignments and command substitutions alike --
      needs its own ``sh -c`` wrapper or only its first word would be elevated (the
      self-wrap rule).

    Args:
        shell (str): The ``shell`` parameter.
    """
    return f"sh -c {shlex.quote(shell)}"


def _gem_remote_options(
    repository: str | None, norc: bool, pre_release: bool
) -> list[str]:
    """Options shared by remote version queries and repository installs.

    Args:
        repository (str | None): The ``repository`` parameter.
        norc (bool): The ``norc`` parameter.
        pre_release (bool): The ``pre_release`` parameter.
    """
    parts = ["--norc"] if norc else []
    if repository is not None:
        parts += ["--source", shlex.quote(repository)]
    if pre_release:
        parts.append("--prerelease")
    return parts


# The glob metacharacters a pinned version may carry (``rake=13.*``, the
# wildcard reemote's one user-facing pin spelling accepts, exactly as the
# ``apt``/``dnf``/``pip`` pins do). None of them can appear in a version
# ``gem list`` printed (digits, letters and the ``.``/``-``/``_``
# punctuation), so a pin containing one is a pattern, never a literal version
# to compare (the ``apt.packages`` helpers for #41, ``dnf.packages``' for #80
# and ``pip.packages``/``apk.packages``' for #81, mirrored here for issue #81's
# deferred language-manager follow-up).
_VERSION_GLOB_CHARS = "*?["


def _is_version_glob(pin: str) -> bool:
    """Whether a pinned version is a glob pattern (``13.*``) rather than a literal
      version.

    Bracket classes count as glob too, so ``13.[0-9]`` is read as the pattern it spells; a
      version gem printed carries none of the three characters.

    Args:
        pin (str): The ``pin`` parameter.
    """
    return any(char in pin for char in _VERSION_GLOB_CHARS)


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether one installed ``version`` satisfies a pinned ``pin``.

    A literal pin must appear verbatim (gem's original exact-match rule, the [`apt.packages`][reemote.modules.apt.apt.packages]
      one before); a glob pin is matched with ``fnmatch.fnmatchcase``, so ``13.*`` is satisfied by
      ``13.0.6``. Case-sensitive on purpose, since RubyGems names and versions are. The
      wildcard is reemote's convention only -- gem resolves the (quoted) ``<pkg>:13.*`` token
      itself -- so the gate just has to be *sufficiently* conservative, matching [`pip.packages`][reemote.modules.pip.pip.packages].

    Args:
        pin (str): The ``pin`` parameter.
        version (str): The ``version`` parameter.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a gem's installed ``versions`` satisfies a ``pin``.

    The presence test [`gem.packages`][reemote.modules.gem.gem.packages] runs against the versions [`GemPackages`][reemote.modules.gem.gem.GemPackages] reports for a name: an
      installed version satisfying a wildcard pin makes the request present, which is
      what lets ``rake=13.*`` converge on the second pass instead of reinstalling every run (,
      mirroring [`apt.packages`][reemote.modules.apt.apt.packages] #41, [`dnf.packages`][reemote.modules.dnf.dnf.packages] #80 and [`pip.packages`][reemote.modules.pip.pip.packages] #81).

    Args:
        pin (str): The ``pin`` parameter.
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


def _gem_env(gem_home: str | None, gem_path: str | None) -> str:
    """The ``VAR=value`` assignments to place in front of a ``gem`` call.

    ``gem_home`` renders as ``GEM_HOME`` (the tree an install writes into and a listing reads)
      and ``gem_path`` as ``GEM_PATH`` (the lookup path) -- the two environment variables the
      ``gem`` CLI itself reads, which is how a non-default Ruby installation (rbenv,
      rvm, a relocated prefix) is addressed, the ``NPM_CONFIG_PREFIX`` rendering npm uses. Each value
      is ``shlex``-quoted, so a path carrying a metacharacter cannot break out of the
      assignment. Returns the empty string when neither is requested, so callers can
      concatenate it unconditionally. Because an assignment only covers the command it
      precedes, this fragment must sit directly before the gem executable.

    Args:
        gem_home (str | None): The ``gem_home`` parameter.
        gem_path (str | None): The ``gem_path`` parameter.
    """
    parts = []
    if gem_home:
        parts.append(f"GEM_HOME={shlex.quote(gem_home)}")
    if gem_path:
        parts.append(f"GEM_PATH={shlex.quote(gem_path)}")
    return "".join(f"{part} " for part in parts)


def _scope_key(
    user_install: bool = False,
    gem_home: str | None = None,
    gem_path: str | None = None,
) -> str:
    """Key one gem store in the simulated package state.

    gem keeps a separate tree per scope: the system ``GEM_HOME``, the invoking user's
      ``Gem.user_dir`` (what ``--user-install`` selects), and any tree an explicit ``GEM_HOME``/``GEM_PATH`` override
      relocates to. The key names the scope the fact reports and the commands mutate, so
      a simulated host can hold several independent trees and the fact seam, the
      mutators and [`gem.packages`][reemote.modules.gem.gem.packages] all agree on which one a request touches. An explicit
      override wins over the user scope -- the operation refuses the combination anyway,
      but the fact's own command renders the same precedence. Pure and testable.

    Args:
        user_install (bool, optional): The ``user_install`` parameter. Defaults to False.
        gem_home (str | None, optional): The ``gem_home`` parameter. Defaults to None.
        gem_path (str | None, optional): The ``gem_path`` parameter. Defaults to None.
    """
    if gem_home is not None:
        return f"gem_home={gem_home}"
    if gem_path is not None:
        return f"gem_path={gem_path}"
    return "user-install" if user_install else "system"


#: The ``sed`` program that reads the user gem directory out of a plain
#: ``gem env`` listing: everything up to and including the ``USER INSTALLATION
#: DIRECTORY`` label's colon and its blanks is stripped, so the remainder is
#: the path whole -- a path carrying a space survives, unlike a last-field
#: split. Used by ``GemPackages.command`` as the fallback for a RubyGems that
#: has no ``gem env user_gemhome`` verb (before 3.3), where the label is the
#: only portable read of the tree ``--user-install`` writes.
_USER_DIR_SED = r"s/^[^:]*USER INSTALLATION DIRECTORY:[[:space:]]*//p"


#: The ``sed`` program that reads gem's configured installation directory out
#: of a plain ``gem env`` listing. The GEM CONFIGURATION section's
#: ``"gem" => "..."`` line carries RubyGems' *default options*, and an
#: ``--install-dir`` option on it names the tree the commands really write:
#: the Enterprise Linux rubygems package bakes ``--install-dir=/usr/local/share/gems``
#: into it for the root identity, which is why ``gem env home`` -- the
#: *installation directory* of the RPM, ``/usr/share/gems`` there -- is not the
#: store ``gem uninstall`` mutates (issue #132). Both separator forms are
#: recognised -- ``--install-dir=/path`` and ``--install-dir /path`` -- and the
#: value is kept whole up to its terminator, a blank or the line's closing
#: double quote. Used by ``_gem_home_command`` as the primary read.
_INSTALL_DIR_SED = (
    r's/.*--install-dir=\([^[:space:]"]*\).*/\1/p; '
    r's/.*--install-dir \([^[:space:]"]*\).*/\1/p'
)


# --- Facts -------------------------------------------------------------------


class GemPackageInfo(TypedDict):
    """``GemPackageInfo`` response fields.

    Returned by [`GemPackages`][reemote.modules.gem.gem.GemPackages] and [`GemRemoteVersions`][reemote.modules.gem.gem.GemRemoteVersions].

    Attributes:
        name (str): The gem name exactly as ``gem list`` spells it (``"rake"``, ``"io-console"``).
        version (str): One installed version, platform tag and ``default:`` annotation
            stripped (``"13.0.6"``). A gem installed at several versions contributes one
            entry per version.
        default (bool): ``True`` on a version ``gem list`` annotated as a default gem (the
            Ruby's own stdlib copy -- ``gem uninstall`` can never remove it); absent on every
            ordinarily installed gem.

    Note: Implementation details
        One gem at one version -- the entry of the [`GemPackages`][reemote.modules.gem.gem.GemPackages] fact. A TypedDict rather
          than a class instance: the answer is an ordinary name/version pair, so
          equality against a literal dict works and ``json.dumps`` serializes it directly --
          the ``NpmPackageInfo``/``PipPackageInfo`` convention of every package-list fact in this codebase.
          Gem names are compared verbatim -- RubyGems names are case-sensitive -- so,
          unlike pip's PEP 503 folding, there is no normalization to share.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising. Optional keys (``default``) are only present when the source
          output reports them.
    """

    # One gem at one version -- the entry of the ``GemPackages`` fact. A
    # TypedDict rather than a class instance: the answer is an ordinary
    # name/version pair, so equality against a literal dict works and
    # ``json.dumps`` serializes it directly -- the
    # ``NpmPackageInfo``/``PipPackageInfo`` convention of every package-list
    # fact in this codebase. Unlike npm there can be several entries per
    # name: gem keeps every installed version side by side, which is exactly
    # what pyinfra's ``dict[str, list[str]]`` return models. Gem names are
    # compared verbatim -- RubyGems names are case-sensitive -- so, unlike
    # pip's PEP 503 folding, there is no normalization to share.

    name: str
    version: str
    default: NotRequired[bool]


class GemPackages:
    """The installed gems, as ``GemPackageInfo`` entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user_install` | `bool` | List the invoking login user's installation (resolved via `gem env user_gemhome`, falling back to `USER INSTALLATION DIRECTORY`) instead of the default store; ignored when `gem_home` or `gem_path` is set. | `False` |
    | `gem_home` | <code>str &#124; None</code> | Value for the `GEM_HOME` environment variable prefixed to the command. | `None` |
    | `gem_path` | <code>str &#124; None</code> | Value for the `GEM_PATH` environment variable prefixed to the command. | `None` |
    | `gem_bin` | `str` | Executable name or path of the `gem` CLI. | `'gem'` |

    **Commands:**

    ```bash
    gem list --local
    GEM_USER_DIR="$(gem env user_gemhome 2>/dev/null)"; [ -z "$GEM_USER_DIR" ] && GEM_USER_DIR="$(gem env | sed -n 's/^[^:]*USER INSTALLATION DIRECTORY:[[:space:]]*//p')"; GEM_HOME="$GEM_USER_DIR" GEM_PATH="$GEM_USER_DIR" gem list --local
    ```

    **Returns:**

    ``list[GemPackageInfo]``

    ::: reemote.modules.gem.gem.GemPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        reemote's ``parse`` keeps every row gem prints: the versions inside the
          parentheses are split on ``,``, a leading ``default:`` or trailing ``default``
          annotation is kept as the entry's ``default`` flag (a default gem IS installed at
          that version, which matters when an operation must not re-install it -- and
          must not try to uninstall it either,), and a platform tag is dropped by taking
          the first whitespace token of each version.
        ``user_install`` cannot ride on the listing as a flag: ``gem list`` has no ``--user-install`` option
          (``gem install``/``uninstall``/``update`` do, ``gem uninstall`` even defaults it on). The user store is
          therefore addressed by path -- pinned into both ``GEM_HOME`` and ``GEM_PATH`` so the
          listing reads exactly the tree a ``--user-install`` command writes. Which path to pin is
          the version-dependent part: the machine verb ``gem env user_gemhome`` ("the path where gems
          are installed when --user-install is given") only exists from RubyGems 3.3 on,
          so a 3.2.x gem -- CentOS Stream 9 ships 3.2.33 -- rejects it with exit 1 and
          nothing on stdout. Substituted verbatim, that empty answer made ``GEM_HOME=`` fall
          back to the *system* store, the user gem never appeared in the listing and
          every run re-installed it. So the verb is

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``PACKAGE_REGEX``,
          sorting results, deduplicating entries.
    """

    # The reemote shape of pyinfra's ``gem.GemPackages`` fact, reading the
    # same ``gem list --local`` command. pyinfra parses each line with
    # ``^([a-zA-Z0-9\-\+\_]+)\s\(([0-9\.]+)\)$``, a regex that matches only a
    # *single* bare-numeric version: a multi-version row (``json (2.6.3,
    # 2.6.1)``), a platform-suffixed one (``nokogiri (1.16.5
    # x86_64-linux)``), a default-gem annotation (``stringio (default:
    # 3.0.1)``) and a name carrying a ``.`` all fall out of pyinfra's answer
    # silently. reemote's ``parse`` keeps every row gem prints: the versions
    # inside the parentheses are split on ``,``, a leading ``default:`` or
    # trailing `` default`` annotation is kept as the entry's ``default``
    # flag (a default gem IS installed at that version, which matters when an
    # operation must not re-install it -- and must not try to uninstall it
    # either, issue #120), and a platform tag is dropped by taking the first
    # whitespace token of each version.
    #
    # pyinfra returns a ``dict[str, list[str]]``; reemote reports sorted,
    # unique ``GemPackageInfo`` entries -- the deterministic, JSON-printable
    # answer shape every package-list fact here uses (the ``NpmPackages``
    # precedent), widened to one entry per name/version pair because gem
    # genuinely keeps several versions installed at once. And pyinfra's
    # ``requires_command = "gem"`` silently yields its ``default = dict``
    # when gem is missing; reemote runs the command bare, so a missing gem
    # exits 127 and surfaces as ``CommandNotFoundError`` -- an environment
    # without gem is an error the deployer hears about, not a silently empty
    # fact (npm's precedent).
    #
    # ``user_install`` cannot ride on the listing as a flag: ``gem list`` has
    # no ``--user-install`` option (``gem install``/``uninstall``/``update``
    # do, ``gem uninstall`` even defaults it on). The user store is therefore
    # addressed by path -- pinned into both ``GEM_HOME`` and ``GEM_PATH`` so
    # the listing reads exactly the tree a ``--user-install`` command writes.
    # Which path to pin is the version-dependent part: the machine verb
    # ``gem env user_gemhome`` ("the path where gems are installed when
    # --user-install is given") only exists from RubyGems 3.3 on, so a 3.2.x
    # gem -- CentOS Stream 9 ships 3.2.33 -- rejects it with exit 1 and
    # nothing on stdout. Substituted verbatim, that empty answer made
    # ``GEM_HOME=`` fall back to the *system* store, the user gem never
    # appeared in the listing and every run re-installed it. So the verb is
    # tried first and, when it yields nothing, the path is read out of plain
    # ``gem env``, whose ``USER INSTALLATION DIRECTORY`` label every version
    # prints (verified live on 3.2.33 and 3.4.20). The label is prose rather
    # than an interface, which is why it is the fallback and never the
    # primary read. An explicit ``gem_home``/``gem_path`` override wins: it
    # relocates the whole store, user flag or not (``gem.packages`` refuses
    # the ambiguous combination).

    #: One ``gem list`` row: ``name (version[, version]...)``, the name over
    #: the characters RubyGems allows in a gem name (letters, digits and the
    #: ``.``, ``_``, ``+``, ``-`` punctuation) and the parenthesized part
    #: taken whole, since a version token may carry a platform tag or a
    #: ``default:`` annotation ``parse`` strips per token. The
    #: ``*** LOCAL GEMS ***`` header, blank lines and any warning row match
    #: nothing and are skipped.
    PACKAGE_REGEX: ClassVar[re.Pattern[str]] = re.compile(
        r"^([A-Za-z0-9._+\-]+)\s\(([^)]+)\)$"
    )

    @classmethod
    def command(
        cls,
        user_install: bool = False,
        gem_home: str | None = None,
        gem_path: str | None = None,
        gem_bin: str = "gem",
    ) -> str:
        """Shell listing one gem store over SSH.

        ``gem list --local`` prints the ``name (versions)`` rows ``parse`` reads. The ``user_install`` scope pins
          ``GEM_HOME``/``GEM_PATH`` to the user tree a ``--user-install`` install writes, resolved by asking gem
          itself: ``gem env user_gemhome`` first, and only when that verb answers nothing (RubyGems before
          3.3 does not know it) the ``USER INSTALLATION DIRECTORY`` line of plain ``gem env`` -- the ``BINDIR`` fallback
          idiom ``GoPackages.command`` uses. An empty ``gem env user_gemhome`` on such a gem used to pin an empty
          ``GEM_HOME``, which silently reads the system store and re-installs the user gem on
          every run. An explicit ``gem_home``/``gem_path`` override relocates the store instead. The
          executable and every override are ``shlex``-quoted, so a path carrying a
          metacharacter cannot break out of the argument.
        """
        binary = shlex.quote(gem_bin)
        if user_install and gem_home is None and gem_path is None:
            return (
                f"{_gem_user_dir_command(gem_bin)}; "
                f'GEM_HOME="$GEM_USER_DIR" GEM_PATH="$GEM_USER_DIR" '
                f"{binary} list --local"
            )
        return f"{_gem_env(gem_home, gem_path)}{binary} list --local"

    @classmethod
    def _parse_rows(
        cls, output: Iterable[str], *, newest_first: bool = False
    ) -> list[GemPackageInfo]:
        """Parse rows, preserving remote order or sorting the local listing.

        """
        if not newest_first:
            return cls.parse(output)
        rows: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for line in output:
            match = cls.PACKAGE_REGEX.match(line.strip())
            if not match:
                continue
            for token in match.group(2).split(","):
                token = token.strip()
                if token.startswith("default:"):
                    token = token[len("default:") :].strip()
                version = token.split(" ", 1)[0]
                pair = (match.group(1), version)
                if version and pair not in seen:
                    seen.add(pair)
                    rows.append(pair)
        return [{"name": name, "version": version} for name, version in rows]

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[GemPackageInfo]:
        """Parse ``gem list`` rows into sorted, unique entries.

        Only lines matching ``PACKAGE_REGEX`` contribute -- the header, blank lines and warnings
          fall out. Each version token inside the parentheses is stripped of its
          ``default:``/``default`` annotation and its platform tag, and contributes one ``(name, version)`` pair;
          an annotated pair carries ``default=True`` (the annotation kept as provenance rather than
          discarded,). The result is de-duplicated -- a pair seen both ways is an ordinary
          install -- and sorted by ``(name, version)``. Empty output -- a bare store. Pure and testable.
        """
        rows: dict[tuple[str, str], bool] = {}
        for line in output:
            match = cls.PACKAGE_REGEX.match(line.strip())
            if not match:
                continue
            name = match.group(1)
            for token in match.group(2).split(","):
                token = token.strip()
                is_default = False
                if token.startswith("default:"):
                    token = token[len("default:") :].strip()
                    is_default = True
                elif token.endswith(" default"):
                    token = token[: -len(" default")].strip()
                    is_default = True
                version = token.split(" ", 1)[0]
                if version:
                    pair = (name, version)
                    # A plain install of the same version clears the flag:
                    # the copy in the writable store IS uninstallable.
                    if pair in rows:
                        rows[pair] = rows[pair] and is_default
                    else:
                        rows[pair] = is_default
        entries: list[GemPackageInfo] = []
        for (name, version), is_default in sorted(rows.items()):
            entry: GemPackageInfo = {"name": name, "version": version}
            if is_default:
                entry["default"] = True
            entries.append(entry)
        return entries

    @classmethod
    async def process(
        cls,
        host: Host,
        user_install: bool = False,
        gem_home: str | None = None,
        gem_path: str | None = None,
        gem_bin: str = "gem",
    ) -> list[GemPackageInfo]:
        gem_packages = getattr(host, "gem_packages", None)
        if gem_packages is not None:
            # SimulatedHost seam: the store maps a gem scope named by
            # ``_scope_key`` to that scope's name -> version-list mapping, so
            # a simulated host can hold a system tree, a user tree and any
            # number of relocated trees at once. An absent scope is simply
            # nothing installed there. Copy each entry so callers never
            # mutate simulated state.
            store = gem_packages.get(_scope_key(user_install, gem_home, gem_path), {})
            return [
                {"name": name, "version": version}
                for name, versions in sorted(store.items())
                for version in sorted(set(versions))
            ]
        # Real transport: the listing over asyncssh.
        stdout = await host.run_shell(
            cls.command(user_install, gem_home, gem_path, gem_bin)
        )
        return cls.parse(stdout.splitlines())


class GemRemoteVersions:
    """One gem's published versions, newest first, or an empty list.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `name` | `str` | Name of the gem to query. | <em>required</em> |
    | `repository` | <code>str &#124; None</code> | Optional gem source URL passed as `--source`; `None` uses the gem client's configured sources. | `None` |
    | `pre_release` | `bool` | Include prerelease versions (`--prerelease`). | `False` |
    | `norc` | `bool` | Skip loading the user's `.gemrc` configuration (`--norc`). | `True` |
    | `gem_home` | <code>str &#124; None</code> | Value for the `GEM_HOME` environment variable prefixed to the command. | `None` |
    | `gem_path` | <code>str &#124; None</code> | Value for the `GEM_PATH` environment variable prefixed to the command. | `None` |
    | `gem_bin` | `str` | Executable name or path of the `gem` CLI. | `'gem'` |

    **Commands:**

    ```bash
    gem list --remote --all --exact rake --norc
    gem list --remote --all --exact rake --norc --source https://gems.example.com
    ```

    **Returns:**

    ``list[GemPackageInfo]``

    ::: reemote.modules.gem.gem.GemPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport.
    """

    @classmethod
    def command(
        cls,
        name: str,
        repository: str | None = None,
        pre_release: bool = False,
        norc: bool = True,
        gem_home: str | None = None,
        gem_path: str | None = None,
        gem_bin: str = "gem",
    ) -> str:
        """Shell listing one exact gem's remote versions in RubyGems order.

        """
        parts = [
            f"{_gem_env(gem_home, gem_path)}{shlex.quote(gem_bin)}",
            "list",
            "--remote",
            "--all",
            "--exact",
            shlex.quote(name),
            *_gem_remote_options(repository, norc, pre_release),
        ]
        return " ".join(parts)

    @classmethod
    def parse(cls, output: Iterable[str], name: str) -> list[GemPackageInfo]:
        """Parse exact-name rows, preserving RubyGems' newest-first order.

        """
        return [
            entry
            for entry in GemPackages._parse_rows(output, newest_first=True)
            if entry["name"] == name
        ]

    @classmethod
    async def process(
        cls,
        host: Host,
        name: str,
        repository: str | None = None,
        pre_release: bool = False,
        norc: bool = True,
        gem_home: str | None = None,
        gem_path: str | None = None,
        gem_bin: str = "gem",
    ) -> list[GemPackageInfo]:
        remote = getattr(host, "gem_remote_versions", None)
        if remote is not None:
            return [
                {"name": name, "version": version}
                for version in dict.fromkeys(remote.get(name, []))
            ]
        stdout = await host.run_shell(
            cls.command(
                name, repository, pre_release, norc, gem_home, gem_path, gem_bin
            ),
            check=True,
        )
        return cls.parse(stdout.splitlines(), name)


class GemUserInstallDir:
    """The invoking user's gem directory, or ``None`` when unresolved.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `gem_bin` | `str` | Executable name or path of the `gem` CLI. | `'gem'` |

    **Commands:**

    ```bash
    gem env user_gemhome
    gem env
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport.
    """

    @classmethod
    def command(cls, gem_bin: str = "gem") -> str:
        """Shell resolving the user directory with the RubyGems fallback.

        """
        return _gem_user_dir_command(gem_bin)

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Return the first nonempty resolved directory line.

        """
        return next((line.strip() for line in output if line.strip()), None)

    @classmethod
    async def process(cls, host: Host, gem_bin: str = "gem") -> str | None:
        directory = getattr(host, "gem_user_install_dir", None)
        if directory is not None:
            return directory
        stdout = await host.run_shell(cls.command(gem_bin), check=True)
        return cls.parse(stdout.splitlines())


class GemHome:
    """The store ``gem install`` and ``gem uninstall`` write to, or ``None``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `gem_bin` | `str` | Executable name or path of the `gem` CLI. | `'gem'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    gem env
    gem env home
    sudo sh -c 'gem env | sed -n ...; gem env home; printf ...'    # flagged sudo/su/doas
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        A plain ``gem list --local`` reads gem's whole GEM_PATH -- every tree gem can *see* --
          while the uninstaller reaches only its installation directory. That gap is
          what ``gem.packages(present=False)`` gates on: a gem living outside the mutated store -- an
          RPM-provided ``/usr/share/gems`` bundler on Enterprise Linux -- is listed as installed yet
          makes ``gem uninstall`` exit 1 with ``Gem::InstallError`` ("not installed in GEM_HOME").
        The store is *not* simply ``gem env home``. RubyGems applies the default options on
          its own ``"gem" => "..."`` configuration line before anything else, and the Enterprise
          Linux rubygems package puts an ``--install-dir=/usr/local/share/gems`` on it for the root identity, so there
          ``gem env home`` answers the RPM's own ``/usr/share/gems`` while ``gem install`` and ``gem uninstall`` write to
          ``/usr/local/share/gems``. The gate therefore resolved the wrong tree in both directions: it
          queued the RPM bundler -- crashing the teardown -- and vetoed the gems gem had
          really installed there. The configuration default is read first and the verb
          used alone is the fallback, exactly the verb-then-label chain of [`GemUserInstallDir`][reemote.modules.gem.gem.GemUserInstallDir].
        The line is baked per identity, not per host: on the same CentOS Stream 9
          machine root gets ``--install-dir=`` while an unprivileged user gets ``--user-install``, with no
          ``/etc/gemrc`` or ``~/.gemrc`` involved, and ``--norc`` does not silence it. The read
          therefore has to run as the identity the request will mutate as, the way the
          crontab reads follow their request's privilege: ``sudo``/``su``/``doas`` are
          forwarded, and the compound self-wraps in ``sh -c`` so the escalation covers the
          substitutions and not just their first word. The ``gem_home_dir`` SimulatedHost seam
          answers for both identities -- one store per simulated machine, so no ``elevated_``
          twin is needed.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # A plain ``gem list --local`` reads gem's whole GEM_PATH -- every tree gem
    # can *see* -- while the uninstaller reaches only its installation
    # directory. That gap is what ``gem.packages(present=False)`` gates on
    # (issue #120): a gem living outside the mutated store -- an RPM-provided
    # ``/usr/share/gems`` bundler on Enterprise Linux -- is listed as installed
    # yet makes ``gem uninstall`` exit 1 with ``Gem::InstallError`` ("not
    # installed in GEM_HOME").
    #
    # The store is *not* simply ``gem env home`` (issue #132). RubyGems applies
    # the default options on its own ``"gem" => "..."`` configuration line
    # before anything else, and the Enterprise Linux rubygems package puts an
    # ``--install-dir=/usr/local/share/gems`` on it for the root identity, so
    # there ``gem env home`` answers the RPM's own ``/usr/share/gems`` while
    # ``gem install`` and ``gem uninstall`` write to ``/usr/local/share/gems``.
    # The gate therefore resolved the wrong tree in both directions: it queued
    # the RPM bundler -- crashing the teardown -- and vetoed the gems gem had
    # really installed there. The configuration default is read first and the
    # verb used alone is the fallback, exactly the verb-then-label chain of
    # ``GemUserInstallDir``.
    #
    # The line is baked per identity, not per host: on the same CentOS Stream 9
    # machine root gets ``--install-dir=`` while an unprivileged user gets
    # ``--user-install``, with no ``/etc/gemrc`` or ``~/.gemrc`` involved, and
    # ``--norc`` does not silence it. The read therefore has to run as the
    # identity the request will mutate as, the way the crontab reads follow
    # their request's privilege (issue #86): ``sudo``/``su``/``doas`` are
    # forwarded, and the compound self-wraps in ``sh -c`` so the escalation
    # covers the substitutions and not just their first word. The
    # ``gem_home_dir`` SimulatedHost seam answers for both identities -- one
    # store per simulated machine, so no ``elevated_`` twin is needed.

    @classmethod
    def command(cls, gem_bin: str = "gem") -> str:
        """Shell resolving this host's gem store, gem's configuration first.

        """
        return _gem_home_command(gem_bin)

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Return the first nonempty directory line.

        """
        return next((line.strip() for line in output if line.strip()), None)

    @classmethod
    async def process(
        cls,
        host: Host,
        gem_bin: str = "gem",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        home = getattr(host, "gem_home_dir", None)
        if home is not None:
            return home or None
        shell = cls.command(gem_bin)
        if sudo or su or doas:
            # Ask the identity the mutation will run as -- its configuration
            # default, and its ``gem env home``, are what the commands use.
            stdout = await host.run_shell_privileged(
                _gem_privileged_shell(shell), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(shell, check=True)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class GemInstallCommand(Command):
    """``gem install [--user-install|--no-user-install] <packages>``.

    The ``present=True`` direction of [`gem.packages`][reemote.modules.gem.gem.packages]. ``packages`` holds gem's own tokens -- bare names and
      ``<pkg>:<version>`` pins alike, translated from the request's ``<pkg>=<version>`` spelling by ``_gem_package_spec`` --
      and every token, like the bindir and the environment overrides, is ``shlex``-quoted,
      so a metacharacter can never reach the remote shell unescaped. The scope flag is
      rendered in *both* directions -- ``--user-install`` when asked, ``--no-user-install`` otherwise -- so the
      tree written is always the one the fact read, never the invoking user's home by
      gem's own writable-GEM_HOME heuristic. ``bindir`` is Ansible's ``bindir``: the
      directory gem places the gems' executables in.

    Yielded by [`packages`][reemote.modules.gem.gem.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``user_install``, ``bindir``, ``gem_home``, ``gem_path``, ``gem_bin``, ``repository``,
      ``gem_source``, ``build_flags``, ``include_dependencies``, ``force``, ``norc``, ``pre_release``, ``include_doc``, ``env_shebang``,
      ``install_dir``.
    """

    packages: tuple[str, ...]
    user_install: bool = False
    bindir: str | None = None
    gem_home: str | None = None
    gem_path: str | None = None
    gem_bin: str = "gem"
    repository: str | None = None
    gem_source: str | None = None
    build_flags: str | None = None
    include_dependencies: bool = True
    force: bool = False
    norc: bool = True
    pre_release: bool = False
    include_doc: bool = False
    env_shebang: bool = False
    install_dir: str | None = None

    def shell(self) -> str:
        binary = f"{_gem_env(self.gem_home, self.gem_path)}{shlex.quote(self.gem_bin)}"
        parts = [binary, "install"]
        parts += ["--norc"] if self.norc else []
        if self.repository is not None:
            parts += ["--source", shlex.quote(self.repository)]
        parts += [
            "--user-install"
            if self.user_install and self.install_dir is None
            else "--no-user-install"
        ]
        if self.install_dir is not None:
            parts += ["--install-dir", shlex.quote(self.install_dir)]
        if self.bindir is not None:
            parts += ["--bindir", shlex.quote(self.bindir)]
        if not self.include_dependencies:
            parts.append("--ignore-dependencies")
        if self.pre_release:
            parts.append("--pre")
        parts.append("--document" if self.include_doc else "--no-document")
        if self.env_shebang:
            parts.append("--env-shebang")
        if self.force:
            parts.append("--force")
        parts.append(shlex.quote(self.gem_source) if self.gem_source else "")
        parts[-1] = parts[-1] or self._package_tokens()
        if self.build_flags:
            parts += ["--", self.build_flags]
        return " ".join(part for part in parts if part)

    def _package_tokens(self) -> str:
        return " ".join(shlex.quote(package) for package in self.packages)


@dataclass(frozen=True)
class GemUpdateCommand(Command):
    """``gem update [--user-install|--no-user-install] <packages>``.

    Retained for direct-descriptor compatibility. [`gem.packages`][reemote.modules.gem.gem.packages] no longer emits it: ``latest=True``
      now installs the newest exact remote version so an already-current host is a
      no-op. ``packages`` carries gem names and optional ``<pkg>:<version>`` pins. Flag order, quoting
      and the environment rendering are exactly as on ``GemInstallCommand``.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``user_install``, ``bindir``, ``gem_home``, ``gem_path``, ``gem_bin``, ``repository``,
      ``build_flags``, ``include_dependencies``, ``force``, ``norc``, ``pre_release``, ``include_doc``, ``env_shebang``, ``install_dir``.
    """

    packages: tuple[str, ...]
    user_install: bool = False
    bindir: str | None = None
    gem_home: str | None = None
    gem_path: str | None = None
    gem_bin: str = "gem"
    repository: str | None = None
    build_flags: str | None = None
    include_dependencies: bool = True
    force: bool = False
    norc: bool = True
    pre_release: bool = False
    include_doc: bool = False
    env_shebang: bool = False
    install_dir: str | None = None

    def shell(self) -> str:
        parts = [
            f"{_gem_env(self.gem_home, self.gem_path)}{shlex.quote(self.gem_bin)}",
            "update",
            *_gem_remote_options(self.repository, self.norc, False),
            "--user-install"
            if self.user_install and self.install_dir is None
            else "--no-user-install",
        ]
        if self.install_dir is not None:
            parts += ["--install-dir", shlex.quote(self.install_dir)]
        if self.bindir is not None:
            parts += ["--bindir", shlex.quote(self.bindir)]
        if self.pre_release:
            parts.append("--pre")
        parts.append("--document" if self.include_doc else "--no-document")
        if not self.include_dependencies:
            parts.append("--ignore-dependencies")
        if self.env_shebang:
            parts.append("--env-shebang")
        if self.force:
            parts.append("--force")
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class GemRemoveCommand(Command):
    """``gem uninstall [--user-install|--no-user-install] ... <names>``.

    The ``present=False`` direction of [`gem.packages`][reemote.modules.gem.gem.packages], rendered non-interactive. An unpinned removal
      therefore carries ``-a`` (all installed versions of each name), a pinned one
      ``--version <v>`` (that exact version), and both carry ``-x`` (drop the executables without
      asking) and ``-I`` (ignore gems that depend on the removed one, the check whose
      prompt the reference documents). ``names`` holds bare names: unlike npm's uninstall,
      ``gem uninstall`` has no ``name:version`` token, so a pinned removal is its own command with the
      version as a flag.

    Yielded by [`packages`][reemote.modules.gem.gem.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``names``, ``version``, ``user_install``, ``bindir``, ``gem_home``, ``gem_path``, ``gem_bin``,
      ``force``, ``norc``, ``install_dir``.
    """

    names: tuple[str, ...]
    version: str | None = None
    user_install: bool = False
    bindir: str | None = None
    gem_home: str | None = None
    gem_path: str | None = None
    gem_bin: str = "gem"
    force: bool = False
    norc: bool = True
    install_dir: str | None = None

    def shell(self) -> str:
        parts = [
            f"{_gem_env(self.gem_home, self.gem_path)}{shlex.quote(self.gem_bin)}",
            "uninstall",
            *(["--norc"] if self.norc else []),
            "--user-install"
            if self.user_install and self.install_dir is None
            else "--no-user-install",
        ]
        if self.install_dir is not None:
            parts += ["--install-dir", shlex.quote(self.install_dir)]
        if self.bindir is not None:
            parts += ["--bindir", shlex.quote(self.bindir)]
        if self.force:
            parts.append("--force")
        if self.version is None:
            parts.append("-a")
        else:
            parts += ["--version", shlex.quote(self.version)]
        parts += ["-x", "-I"]
        parts.extend(shlex.quote(name) for name in self.names)
        return " ".join(parts)


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    user_install: bool = False,
    bindir: str | None = None,
    gem_home: str | None = None,
    gem_path: str | None = None,
    gem_bin: str = "gem",
    repository: str | None = None,
    gem_source: str | None = None,
    build_flags: str | None = None,
    include_dependencies: bool = True,
    force: bool = False,
    norc: bool = True,
    pre_release: bool = False,
    include_doc: bool = False,
    env_shebang: bool = False,
    override_platform_install_dir: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, update or remove RubyGems packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Gems to
            ensure. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Versions can be pinned as ``<pkg>=<version>``. Defaults to
            None.
        present (bool, optional): Whether the gems should be installed. Defaults to
            True.
        latest (bool, optional): Whether to update installed gems without a pinned
            version. Defaults to False.
        user_install (bool, optional): Whether the gems live in the invoking user's
            gem directory (``--user-install``, Ansible's ``user_install``) rather than the system store.
            Mutually exclusive with ``gem_home``/``gem_path``. Defaults to False.
        bindir (str | None, optional): The directory gem places executables in,
            rendered as ``--bindir <dir>`` (Ansible's ``bindir``). Defaults to None.
        gem_home (str | None, optional): ``GEM_HOME`` override, rendered as a
            command-environment assignment so the fact and the commands address a
            relocated store. Defaults to None.
        gem_path (str | None, optional): ``GEM_PATH`` override, rendered as a
            command-environment assignment. Defaults to None.
        gem_bin (str, optional): Path or name of the ``gem`` executable, Ansible's
            ``executable``. Defaults to 'gem'.
        repository (str | None, optional): Gem source URL passed as ``--source``.
            Defaults to None.
        gem_source (str | None, optional): Path to one local ``.gem`` artifact. Local
            installs always report a change. Defaults to None.
        build_flags (str | None, optional): Trusted native build flags appended
            after ``--``. Defaults to None.
        include_dependencies (bool, optional): Install dependencies. Defaults to
            True.
        force (bool, optional): Bypass dependency checks. Defaults to False.
        norc (bool, optional): Ignore ``.gemrc`` configuration. Defaults to True.
        pre_release (bool, optional): Allow prerelease versions. Defaults to False.
        include_doc (bool, optional): Generate installation documentation. Defaults
            to False.
        env_shebang (bool, optional): Rewrite executable shebangs with ``/usr/bin/env``.
            Defaults to False.
        override_platform_install_dir (bool, optional): Resolve the user gem
            directory and pass it as ``--install-dir``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated gem package commands.

    Descriptor types yielded on changes: ``GemInstallCommand``, ``GemRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import gem, op

        # Install gems system-wide; a `<pkg>=<version>` pin is translated to
        # gem's own `<pkg>:<version>` token. A system store is root-owned, so
        # the request needs escalation.
        # -> gem install --norc --no-user-install --no-document rspec
        yield op(
            gem.packages,
            name="Install rspec",
            packages=("rspec",),
            sudo=True,
        )

        # The ruby role's Bundler task: user_install=false maps to the
        # system-wide scope, and the run-as user comes from the inventory
        # `privilege`, never the operation.
        # -> gem install --norc --no-user-install --no-document bundler
        yield op(
            gem.packages,
            name="Install Bundler",
            packages=("bundler",),
            sudo=True,
        )

        # Remove gems (present=False), all installed versions of each name.
        # The queue is store-gated: a gem the listing sees but the
        # uninstaller cannot reach (a default gem, or one the distro package
        # manager owns outside the writable GEM_HOME) is skipped with a
        # -> gem uninstall --norc --no-user-install -a -x -I bower
        yield op(
            gem.packages,
            name="Remove bower",
            packages=("bower",),
            present=False,
            sudo=True,
        )

        # Install the newest exact remote version of an unpinned gem.
        # Already-newest hosts report no change.
        # -> gem install --norc --no-user-install --no-document rails:<newest>
        yield op(
            gem.packages,
            name="Update rails",
            packages=("rails",),
            latest=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`GemUserInstallDir`][reemote.modules.gem.gem.GemUserInstallDir], [`GemPackages`][reemote.modules.gem.gem.GemPackages], [`GemHome`][reemote.modules.gem.gem.GemHome], [`GemRemoteVersions`][reemote.modules.gem.gem.GemRemoteVersions].
        Early-return gates skip yielding when ``requested and gem_source is not None and present`` or ``versions is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``GemInstallCommand`` then ``GemRemoveCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # pyinfra ``gem.packages`` parity, extended to the surface the Ansible
    # ``gem`` module needs (issue #57).
    #
    # The ``GemPackages`` fact supplies the installed versions, so a pinned
    # ``<pkg>=<version>`` is present when an installed version satisfies the
    # pin -- a literal pin verbatim, a glob pin (``rake=13.*``) matched by
    # ``fnmatch`` (``_pin_satisfied_by_any``, issue #81, mirroring
    # ``apt.packages`` #41, ``dnf.packages`` #80 and ``pip.packages`` #81; a
    # wildcard pin is still a pin, so ``latest`` never upgrades it) -- and
    # ``latest`` resolves the remote newest exact version through
    # ``GemRemoteVersions``, installing missing gems at that version and
    # reinstalling only outdated ones. Removal is version-aware like pyinfra's -- a pinned
    # request is uninstalled only when an installed version satisfies it (a
    # literal pin verbatim, a glob pin by ``fnmatch``, issue #81), so
    # ``packages=("rake=13.2",)`` against rake 13.0.6 is a no-op.
    #
    # The user-facing pin is reemote's shared ``<pkg>=<version>`` spelling,
    # translated to gem's own ``<pkg>:<version>`` install token by
    # ``_gem_package_spec`` -- pyinfra's ``version_join=":"`` -- while a
    # removal renders the version as ``gem uninstall --version``, the only
    # grammar uninstall understands. pyinfra's ``:`` input spelling is
    # therefore not accepted.
    #
    # ``user_install``, ``bindir`` and the ``GEM_HOME``/``GEM_PATH``/gem-bin
    # overrides are the Ansible-module surface the namespace was added to
    # cover; pyinfra has none of them. ``user_install`` and an explicit
    # ``gem_home``/``gem_path`` are two ways of choosing the store, so the
    # combination is refused up front with ``ValueError`` -- both are static
    # request arguments, so raising here cannot make the two phases disagree
    # (npm's ``global_``/``directory`` validation precedent).
    #
    # Installing into the system store writes root-owned state, so flag such
    # requests ``sudo=True``; a ``user_install`` request into the login
    # user's own directory does not. ``**kwargs`` absorbs pyinfra's global
    # arguments (``op()`` already strips ``name``/``sudo``/``su``/``doas``).
    if override_platform_install_dir and not user_install:
        raise ValueError("override_platform_install_dir requires user_install=True")
    if override_platform_install_dir and (gem_home is not None or gem_path is not None):
        raise ValueError(
            "override_platform_install_dir cannot be combined with gem_home/gem_path"
        )

    if user_install and (gem_home is not None or gem_path is not None):
        raise ValueError(
            "gem.packages takes gem_home/gem_path only when user_install=False: "
            "--user-install selects the invoking user's gem directory, while "
            "GEM_HOME/GEM_PATH relocate the store -- one scope choice, not both"
        )

    if gem_source is not None and repository is not None:
        raise ValueError("gem.packages takes gem_source or repository, not both")

    reasons: list[str] = []

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if gem_source is not None and (
        len(requested) != 1 or _split_version(requested[0])[1] is not None or latest
    ):
        raise ValueError(
            "gem_source requires exactly one bare gem name and latest=False"
        )

    install_dir: str | None = None
    if override_platform_install_dir and requested:
        install_dir = await ctx.facts.get(GemUserInstallDir, gem_bin=gem_bin)
        if not install_dir:
            raise OperationError(
                "gem: could not resolve the user installation directory"
            )

    if requested and gem_source is not None and present:
        # The installed listing has no source provenance: a local artifact is
        # deliberately reinstalled on every request, like cargo's git source.
        ctx.changed = True
        ctx.reason = f"install {requested[0]} from local gem source"
        yield GemInstallCommand(
            packages=(requested[0],),
            user_install=user_install,
            bindir=bindir or (f"{install_dir}/bin" if install_dir else None),
            gem_home=gem_home,
            gem_path=gem_path,
            gem_bin=gem_bin,
            gem_source=gem_source,
            build_flags=build_flags,
            include_dependencies=include_dependencies,
            force=force,
            norc=norc,
            pre_release=pre_release,
            include_doc=include_doc,
            env_shebang=env_shebang,
            install_dir=install_dir,
        )
        return

    if requested:
        # The scope the fact reads and the commands mutate are one scope:
        # the system store, the user store, or an explicitly relocated one.
        installed = await ctx.facts.get(
            GemPackages,
            user_install=user_install,
            gem_home=gem_home,
            gem_path=gem_path,
            gem_bin=gem_bin,
        )
        # The fact reports one entry per installed name/version pair; group
        # the versions by name so the lookups below read as the version-list
        # comparison ``ensure_packages`` does.
        versions_by_name: dict[str, list[str]] = {}
        for entry in installed:
            versions_by_name.setdefault(entry["name"], []).append(entry["version"])

        def is_installed(spec: str) -> bool:
            name, version = _split_version(spec)
            versions = versions_by_name.get(name)
            if versions is None:
                return False
            return version is None or _pin_satisfied_by_any(version, versions)

        if present:
            to_install = tuple(pkg for pkg in requested if not is_installed(pkg))
            # ``latest`` resolves the repository's newest exact version. Missing
            # gems install it directly; outdated installed gems get a second,
            # version-pinned install. Already-newest hosts report no change.
            upgrades: list[str] = []
            latest_installs: list[str] = []
            if latest:
                for package in requested:
                    name, version = _split_version(package)
                    if version is not None:
                        continue
                    available = await ctx.facts.get(
                        GemRemoteVersions,
                        name,
                        repository=repository,
                        pre_release=pre_release,
                        norc=norc,
                        gem_home=gem_home,
                        gem_path=gem_path,
                        gem_bin=gem_bin,
                    )
                    if not available:
                        raise OperationError(
                            f"gem: no remote version found for package {name!r}"
                        )
                    newest = available[0]["version"]
                    if not is_installed(package):
                        latest_installs.append(f"{name}={newest}")
                    elif newest not in versions_by_name[name]:
                        upgrades.append(f"{name}={newest}")
            # Preserve the existing install-first request order, replacing bare
            # latest installs with their resolved exact pins.
            resolved_installs = tuple(
                next(
                    (
                        pin
                        for pin in latest_installs
                        if _split_version(pin)[0] == _split_version(pkg)[0]
                    ),
                    pkg,
                )
                for pkg in to_install
            )
            if to_install:
                ctx.changed = True
                reasons.append(f"{len(to_install)} package(s) to install")
                yield GemInstallCommand(
                    packages=tuple(_gem_package_spec(pkg) for pkg in resolved_installs),
                    user_install=user_install,
                    gem_home=gem_home,
                    gem_path=gem_path,
                    gem_bin=gem_bin,
                    repository=repository,
                    build_flags=build_flags,
                    include_dependencies=include_dependencies,
                    force=force,
                    norc=norc,
                    pre_release=pre_release,
                    include_doc=include_doc,
                    env_shebang=env_shebang,
                    install_dir=install_dir,
                    bindir=bindir or (f"{install_dir}/bin" if install_dir else None),
                )
            if upgrades:
                ctx.changed = True
                reasons.append(f"{len(upgrades)} package(s) to upgrade")
                yield GemInstallCommand(
                    packages=tuple(_gem_package_spec(pkg) for pkg in upgrades),
                    user_install=user_install,
                    bindir=bindir or (f"{install_dir}/bin" if install_dir else None),
                    gem_home=gem_home,
                    gem_path=gem_path,
                    gem_bin=gem_bin,
                    repository=repository,
                    build_flags=build_flags,
                    include_dependencies=include_dependencies,
                    force=force,
                    norc=norc,
                    pre_release=pre_release,
                    include_doc=include_doc,
                    env_shebang=env_shebang,
                    install_dir=install_dir,
                )
            if not to_install and not upgrades:
                reasons.append("all packages present")
        else:
            # Version-aware like pyinfra: a pinned request is removed only
            # when that version is installed. A bare name removes *all*
            # versions of that name (the ``-a`` flag), so it subsumes a pin
            # on the same name; pinned removals are one command each, since
            # ``--version`` is a whole-command flag. One entry per distinct
            # name (or name/version pair), in the order the request spelled
            # them -- the request sequence must stay deterministic.
            #
            # The queue is additionally *store-gated* (issue #120): the
            # listing above reads gem's whole GEM_PATH, but ``gem uninstall``
            # reaches less -- never a ``default:``-annotated gem of the Ruby
            # itself, and in the plain system scope only the store it mutates.
            # An RPM-provided gem on the GEM_PATH (the AlmaLinux 10
            # ``/usr/share/gems`` bundler) is therefore listed as installed yet
            # exits 1 with ``Gem::InstallError`` when removed, aborting the
            # whole teardown. What the uninstaller cannot reach is skipped with
            # a reason naming it, not queued to fail: that copy belongs to the
            # package manager or the Ruby, not to gem. The store is read the way
            # the user store already is -- the same listing with both variables
            # pinned -- and an explicit ``gem_home``/``gem_path`` request
            # relocates the listing itself, so those scopes need no second read.
            #
            # The pinned listing has to name the tree the command will really
            # write, so the ``GemHome`` read is asked of the identity the
            # request escalates to (issue #132): on Enterprise Linux the
            # distribution bakes an ``--install-dir=`` default option in for
            # root, and an unprivileged ``gem env home`` answers the RPM's own
            # directory instead. Gating on that wrong tree would skip the gems
            # gem installed and queue the RPM gem anyway -- the crash this gate
            # exists to prevent, plus a silent leftover.
            def store_view(entries: Iterable[GemPackageInfo]) -> dict[str, list[str]]:
                view: dict[str, list[str]] = {}
                for entry in entries:
                    if entry.get("default"):
                        continue
                    view.setdefault(entry["name"], []).append(entry["version"])
                return view

            removable = store_view(installed)
            if not user_install and gem_home is None and gem_path is None:
                home = await ctx.facts.get(
                    GemHome,
                    gem_bin=gem_bin,
                    sudo=ctx.sudo,
                    su=ctx.su,
                    doas=ctx.doas,
                )
                if home:
                    removable = store_view(
                        await ctx.facts.get(
                            GemPackages,
                            gem_home=home,
                            gem_path=home,
                            gem_bin=gem_bin,
                        )
                    )

            def is_removable(spec: str) -> bool:
                name, version = _split_version(spec)
                versions = removable.get(name)
                if versions is None:
                    return False
                return version is None or _pin_satisfied_by_any(version, versions)

            bare: list[str] = []
            pinned: list[tuple[str, str]] = []
            seen: set[str | tuple[str, str]] = set()
            skipped: list[str] = []
            for package in requested:
                name, version = _split_version(package)
                if not is_installed(package):
                    continue
                if not is_removable(package):
                    if name not in skipped:
                        skipped.append(name)
                    continue
                if version is None:
                    if name not in bare:
                        bare.append(name)
                    seen.add(name)
                elif name not in seen and (name, version) not in seen:
                    pinned.append((name, version))
                    seen.add((name, version))
            # A pin whose name is also requested bare rides the ``-a``
            # removal of the whole name.
            pinned = [pair for pair in pinned if pair[0] not in bare]
            removals = len(bare) + len(pinned)
            if removals:
                ctx.changed = True
                reasons.append(f"{removals} package(s) to remove")
                for name, version in pinned:
                    yield GemRemoveCommand(
                        names=(name,),
                        version=version,
                        user_install=user_install,
                        gem_home=gem_home,
                        gem_path=gem_path,
                        gem_bin=gem_bin,
                        force=force,
                        norc=norc,
                        install_dir=install_dir,
                    )
                if bare:
                    yield GemRemoveCommand(
                        names=tuple(bare),
                        user_install=user_install,
                        gem_home=gem_home,
                        gem_path=gem_path,
                        gem_bin=gem_bin,
                        force=force,
                        norc=norc,
                        install_dir=install_dir,
                    )
            else:
                reasons.append("no packages to remove")
            if skipped:
                reasons.append(
                    "not removable by gem (default or outside the writable "
                    f"store): {', '.join(skipped)}"
                )
    else:
        reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


__all__ = [
    "GemHome",
    "GemInstallCommand",
    "GemPackageInfo",
    "GemPackages",
    "GemRemoteVersions",
    "GemRemoveCommand",
    "GemUpdateCommand",
    "GemUserInstallDir",
    "packages",
]
