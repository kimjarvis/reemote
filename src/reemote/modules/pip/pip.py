# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``pip`` module: facts and operations in one source.
#
# Fact side: ``PipPackages`` reports the installed pip packages as
# ``PipPackageInfo`` entries (PEP 503-normalized name plus the version
# ``pip freeze`` prints), parsed from the ``<name>==<version>`` rows of
# ``<pip> freeze --all``, one entry per installed name. Like every fact it is
# phase-unaware: its ``process`` coroutine just gathers the raw value.
#
# Operation side: ``pip.packages`` installs, upgrades, force-reinstalls or
# removes pip packages -- bare names, PEP 508 requirements (exact/wildcard
# ``==`` pins, compound ranges, exclusions and compatible releases) or a
# requirements file -- through its ``PipInstallCommand``/
# ``PipUpgradeCommand``/``PipForceReinstallCommand``/``PipRemoveCommand``/
# ``PipRequirementsCommand`` descriptors, and
# ``pip.virtualenv``/``pip.venv`` create, reconcile or remove Python
# virtualenvs through the ``PipVenvCreateCommand``/``PipVenvRemoveCommand``
# descriptors, reading the private ``_VirtualenvPython`` probe and the
# public ``server.PythonVersion`` fact. Operations are
# async generators that receive an ``OpContext``, await facts, set
# ``ctx.changed``/``ctx.reason``, and yield command descriptors; they never
# touch the host directly.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, ClassVar, TypedDict

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion

from ...commands import Command
from ...core import OpContext
from ...hosts import Host
from ..server.server import PythonVersion, PythonVersionInfo

# --- Shared helpers ----------------------------------------------------------

#: The characters that begin a PEP 508 requirement name: letters, digits and
#: the ``-``, `_`, `.` and `+` punctuation a name may carry. The token run of
#: this class extracts the bare name out of any spec, pinned or not.
_NAME_TOKEN_REGEX = re.compile(r"^[A-Za-z0-9._+\-]+")

#: Pip inputs that are not named PEP 508 requirements: supported URI/VCS
#: schemes, filesystem paths and command-line options. Only these retain the
#: legacy fallback when ``Requirement`` cannot parse them; malformed named
#: requirements must surface as errors rather than becoming name-only checks.
_PIP_OPTION_PREFIX_REGEX = re.compile(r"^-")
_PIP_PATH_PREFIX_REGEX = re.compile(r"^[./~]")
_PIP_URI_SCHEME_REGEX = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_PIP_DIRECT_URI_PREFIXES = ("http://", "https://", "ftp://", "file:")
_PIP_VCS_URI_PREFIXES = (
    "git+http://",
    "git+https://",
    "git+ssh://",
    "git+git://",
    "git+file://",
    "hg+http://",
    "hg+https://",
    "hg+ssh://",
    "hg+static-http://",
    "hg+file://",
    "svn+http://",
    "svn+https://",
    "svn+ssh://",
    "svn+svn://",
    "svn+svn+ssh://",
    "bzr+http://",
    "bzr+https://",
    "bzr+ssh://",
    "bzr+sftp://",
    "bzr+ftp://",
    "bzr+file://",
    "bzr+lp:",
)
_PIP_SUPPORTED_URI_PREFIXES = _PIP_DIRECT_URI_PREFIXES + _PIP_VCS_URI_PREFIXES
_PIP_WINDOWS_PATH_REGEX = re.compile(r"^[A-Za-z]:")
_PIP_PATH_SEPARATOR_REGEX = re.compile(r"[/\\]")
_REQUIREMENT_SYNTAX_REGEX = re.compile(r"[\[\]<>=!~;@]")


def _has_supported_uri_scheme(token: str) -> bool:
    """Whether a token starts with a URI prefix pip can resolve.

    Args:
        token (str): The ``token`` parameter.
    """
    return token.lower().startswith(_PIP_SUPPORTED_URI_PREFIXES)


def _is_uri_or_path_input(spec: str) -> bool:
    """Whether a token is a supported URI/VCS reference or filesystem path.

    Args:
        spec (str): The ``spec`` parameter.
    """
    token = spec.lstrip()
    if _PIP_WINDOWS_PATH_REGEX.match(token):
        return True
    if _PIP_URI_SCHEME_REGEX.match(token):
        return _has_supported_uri_scheme(token)
    if _PIP_PATH_PREFIX_REGEX.match(token):
        return True
    separator = _PIP_PATH_SEPARATOR_REGEX.search(token)
    return (
        separator is not None
        and _REQUIREMENT_SYNTAX_REGEX.search(token[: separator.start()]) is None
    )


def _is_non_requirement_pip_input(spec: str) -> bool:
    """Whether an invalid requirement token is another pip-accepted input form.

    Args:
        spec (str): The ``spec`` parameter.
    """
    token = spec.lstrip()
    return _PIP_OPTION_PREFIX_REGEX.match(token) is not None or _is_uri_or_path_input(
        token
    )


def _normalize_name(name: str) -> str:
    """The PEP 503-normalized form of a pip package name.

    PEP 503 declares ``-``, ``_`` and ``.`` equivalent separators and the name
      case-insensitive, so ``Zope.Interface``, ``zope-interface`` and ``zope.interface`` are one package. The
      normalization collapses runs of separators to a single ``-`` and lowercases;
      both ``PipPackages.parse`` and [`pip.packages`][reemote.modules.pip.pip.packages] compare through this one helper, so a request's spelling
      and the ``pip freeze`` row always meet in the same form.

    Args:
        name (str): The ``name`` parameter.
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def _split_pin(spec: str) -> tuple[str, str | None]:
    """Legacy fallback split for inputs that are not PEP 508 requirements.

    PEP 508 parsing is the primary path. This fallback keeps URLs, local paths and
      other pip-accepted non-requirement tokens usable without interpreting their
      version syntax for legacy helper callers. The operation itself does not use
      name-only fallback to prove these inputs installed; it passes them through to pip.

    Args:
        spec (str): The ``spec`` parameter.
    """
    name, sep, version = spec.partition("==")
    if sep:
        return name, version
    match = _NAME_TOKEN_REGEX.match(spec)
    return (match.group(), None) if match else (spec, None)


def _parse_requirement(spec: str) -> Requirement | None:
    """Parse a named PEP 508 requirement, or return None for other pip inputs.

    Direct references are valid PEP 508 too, but their installed distribution identity
      cannot be recovered from the URL here. Their URL must still be a supported URI/VCS
      reference or filesystem path. They retain the legacy fallback rather than being
      treated as ordinary named requirements. URLs, paths and pip options that are not
      requirement grammar retain that same fallback; malformed named requirements raise
      ``ValueError``. Markers are deliberately not evaluated: this predicate answers whether
      the named distribution is installed at a satisfying version, leaving target
      environment selection to pip.

    Args:
        spec (str): The ``spec`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    try:
        requirement = Requirement(spec)
    except InvalidRequirement as exc:
        if _is_non_requirement_pip_input(spec):
            return None
        raise ValueError(f"invalid PEP 508 requirement: {spec!r}") from exc
    if requirement.url is not None:
        if not _is_uri_or_path_input(requirement.url):
            raise ValueError(f"invalid PEP 508 requirement: {spec!r}")
        return None
    return requirement


def _requirement_name(spec: str) -> str:
    """The distribution name used for named-requirement lookup and removal.

    Args:
        spec (str): The ``spec`` parameter.
    """
    requirement = _parse_requirement(spec)
    return requirement.name if requirement is not None else _split_pin(spec)[0]


def _has_version_constraint(spec: str) -> bool:
    """Whether a token constrains its version rather than naming only a package.

    Args:
        spec (str): The ``spec`` parameter.
    """
    requirement = _parse_requirement(spec)
    if requirement is not None:
        return bool(requirement.specifier)
    return _split_pin(spec)[1] is not None


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether an installed version satisfies an exact or wildcard PEP 440 pin.

    PEP 440 equality normalizes equivalent spellings (``1.16`` equals ``1.16.0``) and
      defines ``==1.16.*`` as a prefix match that also accepts a bare ``1.16``. Invalid
      installed versions never satisfy a constraint.

    Args:
        pin (str): The ``pin`` parameter.
        version (str): The ``version`` parameter.
    """
    try:
        return SpecifierSet(f"=={pin}").contains(version, prereleases=True)
    except (InvalidSpecifier, InvalidVersion):
        return False


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any installed version satisfies a pinned ``pin``.

    Args:
        pin (str): The ``pin`` parameter.
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


def _requirement_satisfied_by(spec: str, version: str) -> bool:
    """Whether one installed version satisfies a package requirement token.

    Named PEP 508 requirements use their complete specifier set, including compound
      ranges, exclusions, compatible releases and wildcard pins. A non-requirement pip
      input uses the legacy exact-pin/name-only fallback; a malformed named requirement
      raises ``ValueError``.

    Args:
        spec (str): The ``spec`` parameter.
        version (str): The ``version`` parameter.
    """
    requirement = _parse_requirement(spec)
    if requirement is None:
        pin = _split_pin(spec)[1]
        return pin is None or _pin_satisfied_by(pin, version)
    if not requirement.specifier:
        return True
    try:
        return requirement.specifier.contains(version, prereleases=True)
    except InvalidVersion:
        return False


# --- Facts -------------------------------------------------------------------


class PipPackageInfo(TypedDict):
    """``PipPackageInfo`` response fields.

    Returned by [`PipPackages`][reemote.modules.pip.pip.PipPackages].

    Attributes:
        name (str): The PEP 503-normalized package name (``"zope-interface"`` for whatever
            spelling ``pip freeze`` printed).
        version (str): The installed version exactly as ``pip freeze`` printed it (``"2.31.0"``,
            ``"1.0.0.post1"``, ``"2024.2-1"``).

    Note: Implementation details
        One pip package at one version -- the entry of the [`PipPackages`][reemote.modules.pip.pip.PipPackages] fact. A TypedDict
          rather than a class instance: the answer is an ordinary name/version pair, so
          equality against a literal dict works and ``json.dumps`` serializes it directly --
          the ``ApkPackageVersion``/``FlatpakPackageInfo`` convention of every package-list fact in this codebase.
          The name is normalized at parse time because comparison is normalized (see
          ``_normalize_name``); the version stays verbatim, since pip has no canonical version
          spelling to normalize to.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One pip package at one version -- the entry of the ``PipPackages``
    # fact. A TypedDict rather than a class instance: the answer is an
    # ordinary name/version pair, so equality against a literal dict works
    # and ``json.dumps`` serializes it directly -- the
    # ``ApkPackageVersion``/``FlatpakPackageInfo`` convention of every
    # package-list fact in this codebase. The name is normalized at parse
    # time because comparison is normalized (see ``_normalize_name``); the
    # version stays verbatim, since pip has no canonical version spelling to
    # normalize to.

    name: str
    version: str


class PipPackages:
    """The installed pip packages, as ``PipPackageInfo`` entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `pip` | `str` | Executable name or path of the pip CLI to query; passed as a shlex-quoted token to `pip freeze --all`. | `'pip'` |

    **Commands:**

    ```bash
    <pip> freeze --all
    ```

    **Returns:**

    ``list[PipPackageInfo]``

    ::: reemote.modules.pip.pip.PipPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The ``pip`` argument selects the environment -- a bare ``pip``/``pip3`` on the
          PATH or the ``bin/pip`` of a virtualenv -- and defaults to ``"pip"``; [`pip.packages`][reemote.modules.pip.pip.packages]
          threads its own ``pip`` option through so the fact always reports the
          environment the operation mutates.
        The name is PEP 503-normalized in ``parse`` because the comparison below is
          normalized; simulated state must therefore key the seam store by the
          normalized name too. Editable ``-e ...`` and ``@ url`` rows match nothing: and are
          skipped.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``PACKAGE_REGEX``,
          sorting results, deduplicating entries.
    """

    # The reemote shape of pyinfra's ``pip.PipPackages`` fact. The ``pip``
    # argument selects the environment -- a bare ``pip``/``pip3`` on the PATH
    # or the ``bin/pip`` of a virtualenv -- and defaults to ``"pip"``;
    # ``pip.packages`` threads its own ``pip`` option through so the fact
    # always reports the environment the operation mutates. pyinfra's
    # ``--all`` is kept: without it ``pip freeze`` hides pip, setuptools and
    # wheel, and an operation managing those names would never see them
    # installed.
    #
    # Two deliberate deviations from pyinfra. pyinfra returns a
    # ``dict[str, list[str]]``; reemote reports sorted, unique
    # ``PipPackageInfo`` entries -- the deterministic, JSON-printable
    # answer shape every package-list fact here uses (the
    # ``ApkInstalledPackages`` precedent). And pyinfra gates the fact on its
    # ``requires_command`` (no pip, no command, silently an empty dict);
    # reemote runs the command bare, so a missing pip exits 127 and surfaces
    # as ``CommandNotFoundError`` -- an environment without pip is an error
    # the deployer hears about, not a silently empty fact. The name is PEP
    # 503-normalized in ``parse`` because the comparison below is
    # normalized; simulated state must therefore key the seam store by the
    # normalized name too.

    #: One ``pip freeze`` row: the ``<name>==<version>`` token pyinfra's
    #: ``PIP_REGEX`` matches, name group over the PEP 503 name characters and
    #: version group over the digits/dots lead plus the lowercase
    #: alnum/dash suffix (``1.0.0.post1`` splits as digits ``1.0.0.``, suffix
    #: ``post1``; ``21.0-Omega`` fails the lowercase class and is skipped, as
    #: pyinfra skips it). Editable ``-e ...`` and ``@ url`` rows match nothing
    #: and are skipped.
    PACKAGE_REGEX: ClassVar[re.Pattern[str]] = re.compile(
        r"^([a-zA-Z0-9_\-\+\.]+)==([0-9\.]+[a-z0-9\-]*)$"
    )

    @classmethod
    def command(cls, pip: str = "pip") -> str:
        """Shell listing ``pip``'s environment over SSH.

        ``<pip> freeze --all`` prints one ``<name>==<version>`` row per installed distribution, system packages
          included. The ``pip`` executable is ``shlex``-quoted, so a virtualenv path carrying
          a metacharacter cannot break out of the argument.
        """
        return f"{shlex.quote(pip)} freeze --all"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[PipPackageInfo]:
        """Parse ``pip freeze`` rows into sorted, unique entries.

        Only lines matching ``PACKAGE_REGEX`` contribute; each contributes one ``PipPackageInfo`` whose ``name``
          is the row's name normalized via ``_normalize_name`` and whose ``version`` is the printed version
          verbatim. A repeated name collapses into the entry seen last, and the result is
          sorted by name. Empty output -- a bare environment, or one whose rows all fail the
          regex -- reads as ``[]``. Pure and testable.
        """
        by_name: dict[str, str] = {}
        for line in output:
            match = cls.PACKAGE_REGEX.match(line.strip())
            if match:
                by_name[_normalize_name(match.group(1))] = match.group(2)
        return [{"name": name, "version": by_name[name]} for name in sorted(by_name)]

    @classmethod
    async def process(cls, host: Host, pip: str = "pip") -> list[PipPackageInfo]:
        pip_packages = getattr(host, "pip_packages", None)
        if pip_packages is not None:
            # SimulatedHost seam: the store is one mapping of normalized
            # name to version -- one environment, whatever executable the
            # caller named -- keyed exactly as ``parse`` keys its answer, so
            # simulated state must use the normalized form. Copy each entry
            # so callers never mutate simulated state.
            return [
                {"name": name, "version": version}
                for name, version in sorted(pip_packages.items())
            ]
        # Real transport: freeze the environment over asyncssh.
        stdout = await host.run_shell(cls.command(pip))
        return cls.parse(stdout.splitlines())


class _VirtualenvPython:
    # Private, module-local probe: the version of an *already-created*
    # virtualenv's own interpreter, or None when there is no runnable
    # ``bin/python`` under the path. The tolerant counterpart of the
    # public, strict ``server.PythonVersion`` (which requires the named
    # interpreter to exist): ``pip.virtualenv``/``pip.venv`` must ask
    # whether a tree is a working virtualenv and answer "no, create it"
    # rather than hear ``CommandNotFoundError`` -- a missing virtualenv is
    # the normal first run, not an error. Kept private and in-namespace on
    # purpose, like gpg's ``_KeyringFileExists``: existence of the venv and
    # the version of its interpreter are one question, not two, and only
    # this module asks it.
    #
    # Only ``HostConnectionError`` escapes: the ``{ ... ; } || true`` guard
    # swallows the failed ``test -x`` and a non-runnable or broken
    # interpreter, and unparsable (or empty) output reads as None. Two
    # deliberate deviations from pyinfra, whose existence check is a
    # ``files.File`` fact on ``<path>/bin/activate``: the probe keys on the
    # runnable ``bin/python`` instead, because the same guarded shell must
    # also read the interpreter's version -- an activate file that exists
    # next to a deleted interpreter is a broken virtualenv, not a
    # converged one.

    """Read the ``_VirtualenvPython`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the virtualenv root containing `bin/python`. | <em>required</em> |

    **Returns:**

    ``PythonVersionInfo`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """
    @classmethod
    def command(cls, path: str) -> str:
        """Guarded shell asking ``<path>/bin/python`` for its version.

        ``test -x`` and the interpreter run inside one brace group whose failure is swallowed
          by ``|| true``, so the command always exits 0 and prints the dotted triple only when a
          working interpreter is there. The path is ``shlex``-quoted.
        """
        interpreter = f"{shlex.quote(path)}/bin/python"
        return (
            f"{{ test -x {interpreter} && {interpreter} "
            f"-c {shlex.quote(PythonVersion.VERSION_SNIPPET)} ; }} || true"
        )

    @classmethod
    async def process(cls, host: Host, path: str) -> PythonVersionInfo | None:
        virtualenvs = getattr(host, "virtualenv_python_versions", None)
        if virtualenvs is not None:
            # SimulatedHost seam: the store maps a virtualenv path to the
            # version its ``bin/python`` reports; an absent path is simply
            # no virtualenv there, not an error to raise. Copy the entry so
            # callers never mutate simulated state.
            entry = virtualenvs.get(path)
            return dict(entry) if entry is not None else None
        # Real transport: the guarded probe over asyncssh. Anything the
        # snippet cannot answer -- no interpreter, unrunnable, garbage
        # output -- reads as no virtualenv.
        stdout = await host.run_shell(cls.command(path))
        try:
            return PythonVersion.parse(stdout.splitlines())
        except ValueError:
            return None


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class PipInstallCommand(Command):
    """``<pip> install [extra_args] <packages>``: install packages.

    The ``present=True`` direction of [`pip.packages`][reemote.modules.pip.pip.packages]. The pip executable and every package token --
      bare names, ``<pkg>==<version>`` pins and wildcard pins (``six==1.16.*``, whose ``*`` PEP 440
      resolves itself) alike -- are shell-quoted, so a metacharacter can never reach the
      remote shell unescaped.

    Yielded by [`packages`][reemote.modules.pip.pip.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pip``, ``packages``, ``extra_args``.
    """

    pip: str
    packages: tuple[str, ...]
    extra_args: str | None = None

    def shell(self) -> str:
        parts = [shlex.quote(self.pip), "install"]
        if self.extra_args:
            parts.append(self.extra_args)
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class PipUpgradeCommand(Command):
    """``<pip> install [extra_args] --upgrade <packages>``: upgrade packages.

    The ``latest`` upgrade path of [`pip.packages`][reemote.modules.pip.pip.packages]. Token order is pip's own: the flag sits
      between the extra arguments and the package names. Names are shell-quoted and
      ``extra_args`` is appended unquoted exactly as on ``PipInstallCommand``.

    Yielded by [`packages`][reemote.modules.pip.pip.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pip``, ``packages``, ``extra_args``.
    """

    pip: str
    packages: tuple[str, ...]
    extra_args: str | None = None

    def shell(self) -> str:
        parts = [shlex.quote(self.pip), "install"]
        if self.extra_args:
            parts.append(self.extra_args)
        parts.append("--upgrade")
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class PipForceReinstallCommand(Command):
    """``<pip> install [extra_args] --force-reinstall <packages>``: reinstall packages.

    The ``forcereinstall`` direction of [`pip.packages`][reemote.modules.pip.pip.packages]. Built as the install command plus ``--force-reinstall``,
      mirroring ``PipUpgradeCommand``'s token order so the flag sits between the extra arguments and
      the package names. Names are shell-quoted and ``extra_args`` is appended unquoted exactly
      as on ``PipInstallCommand``.

    Yielded by [`packages`][reemote.modules.pip.pip.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pip``, ``packages``, ``extra_args``.
    """

    pip: str
    packages: tuple[str, ...]
    extra_args: str | None = None

    def shell(self) -> str:
        parts = [shlex.quote(self.pip), "install"]
        if self.extra_args:
            parts.append(self.extra_args)
        parts.append("--force-reinstall")
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class PipRemoveCommand(Command):
    """``<pip> uninstall --yes <packages>``: remove packages.

    The ``present=False`` direction of [`pip.packages`][reemote.modules.pip.pip.packages]: the ``--yes`` flag answers pip's confirmation
      prompt so the removal is non-interactive. ``packages`` holds bare normalized-intent
      names, never ``==`` pins -- pip's *uninstall* rejects requirement specifiers --
      and every name is shell-quoted.

    Yielded by [`packages`][reemote.modules.pip.pip.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pip``, ``packages``.
    """

    pip: str
    packages: tuple[str, ...]

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"{shlex.quote(self.pip)} uninstall --yes {names}"


@dataclass(frozen=True)
class PipRequirementsCommand(Command):
    """``<pip> install [extra_args] [--upgrade] -r <path>`` / ``<pip> uninstall --yes -r <path>``.

    The ``requirements`` direction of [`pip.packages`][reemote.modules.pip.pip.packages], one descriptor for both directions (the ``ApkVirtualCommand``
      precedent). ``present=True`` installs the file. The pip executable and the file path are
      shell-quoted, the extra install arguments appended unquoted, and the ``-r`` token
      is pip's own requirements-file flag.

    Yielded by [`packages`][reemote.modules.pip.pip.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pip``, ``path``, ``present``, ``latest``, ``extra_args``.
    """

    pip: str
    path: str
    present: bool = True
    latest: bool = False
    extra_args: str | None = None

    def shell(self) -> str:
        quoted_pip = shlex.quote(self.pip)
        if not self.present:
            return f"{quoted_pip} uninstall --yes -r {shlex.quote(self.path)}"
        parts = [quoted_pip, "install"]
        if self.extra_args:
            parts.append(self.extra_args)
        if self.latest:
            parts.append("--upgrade")
        parts.extend(["-r", shlex.quote(self.path)])
        return " ".join(parts)


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    forcereinstall: bool = False,
    requirements: str | None = None,
    pip: str = "pip",
    extra_install_args: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, upgrade, force-reinstall or remove pip packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages to
            ensure. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Named PEP 508 requirements are supported,
            including compound ranges (``requests>=2.31,<3``), exclusions (``django!=4.2``), compatible
            releases and exact/wildcard ``==`` pins (``six==1.16.*``). The original token
            reaches pip quoted intact. Defaults to None.
        present (bool, optional): Whether the packages should be installed. Defaults
            to True.
        latest (bool, optional): Whether to upgrade installed packages without a
            pinned version. Defaults to False.
        forcereinstall (bool, optional): Whether to run ``pip install --force-reinstall`` on every requested
            package even when its constrained version is already installed -- Ansible's
            ``state=forcereinstall``. Stateless like ``requirements``: it reads no fact, supersedes ``latest`` and
            always reports a change; it is ignored when ``present=False`` and does not affect the
            ``requirements`` file. Defaults to False.
        requirements (str | None, optional): Path of a requirements file to install
            (or remove when ``present=False``); the file is applied on every run, the operation is
            stateless for it. Defaults to None.
        pip (str, optional): The pip executable -- a bare ``pip``/``pip3`` on the
            PATH or a virtualenv's ``bin/pip`` path -- used for every command and for the
            [`PipPackages`][reemote.modules.pip.pip.PipPackages] fact. Defaults to 'pip'.
        extra_install_args (str | None, optional): Free-form arguments appended
            (unquoted) to the install command. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    pip install --force-reinstall
    ```

    Generated pip package commands.

    Descriptor types yielded on changes: ``PipRequirementsCommand``, ``PipForceReinstallCommand``, ``PipInstallCommand``, ``PipUpgradeCommand``, ``PipRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, pip

        # Install into the system interpreter; its site-packages is root-owned,
        # so elevate, and pin one package with the pkg==version spelling
        yield op(
            pip.packages,
            name="Install app dependencies",
            packages=("flask", "requests==2.31.0"),
            sudo=True,
        )

        # Stay on six 1.16.x (PEP 440's prefix wildcard)
        yield op(
            pip.packages,
            name="Stay on six 1.16.x",
            packages=("six==1.16.*",),
            sudo=True,
        )

        # Require a version range; an out-of-range install is reconciled
        yield op(
            pip.packages,
            name="Keep requests on the 2.x line",
            packages=("requests>=2.31,<3",),
            sudo=True,
        )

        # Install a requirements file into a virtualenv by naming its bin/pip;
        # a virtualenv is not root-owned, so no sudo is needed
        yield op(
            pip.packages,
            name="Sync the venv from requirements.txt",
            requirements="/srv/app/requirements.txt",
            pip="/srv/app/venv/bin/pip",
        )

        # Upgrade an installed package to its latest version, from an internal
        # index (pip install --index-url ... --upgrade flask)
        yield op(
            pip.packages,
            name="Upgrade Flask from the internal index",
            packages=("flask",),
            latest=True,
            extra_install_args="--index-url https://pypi.internal/simple",
            sudo=True,
        )

        # Force-reinstall a package already installed at exactly that pin (pip
        # install --force-reinstall six==1.16.0); stateless like the
        # requirements direction, so this request reports changed on every run.
        yield op(
            pip.packages,
            name="Force-reinstall the pinned six",
            packages=("six==1.16.0",),
            forcereinstall=True,
            sudo=True,
        )

        # Remove packages (present=False feeds pip bare names with uninstall --yes)
        yield op(
            pip.packages,
            name="Remove the old client",
            packages=("requests",),
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PipPackages`][reemote.modules.pip.pip.PipPackages].
        Early-return gates skip yielding when ``requirement is None`` or ``versions is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``PipRequirementsCommand`` then ``PipForceReinstallCommand`` then ``PipInstallCommand``
          then ``PipUpgradeCommand`` then ``PipRemoveCommand``) and their ``shell()``/``transfer()`` methods render command
          lines when the driver materializes the plan, so value validation inside
          ``shell()`` fires at render time. Requests elevate command execution with
          ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Named PEP 508 requirements are parsed with ``packaging``. A pinned or
    # ranged request is present only when an installed version satisfies its
    # complete PEP 440 specifier set; an unpinned one when the name is installed
    # at any version. Tokens outside the named-requirement grammar (URLs,
    # local paths, pip options) retain the legacy name-only/exact-pin fallback;
    # malformed named requirements raise ValueError. The original token always
    # rides through to pip, shell-quoted.
    #
    # ``latest`` follows pyinfra's legacy behavior: every installed, unpinned
    # package is upgraded with ``--upgrade`` without checking whether an upgrade
    # actually exists -- and any version constraint, including a range or a
    # wildcard pin, is never an upgrade candidate. Requests and fact entries
    # meet at the PEP 503 normalized name.
    #
    # The ``requirements`` option is stateless: like pyinfra, a given file
    # always yields its command and never compares against installed state
    # (reading it would need host file facts the file itself may change), and
    # it is yielded *before* any package command, the order pyinfra emits.
    #
    # Deliberate deviations from pyinfra. Its ``virtualenv`` and
    # ``virtualenv_kwargs`` options are dropped: ``virtualenv_kwargs`` is a
    # dict, which breaks the hashable-request rule ``op()`` enforces, and
    # auto-creation belongs to ``pip.virtualenv``/``pip.venv``, which a
    # deploy expresses as its own request instead of a hidden side effect of
    # this one. A virtualenv is targeted here by passing its interpreter as
    # ``pip=<venv>/bin/pip``. Tokens outside the named PEP 508 grammar (URLs,
    # local paths) retain the legacy fallback. And the removal direction feeds
    # pip *bare names*, not the ``<pkg>==<version>`` tokens pyinfra passes to
    # ``pip uninstall``, which pip rejects.
    #
    # ``forcereinstall`` is Ansible's ``state=forcereinstall`` parity (issue
    # #79; pyinfra has no such direction): the whole requested set rides one
    # ``PipForceReinstallCommand`` even when each exact pin is already
    # installed. Like ``requirements`` the direction is stateless -- taken
    # further, since no ``PipPackages`` read happens at all -- so it always
    # reports changed, which is also what the Ansible module does. It
    # supersedes ``latest`` (there is nothing left to upgrade past a forced
    # reinstall), is ignored on the removal side (Ansible's ``state`` is one
    # value; an uninstall does not reinstall) and deliberately does not touch
    # the ``requirements`` command, which the role's loop never builds.
    #
    # Installing into a system interpreter's site-packages needs root, so
    # flag such requests ``sudo=True``; a per-user or virtualenv pip does not.
    # ``**kwargs`` absorbs pyinfra's global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``/``doas``).
    reasons: list[str] = []

    # Requirements first, always: the direction is stateless, so the command
    # is yielded on every run (pyinfra's ``if requirements is not None``).
    if requirements is not None:
        ctx.changed = True
        if present:
            reasons.append(f"requirements file {requirements} to install")
        else:
            reasons.append(f"requirements file {requirements} to remove")
        yield PipRequirementsCommand(
            pip=pip,
            path=requirements,
            present=present,
            latest=latest,
            extra_args=extra_install_args,
        )

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if requested and present and forcereinstall:
        # The stateless force-reinstall: no fact read, every requested token
        # -- pin or bare name -- rides one --force-reinstall command.
        ctx.changed = True
        reasons.append(f"{len(requested)} package(s) to force-reinstall")
        yield PipForceReinstallCommand(
            pip=pip, packages=requested, extra_args=extra_install_args
        )
    elif requested:
        installed = await ctx.facts.get(PipPackages, pip)
        # The fact reports one entry per installed name; group the versions
        # by (normalized) name so the lookups below read as the version-list
        # comparison ``ensure_packages`` does.
        versions_by_name: dict[str, list[str]] = {}
        for entry in installed:
            versions_by_name.setdefault(entry["name"], []).append(entry["version"])

        def is_installed(spec: str) -> bool:
            requirement = _parse_requirement(spec)
            if requirement is None:
                # Paths, URLs and options have no reliable installed
                # distribution identity. Let pip resolve the original token
                # instead of matching a fragment such as ``dist`` in
                # ``dist/demo`` or ``https`` in a URL.
                return False
            name = requirement.name
            versions = versions_by_name.get(_normalize_name(name))
            if versions is None:
                return False
            return any(_requirement_satisfied_by(spec, version) for version in versions)

        if present:
            to_install = tuple(pkg for pkg in requested if not is_installed(pkg))
            # ``latest``: installed, unpinned packages are upgrade candidates.
            to_upgrade = (
                tuple(
                    pkg
                    for pkg in requested
                    if not _has_version_constraint(pkg) and is_installed(pkg)
                )
                if latest
                else ()
            )
            if to_install:
                ctx.changed = True
                reasons.append(f"{len(to_install)} package(s) to install")
                yield PipInstallCommand(
                    pip=pip, packages=to_install, extra_args=extra_install_args
                )
            if to_upgrade:
                ctx.changed = True
                reasons.append(f"{len(to_upgrade)} package(s) to upgrade")
                yield PipUpgradeCommand(
                    pip=pip, packages=to_upgrade, extra_args=extra_install_args
                )
            if not to_install and not to_upgrade:
                reasons.append("all packages present")
        else:
            # Version-aware: a constrained request removes only when an
            # installed version satisfies its complete specifier set. The
            # command still receives bare names, since ``pip uninstall`` rejects
            # requirement specifiers.
            to_remove = tuple(
                dict.fromkeys(
                    _requirement_name(pkg) for pkg in requested if is_installed(pkg)
                )
            )
            if to_remove:
                ctx.changed = True
                reasons.append(f"{len(to_remove)} package(s) to remove")
                yield PipRemoveCommand(pip=pip, packages=to_remove)
            else:
                reasons.append("no packages to remove")
    else:
        if not reasons:
            reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


@dataclass(frozen=True)
class PipVenvCreateCommand(Command):
    """``<python> -m venv [flags] <path>`` / ``virtualenv [-p <python>] [flags] <path>``: create a virtualenv.

    The ``present=True`` direction of [`pip.venv`][reemote.modules.pip.pip.venv] and [`pip.virtualenv`][reemote.modules.pip.pip.virtualenv] (``venv=False``, its ``virtualenv_command``), branch for
      branch. The stdlib branch names the base interpreter itself (bare ``python`` when
      none was requested, because ``venv`` has no ``-p`` option); the tool branch calls
      ``virtualenv`` and passes the interpreter as ``-p`` only when one was given. Every user
      string -- interpreter and path -- is ``shlex``-quoted, so a path carrying a
      metacharacter cannot break out of the argument.

    Yielded by ``_venv`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``python``, ``venv``, ``site_packages``, ``always_copy``.
    """

    path: str
    python: str | None = None
    venv: bool = True
    site_packages: bool = False
    always_copy: bool = False

    def shell(self) -> str:
        if self.venv:
            parts = [shlex.quote(self.python or "python"), "-m", "venv"]
            if self.site_packages:
                parts.append("--system-site-packages")
            if self.always_copy:
                parts.append("--copies")
        else:
            parts = ["virtualenv"]
            if self.python:
                parts.extend(["-p", shlex.quote(self.python)])
            if self.site_packages:
                parts.append("--system-site-packages")
            if self.always_copy:
                parts.append("--always-copy")
        parts.append(shlex.quote(self.path))
        return " ".join(parts)


@dataclass(frozen=True)
class PipVenvRemoveCommand(Command):
    """``rm -rf <path>``: remove a virtualenv tree.

    The path is ``shlex``-quoted.

    Yielded by ``_venv`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -rf {shlex.quote(self.path)}"


async def _venv(
    ctx: OpContext,
    path: str,
    python: str | None,
    venv: bool,
    site_packages: bool,
    always_copy: bool,
    present: bool,
) -> AsyncGenerator[Command]:
    """Reconcile one virtualenv; the shared body of ``virtualenv``/``venv``.

    Reads the private ``_VirtualenvPython`` probe and, when a base interpreter was requested, the
      public [`server.PythonVersion`][reemote.modules.server.server.PythonVersion] fact, then yields at most a remove/create pair. Pure decision
      logic: all host access happens through the two facts.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The ``path`` parameter.
        python (str | None): The ``python`` parameter.
        venv (bool): The ``venv`` parameter.
        site_packages (bool): The ``site_packages`` parameter.
        always_copy (bool): The ``always_copy`` parameter.
        present (bool): The ``present`` parameter.

    **Commands yielded:**

    Descriptor types yielded on changes: ``PipVenvCreateCommand``, ``PipVenvRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """

    # The reconciliation, in the two-phase model's spirit: the probe is
    # read once, and the *sequence of facts read* depends only on the
    # options and the probe's answer -- never on mutable state the
    # operation itself changes -- so prepare and apply ask the same
    # questions in the same order. Branching inside one operation body is
    # not the deploy-generator determinism guard; the plan's commands are
    # simply re-derived from fresh state at apply time.
    current = await ctx.facts.get(_VirtualenvPython, path)

    reasons: list[str] = []
    if not present:
        if current is not None:
            ctx.changed = True
            reasons.append(f"virtualenv {path} present, will remove")
            yield PipVenvRemoveCommand(path=path)
        else:
            reasons.append(f"virtualenv {path} does not exist")
        ctx.reason = "; ".join(reasons)
        return

    create = PipVenvCreateCommand(
        path=path,
        python=python,
        venv=venv,
        site_packages=site_packages,
        always_copy=always_copy,
    )
    if current is None:
        ctx.changed = True
        reasons.append(f"virtualenv {path} missing, will create")
        yield create
    elif python is None:
        # No requested interpreter to reconcile against: a runnable
        # ``bin/python`` is convergence itself, and the tool's implicit
        # default is not a state reemote can name, let alone compare.
        reasons.append(f"virtualenv {path} already exists")
    else:
        requested = await ctx.facts.get(PythonVersion, python)
        if (current["major"], current["minor"]) == (
            requested["major"],
            requested["minor"],
        ):
            reasons.append(f"virtualenv {path} already exists on python {python}")
        else:
            # Deliberate policy beyond pyinfra (whose existence-only check
            # is upstream bug #2028: a ``python=`` request is silently
            # ignored once the venv exists): on an interpreter mismatch the
            # virtualenv is recreated, destructive to packages installed
            # inside it, because a converging deploy that states which
            # interpreter it wants is worth more than a stale tree -- and
            # only major.minor is compared, so a micro/patch bump of the
            # base interpreter never triggers the recreate.
            ctx.changed = True
            reasons.append(
                f"virtualenv {path} runs python {current['major']}"
                f".{current['minor']}, requested python "
                f"{requested['major']}.{requested['minor']}, will recreate"
            )
            yield PipVenvRemoveCommand(path=path)
            yield create
    ctx.reason = "; ".join(reasons)


async def virtualenv(
    ctx: OpContext,
    path: str,
    python: str | None = None,
    site_packages: bool = False,
    always_copy: bool = False,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, reconcile or remove a ``virtualenv``-tool virtualenv.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Filesystem location of the virtualenv.
        python (str | None, optional): Base interpreter -- a bare ``python``/``python3`` on
            the PATH, a versioned name or an absolute path -- passed to ``virtualenv -p``. None
            uses the tool's default. Defaults to None.
        site_packages (bool, optional): Whether the virtualenv may see the base
            interpreter's site-packages (``--system-site-packages``). Defaults to False.
        always_copy (bool, optional): Whether to copy rather than symlink the
            interpreter files (``--always-copy``). Defaults to False.
        present (bool, optional): Whether the virtualenv should exist. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    virtualenv -p
    ```

    Generated pip virtualenv commands.

    Examples:

        ```python
        from reemote import op, pip

        # Create a virtualenv under a root-owned path with the virtualenv tool
        # (virtualenv -p python3.12 --system-site-packages /opt/app/venv)
        yield op(
            pip.virtualenv,
            name="Create the app virtualenv",
            path="/opt/app/venv",
            python="python3.12",
            site_packages=True,
            sudo=True,
        )

        # A virtualenv in the connected user's home needs no elevation;
        # always_copy copies instead of symlinking the interpreter (--always-copy)
        yield op(
            pip.virtualenv,
            name="Create a dev virtualenv",
            path="/home/deploy/.venvs/dev",
            always_copy=True,
        )

        # Remove the whole virtualenv tree (rm -rf /opt/app/venv)
        yield op(
            pip.virtualenv,
            name="Destroy the old virtualenv",
            path="/opt/app/venv",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``pip.virtualenv`` parity.
    #
    # Idempotence beyond pyinfra: its check is purely existence (a
    # ``files.File`` fact on ``bin/activate``), which makes a later
    # ``python=`` change a silent no-op (upstream bug #2028). Here the
    # private ``_VirtualenvPython`` probe reads the existing virtualenv's
    # own interpreter and, when ``python=`` is given, the requested
    # interpreter is resolved through ``server.PythonVersion``; a
    # major.minor mismatch yields remove-then-create (packages installed
    # inside are lost -- the chosen "always recreate" policy), while a
    # micro/patch bump of the base interpreter leaves the tree alone.
    # When ``python=`` is None an existing virtualenv is simply
    # converged.
    #
    # Removal (``present=False``) is the same whole-tree ``rm -rf`` pyinfra
    # delegates to ``files.directory(present=False)``, kept pip-local.
    # pyinfra's ``venv`` switch option is not a parameter here: the stdlib
    # branch is its own operation, ``pip.venv``. Creating under a
    # root-owned parent (``/usr/local/...``) needs root, so flag that
    # request ``sudo=True``; a path in the connected user's home does not.
    # ``**kwargs`` absorbs pyinfra's global arguments (``op()`` already
    # strips ``name``/``sudo``/``su``/``doas``).
    async for command in _venv(
        ctx,
        path,
        python=python,
        venv=False,
        site_packages=site_packages,
        always_copy=always_copy,
        present=present,
    ):
        yield command


async def venv(
    ctx: OpContext,
    path: str,
    python: str | None = None,
    site_packages: bool = False,
    always_copy: bool = False,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, reconcile or remove a stdlib ``venv`` virtualenv.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Filesystem location of the virtualenv.
        python (str | None, optional): Base interpreter -- a bare ``python``/``python3`` on
            the PATH, a versioned name or an absolute path -- run as ``<python> -m venv``. None uses
            bare ``python``. Defaults to None.
        site_packages (bool, optional): Whether the virtualenv may see the base
            interpreter's site-packages (``--system-site-packages``). Defaults to False.
        always_copy (bool, optional): Whether to copy rather than symlink the
            interpreter files (``--copies``). Defaults to False.
        present (bool, optional): Whether the virtualenv should exist. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated pip virtualenv commands.

    Examples:

        ```python
        from reemote import op, pip

        # Create a stdlib virtualenv (python3.12 -m venv --system-site-packages /srv/app/venv);
        # a root-owned parent needs sudo, a path in the user's home does not
        yield op(
            pip.venv,
            name="Create the service virtualenv",
            path="/srv/app/venv",
            python="python3.12",
            site_packages=True,
            sudo=True,
        )

        # Remove the virtualenv tree (rm -rf /srv/app/venv)
        yield op(
            pip.venv,
            name="Destroy the service virtualenv",
            path="/srv/app/venv",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``pip.venv`` parity: pyinfra's thin wrapper over its shared
    # ``_virtualenv`` builder with ``venv=True``, so this is the same
    # reconciliation as ``pip.virtualenv`` (see that operation's comments
    # for the interpreter-mismatch policy, the ``rm -rf`` removal and the
    # dropped ``venv`` switch option) with the stdlib command shape:
    # ``<python or "python"> -m venv [--system-site-packages] [--copies]
    # <path>``.
    async for command in _venv(
        ctx,
        path,
        python=python,
        venv=True,
        site_packages=site_packages,
        always_copy=always_copy,
        present=present,
    ):
        yield command


__all__ = [
    "PipForceReinstallCommand",
    "PipInstallCommand",
    "PipPackageInfo",
    "PipPackages",
    "PipRemoveCommand",
    "PipRequirementsCommand",
    "PipUpgradeCommand",
    "PipVenvCreateCommand",
    "PipVenvRemoveCommand",
    "packages",
    "venv",
    "virtualenv",
]
