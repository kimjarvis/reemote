# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``flatpak`` module: facts and operations in one source.
#
# Fact side: ``FlatpakPackage`` reports one installed flatpak package's
# identity (application id, ref and version) parsed from the indented label
# rows of ``flatpak info <package>``, and ``FlatpakPackages`` lists the bare
# ``flatpak list --app --columns=application`` IDs of installed applications.
# Each fact selects the system or user installation explicitly; ``FlatpakUpdates``
# lists application IDs with a pending update in that same installation. Like
# every fact they are phase-unaware: their ``process`` coroutine just gathers
# the raw value.
#
# Operation side: ``flatpak.packages`` installs, updates or removes flatpak
# applications, optionally from a named remote, through its
# ``FlatpakInstallCommand``/``FlatpakUpdateCommand``/``FlatpakRemoveCommand``
# descriptors. ``flatpak.latest`` is the dedicated install-and-update spelling.
# Operations are async generators that receive an ``OpContext``, await facts,
# set ``ctx.changed``/``ctx.reason``, and yield command descriptors; they never
# touch the host directly.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from functools import wraps
from typing import Any, ClassVar, Literal, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import Host


def _method_flag(method: str) -> str:
    """Return Flatpak's scope flag, rejecting unsupported scopes.

    Args:
        method (str): The ``method`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if method not in ("system", "user"):
        raise ValueError("flatpak method must be 'system' or 'user'")
    return f"--{method}"


def _parse_application_ids(output: Iterable[str]) -> list[str]:
    """Parse a one-column Flatpak application listing into unique IDs.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    apps: list[str] = []
    for raw in output:
        line = raw.strip()
        if not line or line in {"Application", "Application ID"}:
            continue
        if line not in apps:
            apps.append(line)
    return apps


# --- Facts -------------------------------------------------------------------


class FlatpakPackageInfo(TypedDict):
    """``FlatpakPackageInfo`` response fields.

    Returned by [`FlatpakPackage`][reemote.modules.flatpak.flatpak.FlatpakPackage].

    Attributes:
        id (str): The application's reverse-domain ID (the ``ID:`` row), e.g.
            ``"org.videolan.VLC"``.
        ref (str): The full install ref (the ``Ref:`` row), ``"app/org.videolan.VLC/x86_64/stable"``.
        version (str): The installed version read from the ``Version:`` row (``"3.0.21"``,
            ``"21.0-Omega"``); ``""`` when flatpak prints none (a runtime has no ``Version:`` row).

    Note: Implementation details
        One flatpak package's identity ([`FlatpakPackage`][reemote.modules.flatpak.flatpak.FlatpakPackage]'s entry). The bare singular [`FlatpakPackage`][reemote.modules.flatpak.flatpak.FlatpakPackage]
          slot is taken by the fact class, so the entry carries the ``Info`` suffix (the
          ``SnapPackageInfo`` / ``ApkPackageInfo`` / ``DebPackageInfo`` convention).

        A TypedDict rather than a class instance: the answer is an ordinary dict, so
          equality against a literal dict works and ``json.dumps`` serializes it directly. The
          three fields are the ``id``/``ref``/``version`` keys, already valid identifiers.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One flatpak package's identity (``FlatpakPackage``'s entry). The bare
    # singular ``FlatpakPackage`` slot is taken by the fact class, so the entry
    # carries the ``Info`` suffix (the ``SnapPackageInfo`` / ``ApkPackageInfo`` /
    # ``DebPackageInfo`` convention).
    #
    # A TypedDict rather than a class instance: the answer is an ordinary
    # dict, so equality against a literal dict works and ``json.dumps``
    # serializes it directly. The three fields are the
    # ``id``/``ref``/``version`` keys, already valid identifiers.

    id: str
    ref: str
    version: str


class FlatpakPackage:
    """Detailed information about one installed Flatpak application.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Application ID of the installed Flatpak package. | <em>required</em> |
    | `method` | `Literal['system', 'user']` | Which Flatpak installation to query: `'system'` selects the system installation and excludes user installs, `'user'` reads the invoking login user's installation. | `'system'` |

    **Commands:**

    ```bash
    flatpak info --system <package> 2>/dev/null || true
    flatpak info --user <package> 2>/dev/null || true
    ```

    **Returns:**

    ``FlatpakPackageInfo`` | None

    ::: reemote.modules.flatpak.flatpak.FlatpakPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``flatpak info <package>`` prints a block of label rows; the three tracked ones (``ID:``, ``Ref:``
          and ``Version:``) become one ``FlatpakPackageInfo`` (for example ``{"id": "org.videolan.VLC", "ref": "app/org.videolan.VLC/x86_64/stable", "version": "3.0.21"}``). The regexes are applied
          to the raw line (``re.match``), and each anchors on the row's leading indentation,
          so only the indented label rows are read: the unindented title line, the blank
          separators and every other label (``Arch``, ``Branch``, ``License``, ``Origin``,
          ``Collection``, ``Installation``, ``Installed``, ``Runtime``, ``Sdk`` and the commit block) never
          match. The ``version`` group is the narrowed ``[\\\\w\\\\d.-]+`` token, so the whole
          non-numeric suffix of ``21.0-Omega`` is kept.
        Two deliberate design choices, shared with the sibling [`snap.SnapPackage`][reemote.modules.snap.snap.SnapPackage]. Rather than
          gating on ``flatpak`` existing, the command is wrapped in ``2>/dev/null || true``: an absent
          package -- or a host without ``flatpak`` -- prints nothing to stdout (the ``error: ... not installed``
          line goes to stderr, suppressed) and exits non-zero, so the guard reads as
          empty output rather than raising ``CommandNotFoundError``. Instead of an empty-dict default
          (``{}``), reemote reports ``None``, the ``ApkPackage``/``DebPackage``/``RpmPackage``
          None-on-absent convention, so a caller tests ``info is not None``. A present package whose
          optional ``Version:`` row is simply absent (a runtime) reads that field as its
          empty-string default, keeping the entry's three keys always present. The
          package name is ``shlex``-quoted, so a caller-supplied name cannot break out of
          the argument. : The three tracked ``flatpak info`` rows, each result key mapped to the
          : regex that reads its value from the raw indented line.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # ``flatpak info <package>``
    # prints a block of label rows; the three tracked ones (``ID:``, ``Ref:``
    # and ``Version:``) become one ``FlatpakPackageInfo`` (for example
    # ``{"id": "org.videolan.VLC", "ref": "app/org.videolan.VLC/x86_64/stable",
    # "version": "3.0.21"}``). The regexes are applied to
    # the raw line (``re.match``), and each anchors on the row's leading
    # indentation, so only the indented label rows are read: the unindented
    # title line, the blank separators and every other label (``Arch``,
    # ``Branch``, ``License``, ``Origin``, ``Collection``, ``Installation``,
    # ``Installed``, ``Runtime``, ``Sdk`` and the commit block) never match. The
    # ``version`` group is the narrowed ``[\\w\\d.-]+`` token, so the
    # whole non-numeric suffix of ``21.0-Omega`` is kept.
    #
    # Two deliberate design choices, shared with the sibling
    # ``snap.SnapPackage``. Rather than gating on ``flatpak`` existing, the
    # command is wrapped in ``2>/dev/null || true``: an
    # absent package -- or a host without ``flatpak`` -- prints nothing to
    # stdout (the ``error: ... not installed`` line goes to stderr, suppressed)
    # and exits non-zero, so the guard reads as empty output rather than raising
    # ``CommandNotFoundError``. Instead of an empty-dict default (``{}``),
    # reemote reports ``None``, the
    # ``ApkPackage``/``DebPackage``/``RpmPackage`` None-on-absent convention, so
    # a caller tests ``info is not None``. A present package whose optional
    # ``Version:`` row is simply absent (a runtime) reads that field as its
    # empty-string default, keeping the entry's three keys always present. The
    # package name is ``shlex``-quoted, so a caller-supplied name cannot break
    # out of the argument.

    #: The three tracked ``flatpak info`` rows, each result key mapped to the
    #: regex that reads its value from the raw indented line.
    FIELD_REGEXES: ClassVar[dict[str, re.Pattern[str]]] = {
        "id": re.compile(r"^[ ]+ID:[ ]+(.*)$"),
        "ref": re.compile(r"^[ ]+Ref:[ ]+(.*)$"),
        "version": re.compile(r"^[ ]+Version:[ ]+([\w\d.-]+).*$"),
    }

    @classmethod
    def command(
        cls, package: str, method: Literal["system", "user"] = "system"
    ) -> str:
        """Shell reporting ``package``'s identity in the selected installation.

        ``flatpak info <package>`` prints the package's labelled rows. The ``package`` argument is
          ``shlex``-quoted, and the ``2>/dev/null || true`` tail swallows the non-zero exit an absent package
          (or a host without ``flatpak``) produces, so nothing reaches stdout and ``process``
          reports ``None``. ``method`` renders ``--system`` or ``--user`` so the read addresses the same
          installation as the operation.
        """
        scope = _method_flag(method)
        return f"flatpak info {scope} {shlex.quote(package)} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> FlatpakPackageInfo | None:
        """Parse ``flatpak info`` rows into a ``FlatpakPackageInfo``.

        Each raw line is matched against every tracked regex; a match writes its capture
          group into the corresponding field (the ``version`` group is the narrowed version
          token, the others the whole rest of the line). Fields never matched keep their
          empty-string default. Returns ``None`` when no tracked row matched at all -- an
          absent package printed nothing (the command's ``|| true`` guard). Pure and testable.
        """
        data: FlatpakPackageInfo = {"id": "", "ref": "", "version": ""}
        found = False
        for line in output:
            for key, regex in cls.FIELD_REGEXES.items():
                if match := regex.match(line):
                    data[key] = match.group(1)  # type: ignore[literal-required]
                    found = True
        if not found:
            return None
        return data

    @classmethod
    async def process(
        cls,
        host: Host,
        package: str,
        method: Literal["system", "user"] = "system",
    ) -> FlatpakPackageInfo | None:
        _method_flag(method)
        seam = (
            "flatpak_package_info"
            if method == "system"
            else "flatpak_user_package_info"
        )
        flatpak_package_info = getattr(host, seam, None)
        if flatpak_package_info is not None:
            # SimulatedHost seam: the package-keyed store holds the parsed
            # answers; a name absent from it reads as None, like an absent
            # package. Copy the dict so callers never mutate simulated state.
            info = flatpak_package_info.get(package)
            return dict(info) if info is not None else None
        # Real transport: query the package's identity over asyncssh.
        stdout = await host.run_shell(cls.command(package, method))
        return cls.parse(stdout.splitlines())


class FlatpakPackages:
    """The application IDs installed in the selected Flatpak installation.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `method` | `Literal['system', 'user']` | Which Flatpak installation to query: `'system'` selects the system installation and excludes user installs, `'user'` reads the invoking login user's installation. | `'system'` |

    **Commands:**

    ```bash
    flatpak list --system --app --columns=application 2>/dev/null || true
    flatpak list --user --app --columns=application 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``flatpak list --<method> --app --columns=application`` prints a single-column table whose first line is the ``Application ID`` header,
          so the header is discarded and every remaining row is one application ID (the
          dotted reverse-domain name, e.g. ``org.videolan.VLC``). The answer is a bare list of IDs,
          kept as that ``list[str]`` scalar-list shape (the same exception [`hardware.Ipv4Addrs`][reemote.modules.hardware.hardware.Ipv4Addrs] and the
          sibling [`snap.SnapPackages`][reemote.modules.snap.snap.SnapPackages] make: the answer is a list of scalars, not record dicts, so
          there is no field to wrap in an entry TypedDict). IDs come back in flatpak's
          own listing order, deduplicated at their first occurrence, and a blank body
          line is skipped rather than crash ``parse``.
        One deliberate choice, shared with [`snap.SnapPackages`][reemote.modules.snap.snap.SnapPackages]. Rather than gating on ``flatpak``
          existing, the command is wrapped in ``2>/dev/null || true``: a host without ``flatpak`` exits
          non-zero, so the guard reads as empty output rather than raising ``CommandNotFoundError``.
          Instead of an empty-list default (``[]``) for a host with nothing installed,
          reemote keeps the empty list for both the nothing-installed and the
          no-``flatpak``- binary cases, so a caller tests ``if packages:`` and never sees the tool's
          absence as an error. The header filter drops any line equal to the ``Application ID``
          header rather than only the first row, so a repeated header-looking line never
          leaks into the result.

        Transport uses ``run_shell`` transport.
    """

    # ``flatpak list --<method> --app
    # --columns=application`` prints a single-column table whose first line is
    # the ``Application ID`` header, so the header is discarded and every
    # remaining row is one application ID (the dotted reverse-domain name, e.g.
    # ``org.videolan.VLC``). The answer is a bare list of IDs, kept as that
    # ``list[str]`` scalar-list shape (the same exception
    # ``hardware.Ipv4Addrs`` and the sibling ``snap.SnapPackages`` make: the
    # answer is a list of scalars, not record dicts, so there is no field to
    # wrap in an entry TypedDict). IDs come back in flatpak's own listing
    # order, deduplicated at their first occurrence, and a blank body line is
    # skipped rather than crash ``parse``.
    #
    # One deliberate choice, shared with ``snap.SnapPackages``. Rather than
    # gating on ``flatpak`` existing, the command is
    # wrapped in ``2>/dev/null || true``: a host without ``flatpak`` exits
    # non-zero, so the guard reads as empty output rather than raising
    # ``CommandNotFoundError``. Instead of an empty-list default (``[]``) for
    # a host with nothing installed, reemote keeps
    # the empty list for both the nothing-installed and the no-``flatpak``-
    # binary cases, so a caller tests ``if packages:`` and never sees the tool's
    # absence as an error. The header filter drops any line equal to the
    # ``Application ID`` header rather than only the first row, so a repeated
    # header-looking line never leaks into the result.

    #: Shell listing the installed system application IDs over SSH. The
    #: ``2>/dev/null || true`` tail swallows the non-zero exit a host without
    #: ``flatpak`` produces, so an unavailable tool reads as ``[]``.
    COMMAND = "flatpak list --system --app --columns=application 2>/dev/null || true"

    @classmethod
    def command(cls, method: Literal["system", "user"] = "system") -> str:
        """Shell listing application IDs in the selected installation.

        """
        scope = _method_flag(method)
        return (
            f"flatpak list {scope} --app --columns=application "
            "2>/dev/null || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse ``flatpak list --columns=application`` rows into IDs.

        The ``Application ID`` header and any blank line are discarded; every remaining non-blank row
          contributes its stripped value -- one dotted application ID -- in listing order
          with duplicates dropped. Empty output -- nothing installed, or the guarded command
          on a host without ``flatpak`` -- reads as ``[]``. Pure and testable.
        """
        return _parse_application_ids(output)

    @classmethod
    async def process(
        cls, host: Host, method: Literal["system", "user"] = "system"
    ) -> list[str]:
        _method_flag(method)
        seam = (
            "flatpak_package_info"
            if method == "system"
            else "flatpak_user_package_info"
        )
        flatpak_package_info = getattr(host, seam, None)
        if flatpak_package_info is not None:
            # SimulatedHost seam: project the selected scope's package-keyed
            # store so the two Flatpak facts never disagree.
            return list(flatpak_package_info)
        # Real transport: list the installed flatpaks over asyncssh.
        stdout = await host.run_shell(cls.command(method))
        return cls.parse(stdout.splitlines())


class FlatpakUpdates:
    """Application IDs with a pending update, as ``list[str]``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `method` | `Literal['system', 'user']` | Which Flatpak installation to query: `'system'` selects the system installation and excludes user installs, `'user'` reads the invoking login user's installation. | `'system'` |

    **Commands:**

    ```bash
    flatpak remote-ls --system --app --updates --columns=application 2>/dev/null || true
    flatpak remote-ls --user --app --updates --columns=application 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``flatpak remote-ls --updates`` consults the configured remotes and prints only installed refs with a
          newer commit. ``--app`` keeps the answer application-only, matching [`FlatpakPackages`][reemote.modules.flatpak.flatpak.FlatpakPackages]; the
          explicit scope prevents a user installation from satisfying a system request
          (or vice versa). A host without Flatpak or without configured remotes reads as
          ``[]`` through the same tolerant guard as the other Flatpak facts.

        Transport uses ``run_shell`` transport.
    """

    # ``flatpak remote-ls --updates`` consults the configured remotes and
    # prints only installed refs with a newer commit. ``--app`` keeps the
    # answer application-only, matching ``FlatpakPackages``; the explicit
    # scope prevents a user installation from satisfying a system request (or
    # vice versa). A host without Flatpak or without configured remotes reads
    # as ``[]`` through the same tolerant guard as the other Flatpak facts.

    @classmethod
    def command(cls, method: Literal["system", "user"] = "system") -> str:
        """Shell listing application IDs with pending updates.

        """
        scope = _method_flag(method)
        return (
            f"flatpak remote-ls {scope} --app --updates "
            "--columns=application 2>/dev/null || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse ``flatpak remote-ls --updates`` rows into unique IDs.

        """
        return _parse_application_ids(output)

    @classmethod
    async def process(
        cls, host: Host, method: Literal["system", "user"] = "system"
    ) -> list[str]:
        _method_flag(method)
        updates = getattr(host, "flatpak_updates", None)
        if updates is not None:
            # SimulatedHost seam: one update set per installation scope.
            return sorted(updates.get(method, set()))
        stdout = await host.run_shell(cls.command(method))
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class FlatpakInstallCommand(Command):
    """``flatpak install --<method> --noninteractive [remote] <packages>``.

    The ``present=True`` direction of [`flatpak.packages`][reemote.modules.flatpak.flatpak.packages]. ``method`` renders ``--system`` or ``--user`` explicitly,
      so the command always mutates the same installation the [`FlatpakPackages`][reemote.modules.flatpak.flatpak.FlatpakPackages] fact read. The
      optional remote is the source Flatpak resolves each ID against; when it is ``None``
      the token is omitted and Flatpak falls back to its configured remotes. The remote
      and every application ID are shell-quoted.

    Yielded by ``_packages`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``remote``, ``method``.
    """

    packages: tuple[str, ...]
    remote: str | None = None
    method: Literal["system", "user"] = "system"

    def shell(self) -> str:
        parts = ["flatpak", "install", _method_flag(self.method), "--noninteractive"]
        if self.remote:
            parts.append(shlex.quote(self.remote))
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class FlatpakRemoveCommand(Command):
    """``flatpak uninstall --<method> --noninteractive <packages>``.

    The ``present=False`` direction of [`flatpak.packages`][reemote.modules.flatpak.flatpak.packages]. Flatpak takes no remote when removing -- the
      application is already resolved -- so this descriptor carries the IDs alone,
      shell-quoted.

    Yielded by ``_packages`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``method``.
    """

    packages: tuple[str, ...]
    method: Literal["system", "user"] = "system"

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return (
            f"flatpak uninstall {_method_flag(self.method)} "
            f"--noninteractive {names}"
        )


@dataclass(frozen=True)
class FlatpakUpdateCommand(Command):
    """``flatpak update --<method> --noninteractive <packages>``.

    The ``latest=True`` direction of [`flatpak.packages`][reemote.modules.flatpak.flatpak.packages] and the command yielded by [`flatpak.latest`][reemote.modules.flatpak.flatpak.latest]. Only IDs
      reported by [`FlatpakUpdates`][reemote.modules.flatpak.flatpak.FlatpakUpdates] reach this descriptor, so a converged installation never
      reports a change.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``method``.
    """

    packages: tuple[str, ...]
    method: Literal["system", "user"] = "system"

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return (
            f"flatpak update {_method_flag(self.method)} "
            f"--noninteractive {names}"
        )


async def _packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    remote: str | None = None,
    present: bool = True,
    latest: bool = False,
    method: Literal["system", "user"] = "system",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, update or remove Flatpak application packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Application
            IDs to ensure. Prefer tuples when building requests via ``op()``, since
            ``OperationRequest`` kwargs must stay hashable. Defaults to None.
        remote (str | None, optional): The remote to install the applications from
            (e.g. ``"flathub"``); omitted means Flatpak's configured remotes. Ignored when
            removing or updating. Defaults to None.
        present (bool, optional): Whether the applications should be installed.
            Defaults to True.
        latest (bool, optional): Update installed applications that have a pending
            update, while installing missing ones. The in-namespace [`FlatpakUpdates`][reemote.modules.flatpak.flatpak.FlatpakUpdates] fact gates
            the update set, so a converged host is a no-op. Ignored when ``present=False``.
            Defaults to False.
        method (Literal['system', 'user'], optional): Installation to manage. System
            installs write root-owned state and need escalation; user installs belong to
            the invoking login user and do not. Defaults to 'system'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Flatpak package commands.

    Descriptor types yielded on changes: ``FlatpakInstallCommand``, ``FlatpakUpdateCommand``, ``FlatpakRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, flatpak

        # Install system-wide from a named remote (root-owned state needs sudo)
        # -> flatpak install --system --noninteractive flathub org.videolan.VLC org.gimp.GIMP
        yield op(
            flatpak.packages,
            name="Install desktop applications from Flathub",
            packages=("org.videolan.VLC", "org.gimp.GIMP"),
            remote="flathub",
            sudo=True,
        )

        # Install for the invoking user; no escalation
        # -> flatpak install --user --noninteractive org.gnome.Calculator
        yield op(
            flatpak.packages,
            name="Install the GNOME calculator for the login user",
            packages=("org.gnome.Calculator",),
            method="user",
        )

        # Ensure installed applications are current; only pending updates run
        # -> flatpak update --system --noninteractive org.gimp.GIMP
        yield op(
            flatpak.packages,
            name="Update GIMP",
            packages=("org.gimp.GIMP",),
            latest=True,
            sudo=True,
        )

        # Remove applications (``remote`` is ignored)
        # -> flatpak uninstall --system --noninteractive org.gimp.GIMP
        yield op(
            flatpak.packages,
            name="Remove GIMP",
            packages=("org.gimp.GIMP",),
            present=False,
            sudo=True,
        )
        ```
    """

    # Install, update or remove Flatpak application packages, idempotently.
    #
    # ``FlatpakPackages`` supplies presence for the selected installation, and
    # ``FlatpakUpdates`` supplies the smaller set with a pending update. An
    # application ID absent under ``present=True`` is queued for install, one
    # present under ``present=False`` for removal, and under ``latest=True`` an
    # installed ID is updated only when ``FlatpakUpdates`` lists it. Presence is
    # a bare name-membership test: application IDs carry no version to compare.
    #
    # Commands run in a fixed yield order: install, then update, then remove.
    # System installs write root-owned state, so flag those requests ``sudo=True``;
    # user installs run as the invoking login user and must not elevate. The
    # ``remote`` applies to installs only. ``**kwargs`` absorbs global arguments
    # (``op()`` already strips ``name``/``sudo``/``su``/``doas``).
    _method_flag(method)
    reasons: list[str] = []

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if not requested:
        ctx.reason = "no packages requested"
        return

    # Strip and treat an empty remote as absent (``if remote:``).
    if remote is not None:
        remote = remote.strip() or None

    installed = await ctx.facts.get(FlatpakPackages, method=method)

    to_install: list[str] = []
    to_update: list[str] = []
    to_remove: list[str] = []
    for package_name in requested:
        if present:
            if package_name not in installed:
                to_install.append(package_name)
        elif package_name in installed:
            to_remove.append(package_name)

    if present and latest:
        installed_requested = [name for name in requested if name in installed]
        if installed_requested:
            updates = set(await ctx.facts.get(FlatpakUpdates, method=method))
            to_update = [name for name in installed_requested if name in updates]

    if present:
        if to_install:
            ctx.changed = True
            reasons.append(f"{len(to_install)} package(s) to install")
            yield FlatpakInstallCommand(
                packages=tuple(to_install), remote=remote, method=method
            )
        if to_update:
            ctx.changed = True
            reasons.append(f"{len(to_update)} package(s) to update")
            yield FlatpakUpdateCommand(packages=tuple(to_update), method=method)
        if not to_install and not to_update:
            reasons.append(
                "all packages present and up to date"
                if latest
                else "all packages present"
            )
    else:
        if to_remove:
            ctx.changed = True
            reasons.append(f"{len(to_remove)} package(s) to remove")
            yield FlatpakRemoveCommand(packages=tuple(to_remove), method=method)
        else:
            reasons.append("no packages to remove")

    ctx.reason = "; ".join(reasons)


@wraps(_packages, assigned=("__module__", "__doc__"))
async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    remote: str | None = None,
    present: bool = True,
    latest: bool = False,
    method: Literal["system", "user"] = "system",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Run the ``flatpak.packages`` operation.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): The ``packages``
            parameter. Defaults to None.
        remote (str | None, optional): The ``remote`` parameter. Defaults to None.
        present (bool, optional): The ``present`` parameter. Defaults to True.
        latest (bool, optional): The ``latest`` parameter. Defaults to False.
        method (Literal['system', 'user'], optional): The ``method`` parameter.
            Defaults to 'system'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """
    async for command in _packages(
        ctx,
        packages=packages,
        remote=remote,
        present=present,
        latest=latest,
        method=method,
        **kwargs,
    ):
        yield command


async def latest(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    remote: str | None = None,
    method: Literal["system", "user"] = "system",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure Flatpak applications are installed and current.

    This is the dedicated-operation spelling of ``flatpak.packages(..., latest=True)``. Missing applications are
      installed from ``remote`` (or Flatpak's configured remotes), and installed
      applications are updated only when [`FlatpakUpdates`][reemote.modules.flatpak.flatpak.FlatpakUpdates] reports a pending update.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Application
            IDs to ensure. Prefer tuples via ``op()``. Defaults to None.
        remote (str | None, optional): Remote used for missing applications.
            Defaults to None.
        method (Literal['system', 'user'], optional): Installation to manage.
            Defaults to 'system'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated install and update commands.

    Examples:

        ```python
        from reemote import flatpak, op

        yield op(
            flatpak.latest,
            name="Keep desktop applications current",
            packages=("org.videolan.VLC", "org.gimp.GIMP"),
            remote="flathub",
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """
    async for command in _packages(
        ctx,
        packages=packages,
        remote=remote,
        present=True,
        latest=True,
        method=method,
        **kwargs,
    ):
        yield command


__all__ = [
    "FlatpakInstallCommand",
    "FlatpakPackage",
    "FlatpakPackageInfo",
    "FlatpakPackages",
    "FlatpakRemoveCommand",
    "FlatpakUpdateCommand",
    "FlatpakUpdates",
    "latest",
    "packages",
]
