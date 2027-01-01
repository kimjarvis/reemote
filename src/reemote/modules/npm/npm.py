# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``npm`` module: facts and operations in one source.
#
# Fact side: ``NpmPackages`` reports the installed npm packages as
# ``NpmPackageInfo`` entries (package name plus the version npm reports),
# parsed from the JSON tree of ``npm ls -g --depth=0 --json`` -- or, when a
# ``directory`` is given, of that project's own ``npm ls --depth=0 --json``.
# ``NpmOutdated`` reports packages with pending updates from ``npm outdated``.
# Only the top-level (direct) dependencies are reported, because that is the
# tree depth ``npm install``/``npm uninstall`` mutate. Like every fact it is
# phase-unaware: its ``process`` coroutine just gathers the raw value.
#
# Operation side: ``npm.packages`` installs, updates or removes npm
# packages -- bare names or ``<pkg>=<version>`` pins -- globally or inside
# one project directory, through its ``NpmInstallCommand``/
# ``NpmUpdateCommand``/``NpmRemoveCommand`` descriptors, installs the
# dependencies declared in a manifest through ``NpmPackageJsonCommand``, or
# rebuilds a project from its lockfile through ``NpmCiCommand``.
# Operations are async generators that receive an ``OpContext``, await facts,
# set ``ctx.changed``/``ctx.reason``, and yield command descriptors; they
# never touch the host directly.

import json
import posixpath
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import Host

# --- Shared helpers ----------------------------------------------------------


def _split_version(package: str) -> tuple[str, str | None]:
    """Split ``pkg=version`` into ``(name, version)``; version is None if absent.

    The spelling is reemote's one user-facing pin format, shared with
      ``apt``/``dnf``/``apk`` (whose ``_split_version`` this is the copy of): split at the *last*
      ``=`` so a version string carrying ``=`` stays whole, and return both halves
      verbatim. A scoped name is unaffected -- ``@scope/name=1.2.3`` splits at the ``=``, not the
      ``/``. Pure and testable.

    Args:
        package (str): The ``package`` parameter.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


def _npm_package_spec(package: str) -> str:
    """Translate a ``<pkg>=<version>`` request into npm's ``<pkg>@<version>``.

    An unpinned name is returned verbatim, so ``@scope/name`` survives the translation
      untouched (it carries no ``=``) even though it carries an ``@``. Pure and
      testable.

    Args:
        package (str): The ``package`` parameter.
    """
    name, version = _split_version(package)
    return f"{name}@{version}" if version is not None else name


def _npm_split_spec(token: str) -> tuple[str, str | None]:
    """Split npm's ``<pkg>@<version>`` token into ``(name, version)``.

    The exact inverse of ``_npm_package_spec``, splitting at the *last* ``@`` the way npm itself
      reads a requirement argument -- and only when one follows the token's first
      character, because a scoped name begins with ``@``: ``@scope/name`` carries no version,
      ``@scope/name@1.2.3`` carries ``1.2.3``. ``SimulatedHost``'s npm seam uses it to record which name an
      ``npm install``/``npm uninstall`` token touches; the library's own comparison goes the other way,
      from the user-facing ``=`` pin.

    Args:
        token (str): The ``token`` parameter.
    """
    name, sep, version = token.rpartition("@")
    if not sep or not name:
        return token, None
    return name, version


# The glob metacharacters a pinned version may carry (``1.16.*``, the
# wildcard reemote's one user-facing pin spelling accepts, exactly as the
# ``apt``/``dnf``/``pip`` pins do). None of them can appear in a version npm
# reports (digits, letters and the ``.``/``-``/``+`` punctuation of a semver
# token), so a pin containing one is a pattern, never a literal version to
# compare (the ``apt.packages`` helpers for #41, ``dnf.packages``' for #80 and
# ``pip.packages``/``apk.packages``' for #81, mirrored here for issue #81's
# deferred language-manager follow-up).
_VERSION_GLOB_CHARS = "*?["


def _is_version_glob(pin: str) -> bool:
    """Whether a pinned version is a glob pattern (``1.16.*``) rather than a literal
      version.

    Bracket classes count as glob too, so ``1.16.[0-9]`` is read as the pattern it spells; a
      version npm reported carries none of the three.

    Args:
        pin (str): The ``pin`` parameter.
    """
    return any(char in pin for char in _VERSION_GLOB_CHARS)


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether one installed ``version`` satisfies a pinned ``pin``.

    A literal pin must appear verbatim (npm's original exact-match rule, the [`apt.packages`][reemote.modules.apt.apt.packages]
      one before); a glob pin is matched with ``fnmatch.fnmatchcase``, so ``1.16.*`` is satisfied by
      ``1.16.0``. Case-sensitive on purpose, since npm names and versions are. The wildcard
      is reemote's convention only -- npm resolves the (quoted) ``<pkg>@1.16.*`` token as a
      semver range itself -- so the gate just has to be *sufficiently* conservative,
      matching [`pip.packages`][reemote.modules.pip.pip.packages].

    Args:
        pin (str): The ``pin`` parameter.
        version (str): The ``version`` parameter.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a package's installed ``versions`` satisfies a ``pin``.

    The presence test [`npm.packages`][reemote.modules.npm.npm.packages] runs against the versions [`NpmPackages`][reemote.modules.npm.npm.NpmPackages] reports for a name: an
      installed version satisfying a wildcard pin makes the request present, which is
      what lets ``express=4.18.*`` converge on the second pass instead of reinstalling every run (,
      mirroring [`apt.packages`][reemote.modules.apt.apt.packages] #41, [`dnf.packages`][reemote.modules.dnf.dnf.packages] #80 and [`pip.packages`][reemote.modules.pip.pip.packages] #81).

    Args:
        pin (str): The ``pin`` parameter.
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


def _npm_env(prefix: str | None, unsafe_perm: bool) -> str:
    """The ``VAR=value`` assignments to place in front of an ``npm`` call.

    ``prefix`` renders as ``NPM_CONFIG_PREFIX``, ``unsafe_perm`` as ``NPM_CONFIG_UNSAFE_PERM=true`` -- the two environment variables
      Ansible's ``npm`` module task sets, which is how npm itself reads them. The value
      is ``shlex``-quoted, so a prefix path carrying a metacharacter cannot break out of
      the assignment. Returns the empty string when neither is requested, so callers can
      concatenate it unconditionally. Because an assignment only covers the command it
      precedes, this fragment must sit directly before ``npm`` -- after the ``cd`` in
      the project-directory form, not before it.

    Args:
        prefix (str | None): The ``prefix`` parameter.
        unsafe_perm (bool): The ``unsafe_perm`` parameter.
    """
    parts = []
    if prefix:
        parts.append(f"NPM_CONFIG_PREFIX={shlex.quote(prefix)}")
    if unsafe_perm:
        parts.append("NPM_CONFIG_UNSAFE_PERM=true")
    return "".join(f"{part} " for part in parts)


def _npm_executable(executable: str | None) -> str:
    """The shell token for npm's executable, defaulting to ``npm`` on PATH.

    Args:
        executable (str | None): The ``executable`` parameter.
    """
    return shlex.quote(executable) if executable else "npm"


def _npm_options(
    registry: str | None = None,
    ignore_scripts: bool = False,
    production: bool = False,
) -> str:
    """Render npm's registry and dependency-install controls.

    Args:
        registry (str | None, optional): The ``registry`` parameter. Defaults to None.
        ignore_scripts (bool, optional): The ``ignore_scripts`` parameter. Defaults to False.
        production (bool, optional): The ``production`` parameter. Defaults to False.
    """
    parts = []
    if ignore_scripts:
        parts.append("--ignore-scripts")
    if production:
        parts.append("--production")
    if registry:
        parts.extend(("--registry", shlex.quote(registry)))
    return "".join(f"{part} " for part in parts)


def _npm_invocation(
    verb: str,
    packages: tuple[str, ...] = (),
    directory: str | None = None,
    prefix: str | None = None,
    unsafe_perm: bool = False,
    executable: str | None = None,
    registry: str | None = None,
    ignore_scripts: bool = False,
    production: bool = False,
) -> str:
    """Build one ``npm`` invocation in the two scopes npm understands.

    ``directory=None`` is the global scope. The directory, executable, registry and every package
      token are ``shlex``-quoted; the environment fragment from ``_npm_env`` rides directly
      before the executable. Trailing package tokens are omitted when there are none, so
      a bare ``npm update`` stays bare.

    Args:
        verb (str): The ``verb`` parameter.
        packages (tuple[str, ...], optional): The ``packages`` parameter. Defaults to ().
        directory (str | None, optional): The ``directory`` parameter. Defaults to None.
        prefix (str | None, optional): The ``prefix`` parameter. Defaults to None.
        unsafe_perm (bool, optional): The ``unsafe_perm`` parameter. Defaults to False.
        executable (str | None, optional): The ``executable`` parameter. Defaults to None.
        registry (str | None, optional): The ``registry`` parameter. Defaults to None.
        ignore_scripts (bool, optional): The ``ignore_scripts`` parameter. Defaults to False.
        production (bool, optional): The ``production`` parameter. Defaults to False.
    """
    env = _npm_env(prefix, unsafe_perm)
    options = _npm_options(registry, ignore_scripts, production)
    command = f"{env}{_npm_executable(executable)} {verb}"
    if directory is None:
        invocation = f"{command} -g"
    else:
        invocation = f"cd {shlex.quote(directory)} && {command}"
    if options:
        invocation = f"{invocation} {options}"
    if not packages:
        return invocation.rstrip()
    package_args = " ".join(shlex.quote(package) for package in packages)
    return f"{invocation.rstrip()} {package_args}"


def _npm_json_object(output: Iterable[str]) -> dict[str, Any]:
    """Decode npm's first JSON object, ignoring surrounding warning output.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    text = "\n".join(output)
    start = text.find("{")
    if start == -1:
        return {}
    try:
        decoded, _end = json.JSONDecoder().raw_decode(text[start:])
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _environment_key(directory: str | None, prefix: str | None) -> str:
    """Key one npm scope in the simulated package store.

    npm keeps a separate tree per scope: the default global prefix, a global prefix
      relocated by ``NPM_CONFIG_PREFIX``, and each project directory. The key names the scope the fact
      reports and the commands mutate, so a simulated host can hold several independent
      trees and the fact seam, the mutators and [`npm.packages`][reemote.modules.npm.npm.packages] all agree on which one a request
      touches. Pure and testable.

    Args:
        directory (str | None): The ``directory`` parameter.
        prefix (str | None): The ``prefix`` parameter.
    """
    if directory is not None:
        return f"directory={directory}"
    return "global" if not prefix else f"global@{prefix}"


# --- Facts -------------------------------------------------------------------


class NpmPackageInfo(TypedDict):
    """``NpmPackageInfo`` response fields.

    Returned by [`NpmPackages`][reemote.modules.npm.npm.NpmPackages].

    Attributes:
        name (str): The package name exactly as npm spells it, scoped names included
            (``"@qwen-code/qwen-code"``, ``"node-sass"``).
        version (str): The installed version as npm reports it (``"0.8.2"``, ``"1.1.0-beta.4"``).

    Note: Implementation details
        One npm package at one version -- the entry of the [`NpmPackages`][reemote.modules.npm.npm.NpmPackages] fact. A TypedDict
          rather than a class instance: the answer is an ordinary name/version pair, so
          equality against a literal dict works and ``json.dumps`` serializes it directly --
          the ``PipPackageInfo``/``FlatpakPackageInfo`` convention of every package-list fact in this codebase.
          Unlike pip there is no name to normalize: npm package names are already
          lowercase and case-sensitive on the registry, so the reported name is the key
          npm printed.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One npm package at one version -- the entry of the ``NpmPackages``
    # fact. A TypedDict rather than a class instance: the answer is an
    # ordinary name/version pair, so equality against a literal dict works
    # and ``json.dumps`` serializes it directly -- the
    # ``PipPackageInfo``/``FlatpakPackageInfo`` convention of every
    # package-list fact in this codebase. Unlike pip there is no name to
    # normalize: npm package names are already lowercase and case-sensitive
    # on the registry, so the reported name is the key npm printed.

    name: str
    version: str


class NpmPackages:
    """The installed npm packages, as ``NpmPackageInfo`` entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directory` | <code>str &#124; None</code> | Optional project directory whose local npm tree is queried (`cd <directory> && ...`); `None` queries the global tree. | `None` |
    | `prefix` | <code>str &#124; None</code> | Optional npm global prefix passed as an `NPM_CONFIG_PREFIX=` environment variable; ignored for a project directory. | `None` |
    | `executable` | <code>str &#124; None</code> | Optional npm executable name or path; `None` runs `npm` from `PATH`. | `None` |
    | `registry` | <code>str &#124; None</code> | Optional registry URL passed as `--registry`. | `None` |

    **Commands:**

    ```bash
    npm ls -g --depth=0 --json
    ! test -d <directory> || (cd <directory> && npm ls --depth=0 --json)
    ```

    **Returns:**

    ``list[NpmPackageInfo]``

    ::: reemote.modules.npm.npm.NpmPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The JSON answer is the same one the issue's own workaround probes.
        reemote drops the stray ``-g`` so the fact always reports the environment the
          operation mutates, the rule the pip fact follows.
        ``npm ls`` also exits 1 when the tree has unmet dependencies; ``Host.run_shell`` is called
          with ``check=False``, so the exit status is ignored and the valid JSON on stdout is
          still parsed.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``[]`` when
          input is empty or unmatched, sorting results, deduplicating entries.
    """

    # The reemote shape of pyinfra's ``npm.NpmPackages`` fact, with a
    # different reader. pyinfra scrapes the box-drawing tree
    # ``npm list -g --depth=0`` prints with
    # ``^[└├]\─\─\s([a-zA-Z0-9\-]+)@([0-9\.]+)$``; reemote asks npm for
    # ``--json`` and walks the dependency map, because the tree regex cannot
    # express a scoped name (no ``@`` or ``/`` in its character class), an
    # npm version outside its ``[0-9.]+`` class (a prerelease such as
    # ``1.1.0-beta.4``, or ``next``), or a package name with a digit-only
    # segment, and the tree characters are locale- and version-dependent. The
    # JSON answer is the same one the issue's own workaround probes.
    #
    # Two deliberate deviations from pyinfra beyond the parser. First,
    # pyinfra's ``directory`` variant still runs ``npm list -g --depth=0``
    # inside the directory, so it reports the *global* tree while
    # ``npm install`` in that directory mutates the *project* tree -- the
    # fact and the operation never describe the same store. reemote drops the
    # stray ``-g`` so the fact always reports the environment the operation
    # mutates, the rule the pip fact follows. Second, pyinfra's
    # ``requires_command = "npm"`` silently yields its ``default = dict`` when
    # npm is missing; reemote runs the command bare, so a missing npm exits
    # 127 and surfaces as ``CommandNotFoundError`` -- an environment without
    # npm is an error the deployer hears about, not a silently empty fact.
    #
    # The ``! test -d ... ||`` guard is kept from pyinfra: a project
    # directory that does not exist yet answers ``[]`` (npm's ``cd`` failure
    # is swallowed) instead of a nonzero exit, which is the "nothing
    # installed here yet" answer the operation needs in order to install into
    # it. ``npm ls`` also exits 1 when the tree has unmet dependencies;
    # ``Host.run_shell`` is called with ``check=False``, so the exit status is
    # ignored and the valid JSON on stdout is still parsed.

    @classmethod
    def command(
        cls,
        directory: str | None = None,
        prefix: str | None = None,
        executable: str | None = None,
        registry: str | None = None,
    ) -> str:
        """Shell listing one npm scope's direct dependencies over SSH.

        ``--depth=0`` limits the tree to the packages installed *at* the scope -- transitive
          dependencies are npm's own business and no ``npm install``/``npm uninstall`` a deploy issues asks
          about -- and ``--json`` asks for the machine-readable answer ``parse`` walks. The
          ``prefix`` argument relocates the global tree through ``NPM_CONFIG_PREFIX``, so a host with several
          npm prefixes can be queried about the one the operation will mutate; it has no
          effect on the project-directory form, where the manifest fixes the tree. The
          directory and executable are ``shlex``-quoted.
        """
        env = _npm_env(prefix, False)
        options = _npm_options(registry=registry)
        command = f"{env}{_npm_executable(executable)} ls"
        if directory is None:
            return f"{command} -g --depth=0 --json {options}".rstrip()
        quoted = shlex.quote(directory)
        if options:
            return (
                f"! test -d {quoted} || (cd {quoted} && "
                f"{command} --depth=0 --json {options})"
            )
        return f"! test -d {quoted} || (cd {quoted} && {command} --depth=0 --json)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[NpmPackageInfo]:
        """Parse npm's JSON dependency tree into sorted, unique entries.

        The JSON document is the text from the first ``{`` onwards, so an npm warning
          line printed ahead of it is discarded; unparsable output reads as ``[]``. Only
          the top-level ``dependencies`` map contributes, since that is depth 0. An entry contributes
          its name and ``version`` unless it is not a mapping, is flagged ``missing`` (a declared
          dependency that is not installed, which npm reports with only ``required``), or carries
          no string version. A repeated name collapses into the entry seen last and the
          result is sorted by name. Empty output -- a bare prefix, a directory without a
          manifest, or a tree with no direct dependencies. Pure and testable.
        """
        decoded = _npm_json_object(output)
        dependencies = decoded.get("dependencies")
        if not isinstance(dependencies, dict):
            return []
        by_name: dict[str, str] = {}
        for name, entry in dependencies.items():
            if not isinstance(entry, dict) or entry.get("missing"):
                continue
            version = entry.get("version")
            if isinstance(version, str):
                by_name[str(name)] = version
        return [{"name": name, "version": by_name[name]} for name in sorted(by_name)]

    @classmethod
    async def process(
        cls,
        host: Host,
        directory: str | None = None,
        prefix: str | None = None,
        executable: str | None = None,
        registry: str | None = None,
    ) -> list[NpmPackageInfo]:
        npm_packages = getattr(host, "npm_packages", None)
        if npm_packages is not None:
            # SimulatedHost seam: the store maps an npm scope named by
            # ``_environment_key`` to that scope's name/version mapping, so a
            # simulated host can hold a global tree, a relocated-prefix tree
            # and any number of project trees at once. An absent scope is
            # simply nothing installed there. Copy each entry so callers never
            # mutate simulated state.
            store = npm_packages.get(_environment_key(directory, prefix), {})
            return [
                {"name": name, "version": version}
                for name, version in sorted(store.items())
            ]
        # Real transport: the JSON listing over asyncssh. ``check=False`` is
        # the default, so npm's exit 1 on an unmet dependency still hands
        # back its stdout.
        stdout = await host.run_shell(
            cls.command(directory, prefix, executable, registry)
        )
        return cls.parse(stdout.splitlines())


class NpmOutdatedInfo(TypedDict):
    """One installed npm package with a newer version available.

    Returned by [`NpmOutdated`][reemote.modules.npm.npm.NpmOutdated].

    Attributes:
        name (str): ``name`` field value.
        current (str): ``current`` field value.
        wanted (str): ``wanted`` field value.
        latest (str): ``latest`` field value.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    name: str
    current: str
    wanted: str
    latest: str


class NpmOutdated:
    """Installed npm packages with pending updates, from ``npm outdated``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directory` | <code>str &#124; None</code> | Optional project directory whose local npm tree is queried (`cd <directory> && ...`); `None` queries the global tree. | `None` |
    | `prefix` | <code>str &#124; None</code> | Optional npm global prefix passed as an `NPM_CONFIG_PREFIX=` environment variable; ignored for a project directory. | `None` |
    | `executable` | <code>str &#124; None</code> | Optional npm executable name or path; `None` runs `npm` from `PATH`. | `None` |
    | `registry` | <code>str &#124; None</code> | Optional registry URL passed as `--registry`. | `None` |

    **Commands:**

    ```bash
    npm outdated -g --json
    ! test -d <directory> || (cd <directory> && npm outdated --json)
    ```

    **Returns:**

    ``list[NpmOutdatedInfo]``

    ::: reemote.modules.npm.npm.NpmOutdatedInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. ``parse`` works by sorting results.
    """

    @classmethod
    def command(
        cls,
        directory: str | None = None,
        prefix: str | None = None,
        executable: str | None = None,
        registry: str | None = None,
    ) -> str:
        """Shell listing pending npm updates in the selected scope.

        """
        env = _npm_env(prefix, False)
        options = _npm_options(registry=registry)
        command = f"{env}{_npm_executable(executable)} outdated"
        if directory is None:
            return f"{command} -g --json {options}".rstrip()
        quoted = shlex.quote(directory)
        if options:
            return (
                f"! test -d {quoted} || (cd {quoted} && "
                f"{command} --json {options})"
            )
        return f"! test -d {quoted} || (cd {quoted} && {command} --json)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[NpmOutdatedInfo]:
        """Parse npm's outdated JSON object into sorted, complete entries.

        """
        decoded = _npm_json_object(output)
        entries: list[NpmOutdatedInfo] = []
        for name, value in decoded.items():
            if not isinstance(value, dict):
                continue
            current = value.get("current")
            wanted = value.get("wanted")
            latest = value.get("latest")
            if all(isinstance(item, str) for item in (current, wanted, latest)):
                entries.append(
                    {
                        "name": str(name),
                        "current": current,
                        "wanted": wanted,
                        "latest": latest,
                    }
                )
        return sorted(entries, key=lambda entry: entry["name"])

    @classmethod
    async def process(
        cls,
        host: Host,
        directory: str | None = None,
        prefix: str | None = None,
        executable: str | None = None,
        registry: str | None = None,
    ) -> list[NpmOutdatedInfo]:
        outdated = getattr(host, "npm_outdated", None)
        npm_packages = getattr(host, "npm_packages", None)
        if outdated is not None and npm_packages is not None:
            scope = _environment_key(directory, prefix)
            installed = npm_packages.get(scope, {})
            return [
                {
                    "name": name,
                    "current": installed[name],
                    "wanted": wanted,
                    "latest": latest,
                }
                for name, (wanted, latest) in sorted(outdated.get(scope, {}).items())
                if name in installed
            ]
        stdout = await host.run_shell(
            cls.command(directory, prefix, executable, registry)
        )
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class NpmInstallCommand(Command):
    """``npm install -g <packages>`` / ``cd <directory> && npm install <packages>``.

    The ``present=True`` direction of [`npm.packages`][reemote.modules.npm.npm.packages]. ``packages`` holds npm's own tokens -- bare names and
      ``<pkg>@<version>`` pins alike, translated from the request's ``<pkg>=<version>`` spelling by ``_npm_package_spec`` --
      and every token, like the project directory, is ``shlex``-quoted, so a metacharacter
      can never reach the remote shell unescaped. ``prefix`` and ``unsafe_perm`` render as the
      ``NPM_CONFIG_PREFIX``/``NPM_CONFIG_UNSAFE_PERM`` assignments immediately before ``npm``, the environment form
      Ansible's ``npm`` module uses.

    Yielded by [`packages`][reemote.modules.npm.npm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``, ``prefix``, ``unsafe_perm``, ``executable``, ``registry``, ``ignore_scripts``,
      ``production``.
    """

    packages: tuple[str, ...]
    directory: str | None = None
    prefix: str | None = None
    unsafe_perm: bool = False
    executable: str | None = None
    registry: str | None = None
    ignore_scripts: bool = False
    production: bool = False

    def shell(self) -> str:
        return _npm_invocation(
            "install",
            self.packages,
            directory=self.directory,
            prefix=self.prefix,
            unsafe_perm=self.unsafe_perm,
            executable=self.executable,
            registry=self.registry,
            ignore_scripts=self.ignore_scripts,
            production=self.production,
        )


@dataclass(frozen=True)
class NpmUpdateCommand(Command):
    """``npm update -g <packages>`` / ``cd <directory> && npm update <packages>``.

    The ``latest`` path of [`npm.packages`][reemote.modules.npm.npm.packages]. Token order, quoting and the environment rendering
      are exactly as on ``NpmInstallCommand``.

    Yielded by [`packages`][reemote.modules.npm.npm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``, ``prefix``, ``unsafe_perm``, ``executable``, ``registry``, ``ignore_scripts``,
      ``production``.
    """

    packages: tuple[str, ...]
    directory: str | None = None
    prefix: str | None = None
    unsafe_perm: bool = False
    executable: str | None = None
    registry: str | None = None
    ignore_scripts: bool = False
    production: bool = False

    def shell(self) -> str:
        return _npm_invocation(
            "update",
            self.packages,
            directory=self.directory,
            prefix=self.prefix,
            unsafe_perm=self.unsafe_perm,
            executable=self.executable,
            registry=self.registry,
            ignore_scripts=self.ignore_scripts,
            production=self.production,
        )


@dataclass(frozen=True)
class NpmRemoveCommand(Command):
    """``npm uninstall -g <packages>`` / ``cd <directory> && npm uninstall <packages>``.

    The ``present=False`` direction of [`npm.packages`][reemote.modules.npm.npm.packages]. ``packages`` carries bare *names* only: npm's ``uninstall``
      reads a ``<pkg>@<version>`` argument as a request for a package that a global tree never
      matches, answers ``up to date`` and removes nothing -- verified live on npm 8.19.4 and
      10.8.2, where ``npm uninstall -g left-pad@1.3.0`` leaves left-pad installed and the bare ``npm uninstall -g left-pad`` reports
      ``removed 1 package``. The version selector therefore stays in [`npm.packages`][reemote.modules.npm.npm.packages]' presence gate and never
      reaches this command, unlike ``NpmInstallCommand``, which does take the ``@`` token. npm's
      ``uninstall`` is non-interactive, so no answer flag is needed. Quoting and the
      environment rendering match ``NpmInstallCommand``.

    Yielded by [`packages`][reemote.modules.npm.npm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``, ``prefix``, ``unsafe_perm``, ``executable``, ``registry``.
    """

    packages: tuple[str, ...]
    directory: str | None = None
    prefix: str | None = None
    unsafe_perm: bool = False
    executable: str | None = None
    registry: str | None = None

    def shell(self) -> str:
        return _npm_invocation(
            "uninstall",
            self.packages,
            directory=self.directory,
            prefix=self.prefix,
            unsafe_perm=self.unsafe_perm,
            executable=self.executable,
            registry=self.registry,
        )


@dataclass(frozen=True)
class NpmPackageJsonCommand(Command):
    """``cd <dirname(path)> && npm install``: install a manifest's dependencies.

    The ``package_json`` direction of [`npm.packages`][reemote.modules.npm.npm.packages], Ansible's ``npm: path=`` form: npm reads the manifest
      itself, so the command names no packages and no fact gates it. The install runs in
      the directory that holds the manifest -- the parent of ``path`` as npm's own
      resolution finds it -- and the project scope means no ``-g``. A bare relative
      filename has no parent to change into, so its command is the plain ``npm install``. The
      manifest path, the prefix and both environment variables are ``shlex``-quoted where
      they are user data.

    Yielded by [`packages`][reemote.modules.npm.npm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``prefix``, ``unsafe_perm``, ``executable``, ``registry``, ``ignore_scripts``, ``production``.
    """

    path: str
    prefix: str | None = None
    unsafe_perm: bool = False
    executable: str | None = None
    registry: str | None = None
    ignore_scripts: bool = False
    production: bool = False

    def shell(self) -> str:
        env = _npm_env(self.prefix, self.unsafe_perm)
        options = _npm_options(self.registry, self.ignore_scripts, self.production)
        command = f"{env}{_npm_executable(self.executable)} install {options}".rstrip()
        directory = posixpath.dirname(self.path)
        if not directory:
            return command
        return f"cd {shlex.quote(directory)} && {command}"


@dataclass(frozen=True)
class NpmCiCommand(Command):
    """``cd <directory> && npm ci``: rebuild a project from its lockfile.

    Yielded by [`packages`][reemote.modules.npm.npm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``directory``, ``prefix``, ``unsafe_perm``, ``executable``, ``registry``, ``ignore_scripts``, ``production``.
    """

    directory: str
    prefix: str | None = None
    unsafe_perm: bool = False
    executable: str | None = None
    registry: str | None = None
    ignore_scripts: bool = False
    production: bool = False

    def shell(self) -> str:
        env = _npm_env(self.prefix, self.unsafe_perm)
        options = _npm_options(self.registry, self.ignore_scripts, self.production)
        command = f"{env}{_npm_executable(self.executable)} ci {options}".rstrip()
        return f"cd {shlex.quote(self.directory)} && {command}"


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    global_: bool = True,
    directory: str | None = None,
    prefix: str | None = None,
    unsafe_perm: bool = False,
    package_json: str | None = None,
    executable: str | None = None,
    registry: str | None = None,
    ignore_scripts: bool = False,
    production: bool = False,
    ci: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, update or remove npm packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages to
            ensure. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Versions can be pinned as ``<pkg>=<version>``, scoped names
            spelled ``@scope/name``. Defaults to None.
        present (bool, optional): Whether the packages should be installed. When
            false, a pinned ``<pkg>=<version>`` is removed only if an installed version satisfies
            the pin, and npm is given the bare package name -- its ``uninstall`` ignores a
            versioned token. Defaults to True.
        latest (bool, optional): Whether to update installed packages without a
            pinned version. Only packages whose [`NpmOutdated`][reemote.modules.npm.npm.NpmOutdated] wanted version differs from the
            current version are updated; an already-current package is a no-op. Defaults
            to False.
        global_ (bool, optional): Whether the packages live in npm's global prefix
            (``npm <verb> -g``) rather than one project directory. Named with a trailing
            underscore because ``global`` is a Python keyword. Defaults to True.
        directory (str | None, optional): The project directory to manage packages
            for; required when ``global_`` is false, forbidden when it is true. Defaults to
            None.
        prefix (str | None, optional): npm's global prefix, rendered as the ``NPM_CONFIG_PREFIX``
            command environment variable, so the fact and the commands address a
            relocated global tree. Defaults to None.
        unsafe_perm (bool, optional): Add ``NPM_CONFIG_UNSAFE_PERM=true`` to the command environment,
            letting npm run lifecycle scripts while running as root. Defaults to False.
        package_json (str | None, optional): Path of a package.json whose
            dependencies to install; the manifest is applied on every run, the operation
            is stateless for it. Defaults to None.
        executable (str | None, optional): npm executable to invoke, for example one
            installed by nvm. Defaults to None.
        registry (str | None, optional): Registry URL passed to npm as ``--registry``.
            Defaults to None.
        ignore_scripts (bool, optional): Pass ``--ignore-scripts`` to install, update and ci
            commands. Defaults to False.
        production (bool, optional): Pass ``--production`` to install, update and ci
            commands, excluding development dependencies. Defaults to False.
        ci (bool, optional): Run ``npm ci`` in ``directory`` from package-lock.json. Requires
            ``global_=False`` and cannot be combined with ``packages``, ``package_json`` or ``latest``. Always
            reports a change because npm ci rebuilds node_modules. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    npm <verb> -g
    npm ci
    ```

    Generated npm package commands.

    Descriptor types yielded on changes: ``NpmCiCommand``, ``NpmPackageJsonCommand``, ``NpmInstallCommand``, ``NpmUpdateCommand``, ``NpmRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, npm

        # Install packages globally; a `<pkg>=<version>` pin is translated to
        # npm's own `<pkg>@<version>`. A root-owned global prefix needs
        # escalation.
        # -> npm install -g eslint typescript@5.3.3
        yield op(
            npm.packages,
            name="Install linting tools",
            packages=("eslint", "typescript=5.3.3"),
            sudo=True,
        )

        # Remove packages (present=False). A pin decides whether the name is
        # removed, but npm is handed the bare name -- its uninstall ignores a
        # versioned token -> npm uninstall -g bower
        yield op(
            npm.packages,
            name="Remove bower",
            packages=("bower=1.8.8",),
            present=False,
            sudo=True,
        )

        # Update installed, unpinned packages -> npm update -g webpack
        yield op(
            npm.packages,
            name="Update webpack",
            packages=("webpack",),
            latest=True,
            sudo=True,
        )

        # Manage a project directory instead of the global prefix; owned by the
        # login user, so no escalation.
        # -> cd /srv/app && npm install @vue/cli
        yield op(
            npm.packages,
            name="Install a project dependency",
            packages=("@vue/cli",),
            global_=False,
            directory="/srv/app",
        )

        # Install the dependencies declared in a manifest (stateless, runs every
        # time) -> cd /srv/app && npm install
        yield op(
            npm.packages,
            name="Install manifest dependencies",
            package_json="/srv/app/package.json",
        )

        # Rebuild a project from its lockfile -> cd /srv/app && npm ci
        yield op(
            npm.packages,
            name="Install locked dependencies",
            global_=False,
            directory="/srv/app",
            ci=True,
            ignore_scripts=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NpmPackages`][reemote.modules.npm.npm.NpmPackages], [`NpmOutdated`][reemote.modules.npm.npm.NpmOutdated].
        Early-return gates skip yielding when ``ci`` or ``versions is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``NpmCiCommand`` then ``NpmPackageJsonCommand`` then ``NpmInstallCommand``
          then ``NpmUpdateCommand`` then ``NpmRemoveCommand``) and their ``shell()``/``transfer()`` methods render command
          lines when the driver materializes the plan, so value validation inside
          ``shell()`` fires at render time. Requests elevate command execution with
          ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``npm.packages`` parity, extended to the surface the Ansible
    # ``npm`` module needs (issue #40).
    #
    # The ``NpmPackages`` fact supplies the installed versions, so a pinned
    # ``<pkg>=<version>`` is present when an installed version satisfies the
    # pin -- a literal pin verbatim, a glob pin (``express=4.18.*``) matched
    # by ``fnmatch`` (``_pin_satisfied_by_any``, issue #81, mirroring
    # ``apt.packages`` #41, ``dnf.packages`` #80 and ``pip.packages`` #81; a
    # wildcard pin is still a pin, so ``latest`` never upgrades it) -- and
    # ``latest`` is gated on ``NpmOutdated``: only installed, unpinned names
    # whose ``wanted`` version differs from ``current`` are passed to ``npm
    # update``. A newer ``latest`` outside a project's manifest range is not an
    # available update. This replaces the baseline's unconditional update with
    # Ansible's idempotent ``state=latest`` behavior.
    #
    # The user-facing pin is reemote's shared ``<pkg>=<version>`` spelling,
    # translated to npm's ``<pkg>@<version>`` for the install and update
    # commands by ``_npm_package_spec`` -- the ``dnf`` ``pkg-version``
    # translation precedent. pyinfra's own ``<pkg>@<version>`` spelling is
    # therefore not accepted as input, and the removal direction needs no
    # translation at all: it strips the pin and keeps the name.
    #
    # ``package_json`` is stateless: like Ansible's ``npm: path=`` form it
    # always yields its command and never compares against installed state,
    # because resolving a manifest's semver ranges would need npm's own
    # solver, and it is yielded *before* any package command, mirroring pip's
    # ``requirements`` position.
    #
    # ``prefix`` and ``unsafe_perm`` are the two environment variables
    # Ansible's task sets that npm itself reads. ``executable`` and ``registry``
    # select the npm binary and registry for both fact reads and mutations.
    # Ansible's third environment variable, ``NODE_PATH``, is deliberately out
    # of scope: it steers Node's *runtime* module resolution, not what
    # ``npm install`` records as installed, so it changes neither the fact's
    # answer nor any command's effect. npm's ``--userconfig`` and ``--cache``
    # knobs are dropped for the same reason -- no package is installed or
    # removed by them.
    #
    # ``global_`` and ``directory`` are one mutually-exclusive scope choice,
    # validated up front because both are static request arguments -- raising
    # ``ValueError`` here cannot make the two phases disagree. Root-owning a
    # global prefix needs escalation, so flag such requests ``sudo=True``; a
    # project directory owned by the login user does not. ``**kwargs`` absorbs
    # pyinfra's global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``/``doas``).
    if ci:
        if global_ or directory is None:
            raise ValueError("npm.packages ci=True requires global_=False and directory")
        if packages is not None or package_json is not None or latest or not present:
            raise ValueError(
                "npm.packages ci=True cannot be combined with packages, package_json, "
                "latest or present=False"
            )
        ctx.changed = True
        ctx.reason = f"npm ci in {directory}"
        yield NpmCiCommand(
            directory=directory,
            prefix=prefix,
            unsafe_perm=unsafe_perm,
            executable=executable,
            registry=registry,
            ignore_scripts=ignore_scripts,
            production=production,
        )
        return
    if global_ and directory is not None:
        raise ValueError(
            "npm.packages takes directory only when global_=False: a global "
            "install goes into npm's prefix, not a project directory"
        )
    if not global_ and directory is None:
        raise ValueError(
            "npm.packages with global_=False needs the directory whose "
            "package.json to manage"
        )

    reasons: list[str] = []

    # The manifest direction first, always: it is stateless, so the command is
    # yielded on every run.
    if package_json is not None:
        if not present:
            raise ValueError(
                "npm.packages cannot remove a package_json: npm installs a "
                "manifest but has no uninstall-from-manifest form"
            )
        ctx.changed = True
        reasons.append(f"package.json {package_json} to install")
        yield NpmPackageJsonCommand(
            path=package_json,
            prefix=prefix,
            unsafe_perm=unsafe_perm,
            executable=executable,
            registry=registry,
            ignore_scripts=ignore_scripts,
            production=production,
        )

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if requested:
        # The scope the fact reads and the commands mutate are one scope:
        # npm's global prefix (optionally relocated by ``prefix``) or the
        # named project directory.
        scope = None if global_ else directory
        installed = await ctx.facts.get(
            NpmPackages,
            directory=scope,
            prefix=prefix,
            executable=executable,
            registry=registry,
        )
        # The fact reports one entry per installed name; group the versions
        # by name so the lookups below read as the version-list comparison
        # ``ensure_packages`` does.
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
            # ``latest``: installed, unpinned packages are update candidates,
            # but only those whose ``wanted`` version differs from ``current``
            # are upgraded. ``npm outdated`` also reports a newer ``latest``
            # outside a project's manifest range, where ``npm update`` is a no-op.
            to_upgrade: tuple[str, ...] = ()
            upgrades: dict[str, NpmOutdatedInfo] = {}
            if latest:
                installed_unpinned = tuple(
                    pkg
                    for pkg in requested
                    if _split_version(pkg)[1] is None and is_installed(pkg)
                )
                if installed_unpinned:
                    upgrades = {
                        entry["name"]: entry
                        for entry in await ctx.facts.get(
                            NpmOutdated,
                            directory=scope,
                            prefix=prefix,
                            executable=executable,
                            registry=registry,
                        )
                    }
                    to_upgrade = tuple(
                        pkg
                        for pkg in installed_unpinned
                        if pkg in upgrades
                        and upgrades[pkg]["current"] != upgrades[pkg]["wanted"]
                    )
            if to_install:
                ctx.changed = True
                reasons.append(f"{len(to_install)} package(s) to install")
                yield NpmInstallCommand(
                    packages=tuple(_npm_package_spec(pkg) for pkg in to_install),
                    directory=scope,
                    prefix=prefix,
                    unsafe_perm=unsafe_perm,
                    executable=executable,
                    registry=registry,
                    ignore_scripts=ignore_scripts,
                    production=production,
                )
            if to_upgrade:
                ctx.changed = True
                jumps = ", ".join(
                    f"{pkg}: {upgrades[pkg]['current']} -> {upgrades[pkg]['wanted']}"
                    for pkg in to_upgrade
                )
                reasons.append(f"{len(to_upgrade)} package(s) to upgrade ({jumps})")
                yield NpmUpdateCommand(
                    packages=tuple(_npm_package_spec(pkg) for pkg in to_upgrade),
                    directory=scope,
                    prefix=prefix,
                    unsafe_perm=unsafe_perm,
                    executable=executable,
                    registry=registry,
                    ignore_scripts=ignore_scripts,
                    production=production,
                )
            if not to_install and not to_upgrade:
                reasons.append("all packages present")
        else:
            # Version-aware gate, bare-name token: a pin is removed only when
            # an installed version satisfies it, but npm gets the name alone,
            # because ``npm uninstall`` ignores a ``<pkg>@<version>`` argument
            # -- it answers ``up to date`` and leaves the package installed,
            # verified live on npm 8.19.4 and 10.8.2. One name per package:
            # npm drops the whole package whatever selector rode with it, so a
            # request naming one package twice contributes once -- the name
            # the request spelled first.
            to_remove = tuple(
                dict.fromkeys(
                    _split_version(package)[0]
                    for package in requested
                    if is_installed(package)
                )
            )
            if to_remove:
                ctx.changed = True
                reasons.append(f"{len(to_remove)} package(s) to remove")
                yield NpmRemoveCommand(
                    packages=to_remove,
                    directory=scope,
                    prefix=prefix,
                    unsafe_perm=unsafe_perm,
                    executable=executable,
                    registry=registry,
                )
            else:
                reasons.append("no packages to remove")
    else:
        if not reasons:
            reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


__all__ = [
    "NpmCiCommand",
    "NpmInstallCommand",
    "NpmOutdated",
    "NpmOutdatedInfo",
    "NpmPackageInfo",
    "NpmPackageJsonCommand",
    "NpmPackages",
    "NpmRemoveCommand",
    "NpmUpdateCommand",
    "packages",
]
