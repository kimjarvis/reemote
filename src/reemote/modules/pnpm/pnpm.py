# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``pnpm`` module: facts and operations in one source.
#
# Fact side: ``PnpmPackages`` reports the installed pnpm packages as
# ``PnpmPackageInfo`` entries (package name plus the version pnpm reports),
# parsed from the JSON projects printed by ``pnpm --global list --depth=0
# --json`` or ``pnpm list --depth=0 --json`` inside one project directory.
# ``PnpmModulesUpToDate`` compares the project's lockfile with the copy pnpm
# installed into ``node_modules``, ``PnpmOutdated`` reports pending registry
# updates, and ``PnpmVersion`` reports the active pnpm client version. Like every
# fact they are phase-unaware: their ``process`` coroutines just gather the raw
# value.
#
# Operation side: ``pnpm.packages`` adds, removes or updates packages globally
# or in a project, ``pnpm.install`` installs a project's declared dependencies,
# ``pnpm.update`` upgrades all of a project's outdated dependencies, and
# ``pnpm.run`` runs a package.json script. Commands run inside a project
# directory rather than using ``--dir`` so corepack can resolve its
# ``packageManager`` pin. Operations are async generators that receive an
# ``OpContext``, await facts, set ``ctx.changed``/``ctx.reason``, and yield command
# descriptors; they never touch the host directly.

import json
import posixpath
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import Host

# --- Shared helpers ----------------------------------------------------------


def _scope_key(directory: str | None) -> str:
    """Key one pnpm package tree in the simulated host's package store.

    Args:
        directory (str | None): The ``directory`` parameter.
    """
    return "global" if directory is None else f"directory={directory}"


def _split_version(package: str) -> tuple[str, str | None]:
    """Split reemote's ``<pkg>=<version>`` spelling at the last equals sign.

    Args:
        package (str): The ``package`` parameter.
    """
    name, separator, version = package.rpartition("=")
    return (name, version) if separator else (package, None)


def _pnpm_package_spec(package: str) -> str:
    """Translate a reemote pin into pnpm's ``<pkg>@<version>`` token.

    Args:
        package (str): The ``package`` parameter.
    """
    name, version = _split_version(package)
    if version is None or version == "latest":
        return name
    return f"{name}@{version}"


def _pnpm_split_spec(token: str) -> tuple[str, str | None]:
    """Split pnpm's native package token without cutting a scoped name.

    Args:
        token (str): The ``token`` parameter.
    """
    name, separator, version = token.rpartition("@")
    if not separator or not name:
        return token, None
    return name, version


def _pnpm_command(directory: str | None, *arguments: str) -> str:
    """Build a quoted pnpm invocation in the global or project scope.

    Args:
        directory (str | None): The ``directory`` parameter.
    """
    if directory is None:
        parts = ["pnpm", "--global"]
    else:
        parts = ["pnpm"]
    parts.extend(shlex.quote(argument) for argument in arguments)
    command = " ".join(parts)
    if directory is None:
        return command
    # sudo/doas execute their argument directly, so the compound project
    # command must be one shell payload for elevation to cover both steps.
    return _pnpm_shell_command(f"cd {shlex.quote(directory)} && {command}")


def _pnpm_shell_command(command: str) -> str:
    """Self-wrap a compound pnpm command so elevation covers the whole shell.

    Args:
        command (str): The ``command`` parameter.
    """
    return f"sh -c {shlex.quote(command)}"


def _pnpm_json_projects(output: Iterable[str]) -> list[dict]:
    """Decode pnpm's JSON project array, ignoring surrounding warning lines.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    text = "\n".join(output)
    start = text.find("[")
    if start == -1:
        return []
    try:
        decoded, _end = json.JSONDecoder().raw_decode(text[start:])
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
        return []
    if not isinstance(decoded, list):
        return []
    return [project for project in decoded if isinstance(project, dict)]


def _pnpm_json_object(output: Iterable[str]) -> dict:
    """Decode a JSON object, ignoring surrounding reporter warnings.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    text = "\n".join(output)
    start = text.find("{")
    if start < 0:
        return {}
    try:
        decoded, _end = json.JSONDecoder().raw_decode(text[start:])
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


# --- Facts -------------------------------------------------------------------


class PnpmPackageInfo(TypedDict):
    """``PnpmPackageInfo`` response fields.

    Returned by [`PnpmPackages`][reemote.modules.pnpm.pnpm.PnpmPackages].

    Attributes:
        name (str): The package name exactly as pnpm spells it, scoped names
            included.
        version (str): The installed version pnpm reports. Linked local packages
            keep pnpm's ``link:<path>`` value rather than a semantic version.

    Note: Implementation details
        One declared pnpm package at one version. A TypedDict keeps the answer
          JSON-printable and directly comparable with a literal dict, like every other
          package-list fact in reemote.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One declared pnpm package at one version. A TypedDict keeps the answer
    # JSON-printable and directly comparable with a literal dict, like every
    # other package-list fact in reemote.

    name: str
    version: str


class PnpmPackages:
    """The installed pnpm packages, as ``PnpmPackageInfo`` entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directory` | <code>str &#124; None</code> | Optional project directory whose local tree is listed; `None` lists the global tree with `pnpm --global list`. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    pnpm --global list --depth=0 --json
    ! test -d <directory> || (cd <directory> && pnpm list --depth=0 --json)
    ```

    **Returns:**

    ``list[PnpmPackageInfo]``

    ::: reemote.modules.pnpm.pnpm.PnpmPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        ``unsavedDependencies`` is deliberately excluded: pnpm reports packages present in
          node_modules but absent from the manifest there, while pnpm add/remove operate
          on declared dependencies. Duplicate name/version pairs collapse and entries
          are sorted by name and version.
        The reader also ignores warning lines around the JSON document and malformed
          project/dependency records. Privilege flags make a read address the same
          global/project tree as the operation's write. Elevated compound probes
          self-wrap in ``sh -c`` so sudo/doas do not bind only their leading shell
          builtin. The fourth pnpm group, ``unsavedDependencies``, is excluded.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates. ``parse`` works by sorting results,
          deduplicating entries.
    """

    # Mirrors pyinfra's ``pnpm.PnpmPackages``: the same global/project commands,
    # the missing-directory guard, and the three declared dependency fields
    # (``dependencies``, ``devDependencies`` and ``optionalDependencies``).
    # ``unsavedDependencies`` is deliberately excluded: pnpm reports packages
    # present in node_modules but absent from the manifest there, while pnpm
    # add/remove operate on declared dependencies. Duplicate name/version pairs
    # collapse and entries are sorted by name and version.
    #
    # pyinfra returns ``dict[str, set[str]]``; reemote uses the deterministic,
    # JSON-printable ``PnpmPackageInfo`` list shared by its package facts. The
    # reader also ignores warning lines around the JSON document and malformed
    # project/dependency records. pyinfra's ``requires_command`` gate is
    # deliberately dropped: a missing pnpm exits 127 and surfaces as
    # ``CommandNotFoundError`` rather than a silently empty package listing.
    # Privilege flags make a read address the same global/project tree as the
    # operation's write. Elevated compound probes self-wrap in ``sh -c`` so
    # sudo/doas do not bind only their leading shell builtin.

    #: The dependency groups pnpm reports for declared packages, in pyinfra's
    #: order. The fourth pnpm group, ``unsavedDependencies``, is excluded.
    DEPENDENCY_FIELDS = (
        "dependencies",
        "devDependencies",
        "optionalDependencies",
    )

    @classmethod
    def command(cls, directory: str | None = None) -> str:
        """Shell listing one pnpm tree's declared direct dependencies.

        """
        if directory is None:
            return "pnpm --global list --depth=0 --json"
        quoted = shlex.quote(directory)
        return f"! test -d {quoted} || (cd {quoted} && pnpm list --depth=0 --json)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[PnpmPackageInfo]:
        """Parse pnpm's project array into sorted, unique package entries.

        """
        packages: set[tuple[str, str]] = set()
        for project in _pnpm_json_projects(output):
            for field in cls.DEPENDENCY_FIELDS:
                dependencies = project.get(field)
                if not isinstance(dependencies, dict):
                    continue
                for name, package in dependencies.items():
                    if not isinstance(package, dict):
                        continue
                    version = package.get("version")
                    if isinstance(version, str) and version:
                        packages.add((str(name), version))
        return [
            {"name": name, "version": version} for name, version in sorted(packages)
        ]

    @classmethod
    async def process(
        cls,
        host: Host,
        directory: str | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[PnpmPackageInfo]:
        elevated = sudo or su or doas
        pnpm_packages = getattr(host, "pnpm_packages", None)
        if pnpm_packages is not None:
            # SimulatedHost seam: one name -> installed-version-list mapping per
            # global/project tree, kept separate for login and elevated requests.
            # Rebuild every entry so callers cannot mutate simulated state, and
            # retain one entry per distinct version.
            elevated_packages = getattr(host, "elevated_pnpm_packages", pnpm_packages)
            store = (elevated_packages if elevated else pnpm_packages).get(
                _scope_key(directory), {}
            )
            return [
                {"name": name, "version": version}
                for name, versions in sorted(store.items())
                for version in sorted(set(versions))
            ]
        if elevated:
            stdout = await host.run_shell_privileged(
                _pnpm_shell_command(cls.command(directory)),
                sudo=sudo,
                su=su,
                doas=doas,
            )
        else:
            stdout = await host.run_shell(cls.command(directory))
        return cls.parse(stdout.splitlines())


class PnpmOutdatedInfo(TypedDict):
    """``PnpmOutdatedInfo`` response fields.

    Returned by [`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated].

    Attributes:
        name (str): The dependency name exactly as pnpm spells it.
        current (str): The version currently installed or recorded by pnpm.
        wanted (str): The newest version satisfying the manifest's declared range.
        latest (str): The newest version published under the latest dist-tag.
        dependency_type (str): The manifest group reporting the dependency.
        is_deprecated (bool): Whether pnpm marks the installed package deprecated.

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
    dependency_type: str
    is_deprecated: bool


class PnpmOutdated:
    """Packages with pending registry updates or deprecations in one project.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directory` | `str` | Project directory in which `pnpm outdated` runs. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cd <directory> && { pnpm outdated --format json; status=$?; if [ "$status" -eq 1 ]; then exit 0; fi; exit "$status"; }
    ```

    **Returns:**

    ``list[PnpmOutdatedInfo]``

    ::: reemote.modules.pnpm.pnpm.PnpmOutdatedInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Mirrors the registry query used by Ansible's ``community.general.pnpm`` ``state=latest`` path. pnpm exits
          1 when dependencies are outdated, which is a successful fact answer rather
          than a command failure; the shell wrapper normalizes only that status and
          preserves 127 for ``CommandNotFoundError``. Deprecation-only rows are retained with ``current == latest`` so
          callers can distinguish them from version updates.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates. ``parse`` works by sorting results.
    """

    # Mirrors the registry query used by Ansible's ``community.general.pnpm``
    # ``state=latest`` path. pnpm exits 1 when dependencies are outdated, which is
    # a successful fact answer rather than a command failure; the shell wrapper
    # normalizes only that status and preserves 127 for ``CommandNotFoundError``.
    # Deprecation-only rows are retained with ``current == latest`` so callers
    # can distinguish them from version updates.

    @classmethod
    def command(cls, directory: str) -> str:
        """Shell listing one project's outdated dependencies as JSON.

        """
        return (
            f"cd {shlex.quote(directory)} && {{ pnpm outdated --format json; "
            'status=$?; if [ "$status" -eq 1 ]; then exit 0; fi; '
            'exit "$status"; }'
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[PnpmOutdatedInfo]:
        """Parse pnpm's outdated JSON object into sorted, complete entries.

        """
        decoded = _pnpm_json_object(output)
        entries: list[PnpmOutdatedInfo] = []
        for name, value in decoded.items():
            if not isinstance(value, dict):
                continue
            current = value.get("current")
            wanted = value.get("wanted")
            latest = value.get("latest")
            dependency_type = value.get("dependencyType")
            is_deprecated = value.get("isDeprecated")
            if (
                all(isinstance(item, str) for item in (current, wanted, latest))
                and isinstance(dependency_type, str)
                and isinstance(is_deprecated, bool)
            ):
                entries.append(
                    {
                        "name": str(name),
                        "current": current,
                        "wanted": wanted,
                        "latest": latest,
                        "dependency_type": dependency_type,
                        "is_deprecated": is_deprecated,
                    }
                )
        return sorted(entries, key=lambda entry: entry["name"])

    @classmethod
    async def process(
        cls,
        host: Host,
        directory: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[PnpmOutdatedInfo]:
        elevated = sudo or su or doas
        pnpm_outdated = getattr(host, "pnpm_outdated", None)
        if pnpm_outdated is not None:
            # SimulatedHost seam: one pending-update mapping per project and
            # identity. Each row is ``(current, wanted, latest, dependency_type,
            # is_deprecated)``; rebuild every record so callers cannot mutate
            # simulated state.
            elevated_outdated = getattr(host, "elevated_pnpm_outdated", pnpm_outdated)
            store = (elevated_outdated if elevated else pnpm_outdated).get(
                directory, {}
            )
            return [
                {
                    "name": name,
                    "current": current,
                    "wanted": wanted,
                    "latest": latest,
                    "dependency_type": dependency_type,
                    "is_deprecated": is_deprecated,
                }
                for name, (
                    current,
                    wanted,
                    latest,
                    dependency_type,
                    is_deprecated,
                ) in sorted(store.items())
            ]
        command = cls.command(directory)
        if elevated:
            stdout = await host.run_shell_privileged(
                _pnpm_shell_command(command), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(command)
        return cls.parse(stdout.splitlines())


class PnpmModulesUpToDate:
    """Whether a project's installed modules match its current lockfile.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directory` | `str` | Project directory whose `pnpm-lock.yaml` and `node_modules/.pnpm/lock.yaml` are compared. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    if cmp -s <directory>/pnpm-lock.yaml <directory>/node_modules/.pnpm/lock.yaml; then echo up_to_date; else echo not_up_to_date; fi
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        This does not prove that package.json agrees with the lockfile. The compound
          command needs no pnpm executable and always prints a marker, so a missing tool
          is not an error; missing files simply compare unequal. Elevated reads use the
          same identity as the install and self-wrap the compound probe in ``sh -c`` so
          sudo/doas elevate the entire comparison. : Marker printed when the two
          lockfiles compare equal.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # Mirrors pyinfra's ``pnpm.PnpmModulesUpToDate``: pnpm records the lockfile
    # it installed at ``node_modules/.pnpm/lock.yaml``, and byte equality means
    # the installed packages came from the current lockfile. This does not prove
    # that package.json agrees with the lockfile. The compound command needs no
    # pnpm executable and always prints a marker, so a missing tool is not an
    # error; missing files simply compare unequal. Elevated reads use the same
    # identity as the install and self-wrap the compound probe in ``sh -c`` so
    # sudo/doas elevate the entire comparison.

    #: Marker printed when the two lockfiles compare equal.
    UP_TO_DATE_MARKER = "up_to_date"

    @classmethod
    def command(cls, directory: str) -> str:
        """Shell comparing the project and installed pnpm lockfiles.

        """
        current = posixpath.join(directory, "pnpm-lock.yaml")
        installed = posixpath.join(directory, "node_modules/.pnpm/lock.yaml")
        return (
            f"if cmp -s {shlex.quote(current)} {shlex.quote(installed)}; "
            f"then echo {cls.UP_TO_DATE_MARKER}; else echo not_up_to_date; fi"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Read the first output line as pnpm's up-to-date marker.

        """
        lines = iter(output)
        first = next(lines, "")
        return first.strip() == cls.UP_TO_DATE_MARKER

    @classmethod
    async def process(
        cls,
        host: Host,
        directory: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> bool:
        elevated = sudo or su or doas
        pnpm_modules_up_to_date = getattr(host, "pnpm_modules_up_to_date", None)
        if pnpm_modules_up_to_date is not None:
            # SimulatedHost seam: one answer per project directory for each
            # identity. An absent directory reads as not up to date, like
            # missing lockfiles.
            elevated_modules = getattr(
                host, "elevated_pnpm_modules_up_to_date", pnpm_modules_up_to_date
            )
            store = elevated_modules if elevated else pnpm_modules_up_to_date
            return store.get(directory, False)
        if elevated:
            stdout = await host.run_shell_privileged(
                _pnpm_shell_command(cls.command(directory)),
                sudo=sudo,
                su=su,
                doas=doas,
            )
        else:
            stdout = await host.run_shell(cls.command(directory))
        return cls.parse(stdout.splitlines())


class PnpmVersion:
    """The version of the active pnpm client.

    **Commands:**

    ```bash
    pnpm --version
    ```

    **Returns:**

    ``str``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport.
    """

    # Mirrors pyinfra's ``pnpm.PnpmVersion``, including its empty-string default
    # for no output. pyinfra's ``requires_command`` gate is deliberately dropped:
    # a missing pnpm exits 127 and surfaces as ``CommandNotFoundError``.

    #: Shell used to gather the active client version over SSH.
    COMMAND = "pnpm --version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Join and strip pnpm's version output.

        """
        return "".join(output).strip()

    @classmethod
    async def process(cls, host: Host) -> str:
        pnpm_version = getattr(host, "pnpm_version", None)
        if pnpm_version is not None:
            # SimulatedHost seam: the active client version, empty when the
            # simulated host has no usable pnpm version output.
            return pnpm_version
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


__all__ = [
    "PnpmInstallCommand",
    "PnpmModulesUpToDate",
    "PnpmOutdated",
    "PnpmOutdatedInfo",
    "PnpmPackageInfo",
    "PnpmPackages",
    "PnpmProjectInstallCommand",
    "PnpmProjectUpdateCommand",
    "PnpmRemoveCommand",
    "PnpmRunCommand",
    "PnpmUpdateCommand",
    "PnpmVersion",
    "install",
    "packages",
    "run",
    "update",
]


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class PnpmInstallCommand(Command):
    """Add packages globally or as dependencies of one project.

    Yielded by [`packages`][reemote.modules.pnpm.pnpm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``, ``dev``.
    """

    packages: tuple[str, ...]
    directory: str | None = None
    dev: bool = False

    def shell(self) -> str:
        arguments = ["add"]
        if self.dev:
            arguments.append("--save-dev")
        arguments.extend(self.packages)
        return _pnpm_command(self.directory, *arguments)


@dataclass(frozen=True)
class PnpmUpdateCommand(Command):
    """Upgrade installed packages to their latest published versions.

    Yielded by [`packages`][reemote.modules.pnpm.pnpm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``.
    """

    packages: tuple[str, ...]
    directory: str | None = None

    def shell(self) -> str:
        return _pnpm_command(self.directory, "update", "--latest", *self.packages)


@dataclass(frozen=True)
class PnpmRemoveCommand(Command):
    """Remove packages globally or from one project.

    Yielded by [`packages`][reemote.modules.pnpm.pnpm.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``directory``.
    """

    packages: tuple[str, ...]
    directory: str | None = None

    def shell(self) -> str:
        return _pnpm_command(self.directory, "remove", *self.packages)


@dataclass(frozen=True)
class PnpmProjectInstallCommand(Command):
    """Install all dependencies declared by one project's manifest.

    Yielded by [`install`][reemote.modules.pnpm.pnpm.install] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``directory``, ``frozen_lockfile``, ``ignore_scripts``, ``package_import_method``.
    """

    directory: str
    frozen_lockfile: bool | None = None
    ignore_scripts: bool = False
    package_import_method: Literal["auto", "clone", "copy", "hardlink"] | None = None

    def shell(self) -> str:
        arguments = ["install"]
        if self.frozen_lockfile is not None:
            arguments.append(
                "--frozen-lockfile" if self.frozen_lockfile else "--no-frozen-lockfile"
            )
        if self.ignore_scripts:
            arguments.append("--ignore-scripts")
        if self.package_import_method is not None:
            arguments.extend(("--package-import-method", self.package_import_method))
        return _pnpm_command(self.directory, *arguments)


@dataclass(frozen=True)
class PnpmProjectUpdateCommand(Command):
    """Upgrade every outdated direct dependency in one pnpm project.

    Yielded by [`update`][reemote.modules.pnpm.pnpm.update] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``directory``.
    """

    directory: str

    def shell(self) -> str:
        return _pnpm_command(self.directory, "update", "--latest")


@dataclass(frozen=True)
class PnpmRunCommand(Command):
    """Run one package.json script inside a project.

    Yielded by [`run`][reemote.modules.pnpm.pnpm.run] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``script``, ``directory``, ``args``, ``if_present``.
    """

    script: str
    directory: str
    args: tuple[str, ...] = ()
    if_present: bool = False

    def shell(self) -> str:
        arguments = ["run"]
        if self.if_present:
            arguments.append("--if-present")
        arguments.append(self.script)
        arguments.extend(self.args)
        return _pnpm_command(self.directory, *arguments)


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    directory: str | None = None,
    dev: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, update or remove pnpm packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages to
            ensure, spelled as bare names or ``<pkg>=<version>`` pins. Prefer tuples when building
            requests via ``op()``, since request kwargs must stay hashable. Defaults to
            None.
        present (bool, optional): Whether the packages should be installed. Defaults
            to True.
        latest (bool, optional): Whether to update installed packages without a
            pinned version. Defaults to False.
        directory (str | None, optional): Project directory to manage, or None for
            pnpm's global tree. Defaults to None.
        dev (bool, optional): Add packages as development dependencies. Requires
            ``directory``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated pnpm package commands.

    Descriptor types yielded on changes: ``PnpmInstallCommand``, ``PnpmRemoveCommand``, ``PnpmUpdateCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PnpmPackages`][reemote.modules.pnpm.pnpm.PnpmPackages].
        Early-return gates skip yielding when ``packages is None`` or ``not requested`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``no packages requested``; ``no packages requested``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``PnpmInstallCommand`` then ``PnpmRemoveCommand`` then ``PnpmUpdateCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # pyinfra ``pnpm.packages`` parity, with reemote's ``<pkg>=<version>`` input
    # spelling translated to pnpm's native ``<pkg>@<version>`` command token.
    # ``@latest`` becomes an unpinned name. Only exact versions are compared;
    # ranges and dist-tags are reapplied on every run, as in pyinfra. Removal
    # compares the pin but sends bare names because pnpm rejects versioned
    # remove arguments. Global writes stay unprivileged: pnpm refuses an elevated
    # ``--global`` install (``ERR_PNPM_SUDO_NOT_SUPPORTED``) because its global
    # tree lives in the invoking user's home directory, while a ``sudo=True`` read
    # of the global tree is still valid and addresses root's own. Project writes
    # inherit the directory's ownership. Project
    # descriptors self-wrap their ``cd && pnpm`` payload in ``sh -c`` (a
    # deliberate rendering deviation from pyinfra) so sudo/doas elevate both
    # steps. ``**kwargs`` absorbs pyinfra's global arguments (``op()`` strips
    # ``name``/``sudo``/``su``).
    if dev and directory is None:
        raise ValueError("pnpm has no global dev dependencies, `directory` is required")
    if packages is None:
        ctx.reason = "no packages requested"
        return
    requested = [packages] if isinstance(packages, str) else packages
    if not requested:
        ctx.reason = "no packages requested"
        return

    installed_packages = await ctx.facts.get(
        PnpmPackages,
        directory=directory,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    installed: dict[str, set[str]] = {}
    for package in installed_packages:
        installed.setdefault(package["name"], set()).add(package["version"])

    to_install: list[str] = []
    to_remove: list[str] = []
    to_update: list[str] = []
    for package in requested:
        name, version = _split_version(package)
        if version == "latest":
            version = None
        versions = installed.get(name, set())
        if present:
            if version is None:
                if not versions:
                    to_install.append(name)
                elif latest:
                    to_update.append(name)
            elif version not in versions:
                to_install.append(_pnpm_package_spec(package))
        elif versions and (version is None or version in versions):
            to_remove.append(name)

    reasons: list[str] = []
    if to_install:
        ctx.changed = True
        reasons.append(f"install {len(to_install)} package(s)")
        yield PnpmInstallCommand(
            packages=tuple(to_install), directory=directory, dev=dev
        )
    if to_remove:
        ctx.changed = True
        reasons.append(f"remove {len(to_remove)} package(s)")
        yield PnpmRemoveCommand(packages=tuple(to_remove), directory=directory)
    if to_update:
        ctx.changed = True
        reasons.append(f"update {len(to_update)} package(s)")
        yield PnpmUpdateCommand(packages=tuple(to_update), directory=directory)
    ctx.reason = "; ".join(reasons) or "packages already in requested state"


async def install(
    ctx: OpContext,
    directory: str,
    *,
    frozen_lockfile: bool | None = None,
    ignore_scripts: bool = False,
    package_import_method: Literal["auto", "clone", "copy", "hardlink"] | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install all dependencies declared by a pnpm project.

    Args:
        ctx (OpContext): Execution context for the operation.
        directory (str): Project directory holding package.json and pnpm-lock.yaml.
        frozen_lockfile (bool | None, optional): Fail rather than update an outdated
            lockfile when true, or permit the update when false. Defaults to None.
        ignore_scripts (bool, optional): Do not run project or dependency lifecycle
            scripts. Defaults to False.
        package_import_method (Literal['auto', 'clone', 'copy', 'hardlink'] | None, optional): How
            pnpm places packages into node_modules. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated pnpm project install command.

    Descriptor types yielded on changes: ``PnpmProjectInstallCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PnpmModulesUpToDate`][reemote.modules.pnpm.pnpm.PnpmModulesUpToDate].
        Early-return gates skip yielding when ``await ctx.facts.get(PnpmModulesUpToDate, directory=directory, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``PnpmProjectInstallCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``pnpm.install`` parity: skip only when the installed lockfile is
    # byte-identical to the project's current lockfile. Consequently a
    # package.json edit not yet reflected in pnpm-lock.yaml is missed; deploy
    # both files together. The project directory is quoted and the command runs
    # inside it for corepack. Root-owned projects need ``sudo=True``. The
    # descriptor wraps ``cd && pnpm install`` in ``sh -c`` so the elevation
    # tool executes the entire compound command, not the ``cd`` builtin alone.
    if await ctx.facts.get(
        PnpmModulesUpToDate,
        directory=directory,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    ):
        ctx.reason = f"node_modules in {directory} is up to date"
        return
    ctx.changed = True
    ctx.reason = f"node_modules in {directory} is not up to date"
    yield PnpmProjectInstallCommand(
        directory=directory,
        frozen_lockfile=frozen_lockfile,
        ignore_scripts=ignore_scripts,
        package_import_method=package_import_method,
    )


async def update(
    ctx: OpContext,
    directory: str,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Update all outdated dependencies in a pnpm project.

    Args:
        ctx (OpContext): Execution context for the operation.
        directory (str): Project directory holding package.json and pnpm-lock.yaml.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The project-wide pnpm update command when versions are outdated.

    Descriptor types yielded on changes: ``PnpmProjectUpdateCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated].
        Early-return gates skip yielding when ``not pending`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``PnpmProjectUpdateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Ansible ``community.general.pnpm`` ``state=latest`` parity for the
    # no-name form. ``pnpm outdated`` also reports deprecation-only rows, so the
    # gate requires a real version difference. ``pnpm update --latest`` then
    # upgrades every direct dependency, including across major versions, and
    # rewrites the project's manifest ranges and lockfile.
    outdated = await ctx.facts.get(
        PnpmOutdated,
        directory=directory,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    pending = [entry for entry in outdated if entry["current"] != entry["latest"]]
    if not pending:
        ctx.reason = f"packages in {directory} are up to date"
        return
    ctx.changed = True
    ctx.reason = f"update {len(pending)} outdated package(s)"
    yield PnpmProjectUpdateCommand(directory=directory)


async def run(
    ctx: OpContext,
    script: str,
    directory: str,
    *,
    args: str | list[str] | tuple[str, ...] | None = None,
    if_present: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Run a package.json script inside a pnpm project.

    Args:
        ctx (OpContext): Execution context for the operation.
        script (str): Name of the script to run.
        directory (str): Project directory holding package.json.
        args (str | list[str] | tuple[str, ...] | None, optional): Arguments to
            append after the script name. Defaults to None.
        if_present (bool, optional): Succeed quietly when the script does not exist.
            Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The pnpm run command, always (the operation is stateless).

    Descriptor types yielded on changes: ``PnpmRunCommand``.

    Note: Implementation details
        Descriptors are constructed in code order (``PnpmRunCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``pnpm.run`` parity: non-idempotent, so this always yields. pnpm
    # forwards arguments after the script name; its own ``--if-present`` flag
    # therefore comes first. The script, arguments and directory are quoted,
    # and the compound project command is self-wrapped in ``sh -c`` so elevated
    # execution covers both the directory change and pnpm. ``**kwargs`` absorbs
    # pyinfra's global arguments.
    arguments = (args,) if isinstance(args, str) else tuple(args or ())
    ctx.changed = True
    ctx.reason = f"run script {script}"
    yield PnpmRunCommand(
        script=script, directory=directory, args=arguments, if_present=if_present
    )
