# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``snap`` module: facts and operations in one source.
#
# Fact side: ``SnapPackage`` reports one installed snap package's identity
# (name, publisher, snap-id, tracked channel and installed version) parsed
# from the labelled field rows of ``snap info <package>``, and
# ``SnapPackages`` lists the bare ``snap list`` names of every installed snap,
# and ``SnapOptions`` reads one snap's (or the virtual ``system`` namespace's)
# flattened configuration from ``snap get``.
# Like every fact they are phase-unaware: their ``process`` coroutine just
# gathers the raw value.
#
# Operation side: ``snap.package`` installs, removes, or switches the
# tracked channel of snap packages through its
# ``SnapInstallCommand``/``SnapRemoveCommand``/``SnapRefreshCommand``
# descriptors, and ``snap.options`` reconciles per-snap and system configuration
# through ``SnapOptionsSetCommand``. Operations are async generators that receive
# an ``OpContext``, await facts, set ``ctx.changed``/``ctx.reason``, and yield command
# descriptors; they never touch the host directly.

import json
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, ClassVar, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import CommandError, Host


def _compact_json(value: Any) -> str:
    """Render a JSON value deterministically for fact/request comparison.

    Args:
        value (Any): The ``value`` parameter.
    """
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


_EMPTY_CONFIG_RE = re.compile(
    r"^(?:(?:warning|error): no snap found for|error: snap .* not found)",
    re.MULTILINE,
)


# --- Facts -------------------------------------------------------------------


class SnapPackageInfo(TypedDict):
    """``SnapPackageInfo`` response fields.

    Returned by [`SnapPackage`][reemote.modules.snap.snap.SnapPackage].

    Attributes:
        name (str): The snap's name (the ``name:`` field), e.g. ``"lxd"``.
        publisher (str): The publisher as snap prints it, verification glyph
            included (``"Canonical✓"``, ``"Canonical**"``); ``""`` when the package reports none.
        snap_id (str): The snap's store id (the ``snap-id:`` field); ``""`` when snap
            prints none.
        channel (str): The tracked channel read from the ``tracking:`` row as ``<track>/<risk>``
            (``"4.0/stable"``, ``"latest/stable"``); the branch (a trailing ``/ubuntu-20.04``) is dropped. ``""`` when
            snap prints none.
        version (str): The installed version read from the ``installed:`` row (``"4.0.9-8e2046b"``);
            ``""`` when snap prints none.

    Note: Implementation details
        One snap package's identity ([`SnapPackage`][reemote.modules.snap.snap.SnapPackage]'s entry). The bare singular [`SnapPackage`][reemote.modules.snap.snap.SnapPackage] slot
          is taken by the fact class, so the entry carries the ``Info`` suffix (the
          ``ApkPackageInfo`` / ``DebPackageInfo`` / ``RpmPackageInfo`` convention).

        A TypedDict rather than a class instance: the answer is an ordinary dict, so
          equality against a literal dict works and ``json.dumps`` serializes it directly. The
          ``snap_id`` field renames the hyphenated ``snap-id`` key onto a valid identifier (the
          same label-to-key normalization ``ApkPackageInfo`` makes of apk's ``webpage``/``installed size``
          headers).

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One snap package's identity (``SnapPackage``'s entry). The bare
    # singular ``SnapPackage`` slot is taken by the fact class, so the entry
    # carries the ``Info`` suffix (the ``ApkPackageInfo`` / ``DebPackageInfo``
    # / ``RpmPackageInfo`` convention).
    #
    # A TypedDict rather than a class instance: the answer is an ordinary
    # dict, so equality against a literal dict works and ``json.dumps``
    # serializes it directly. The ``snap_id`` field renames the
    # hyphenated ``snap-id`` key onto a valid identifier (the same
    # label-to-key normalization ``ApkPackageInfo`` makes of apk's
    # ``webpage``/``installed size`` headers).

    name: str
    publisher: str
    snap_id: str
    channel: str
    version: str


class SnapPackage:
    """Detailed information about one installed snap package, as a ``SnapPackageInfo``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Name of the snap package inspected with `snap info`. | <em>required</em> |

    **Commands:**

    ```bash
    snap info <package> 2>/dev/null || true
    ```

    **Returns:**

    ``SnapPackageInfo`` | None

    ::: reemote.modules.snap.snap.SnapPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``snap info <package>`` prints a block of labelled rows; the five tracked ones become one
          ``SnapPackageInfo`` (for example ``{"name": "lxd", "publisher": "Canonical✓", "snap_id": "J60k4JY0HppjwOjW8dZdYc8obXKxujRu", "channel": "4.0/stable", "version": "4.0.9-8e2046b"}``). The regexes are applied to the raw line
          (``re.match``), so only the top-level, unindented field rows are read: the indented
          ``channels:`` table, the multi-line ``description: |`` body, the ``commands:``/``services:`` lists and the
          ``refresh-date:``/``store-url:`` rows never match. The ``channel`` is projected from ``tracking:`` down
          to ``<track>/<risk>`` (``4.0/stable/ubuntu-20.04`` -> ``"4.0/stable"``) and the ``version`` from ``installed:`` to the
          leading version token (``4.0.9-8e2046b (22753) 71MB -`` -> ``"4.0.9-8e2046b"``), via the narrowed capture groups.
        Two deliberate design choices. Rather than gating on ``snap`` existing, the
          command is wrapped in ``2>/dev/null || true``: a snap absent from the store -- or a host
          without ``snap`` -- prints nothing to stdout (the ``error: no snap found ...`` line goes to stderr,
          suppressed) and exits non-zero, so the guard reads as empty output rather than
          raising ``CommandNotFoundError``. A snap that exists in the store but is NOT installed still
          prints its store metadata (name/publisher/snap-id and the channels table) and
          exits zero, so presence cannot be keyed on empty output: ``parse`` keys it on
          the ``installed:`` row, which only an installed snap carries. Instead of an
          empty-dict default (``{}``), reemote reports ``None`` -- the
          ``ApkPackage``/``DebPackage``/``RpmPackage`` None-on-absent convention, so a caller tests
          ``info is not None``. A present package whose optional field is simply absent reads that
          field as its empty-string default, keeping the entry's five keys always
          present. The package name is ``shlex``-quoted, so a caller-supplied name cannot
          break out of the argument. : The five tracked ``snap info`` rows, each result key
          mapped to the : regex that reads its value from the raw line (``snap_id`` : reads
          the ``snap-id:`` row, ``channel`` the ``tracking:`` row and : ``version`` the ``installed:`` row).

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # ``snap info <package>`` prints a block of labelled rows; the five
    # tracked ones become one
    # ``SnapPackageInfo`` (for example ``{"name": "lxd", "publisher":
    # "Canonical✓", "snap_id": "J60k4JY0HppjwOjW8dZdYc8obXKxujRu", "channel":
    # "4.0/stable", "version": "4.0.9-8e2046b"}``). The regexes are applied
    # to the raw line (``re.match``), so only the top-level,
    # unindented field rows are read: the indented ``channels:`` table, the
    # multi-line ``description: |`` body, the ``commands:``/``services:`` lists
    # and the ``refresh-date:``/``store-url:`` rows never match. The
    # ``channel`` is projected from ``tracking:`` down to ``<track>/<risk>``
    # (``4.0/stable/ubuntu-20.04`` -> ``"4.0/stable"``) and the ``version``
    # from ``installed:`` to the leading version token
    # (``4.0.9-8e2046b            (22753)  71MB -`` -> ``"4.0.9-8e2046b"``),
    # via the narrowed capture groups.
    #
    # Two deliberate design choices. Rather than gating on ``snap``
    # existing, the command is wrapped in ``2>/dev/null || true``: a snap
    # absent from the store -- or a host without ``snap`` -- prints nothing to
    # stdout (the ``error: no snap found ...`` line goes to stderr, suppressed)
    # and exits non-zero, so the guard reads as empty output rather than
    # raising ``CommandNotFoundError``. A snap that exists in the store but is
    # NOT installed still prints its store metadata (name/publisher/snap-id and
    # the channels table) and exits zero, so presence cannot be keyed on empty
    # output: ``parse`` keys it on the ``installed:`` row, which only an
    # installed snap carries. Instead of an empty-dict default (``{}``),
    # reemote reports ``None`` -- the ``ApkPackage``/``DebPackage``/``RpmPackage``
    # None-on-absent convention, so a caller tests ``info is not None``. A
    # present package whose optional field is simply absent reads that field
    # as its empty-string default, keeping the entry's five keys always
    # present. The package name is ``shlex``-quoted, so a caller-supplied name
    # cannot break out of the argument.

    #: The five tracked ``snap info`` rows, each result key mapped to the
    #: regex that reads its value from the raw line (``snap_id``
    #: reads the ``snap-id:`` row, ``channel`` the ``tracking:`` row and
    #: ``version`` the ``installed:`` row).
    FIELD_REGEXES: ClassVar[dict[str, re.Pattern[str]]] = {
        "name": re.compile(r"^name:[ ]+(.*)"),
        "publisher": re.compile(r"^publisher:[ ]+(.*)"),
        "snap_id": re.compile(r"^snap-id:[ ]+(.*)"),
        "channel": re.compile(r"^tracking:[ ]+([\w\d.-]+/[\w\d.-]+)[/]?.*$"),
        "version": re.compile(r"^installed:[ ]+([\w\d.-]+).*$"),
    }

    @classmethod
    def command(cls, package: str) -> str:
        """Shell reporting ``package``'s identity over SSH.

        ``snap info <package>`` prints the package's labelled field rows. The ``package`` argument is
          ``shlex``-quoted, and the ``2>/dev/null || true`` tail swallows the non-zero exit a snap absent from
          the store (or a host without ``snap``) produces, so nothing reaches stdout. A snap
          that exists in the store but is not installed still prints its store metadata, so
          ``process`` keys presence on the ``installed:`` row rather than on empty output -- the
          ``DebPackage`` tolerance rather than a command-existence gate and an empty-dict answer.
        """
        return f"snap info {shlex.quote(package)} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> SnapPackageInfo | None:
        """Parse ``snap info`` field rows into a ``SnapPackageInfo``.

        Each raw line is matched against every tracked regex; a match writes its capture
          group into the corresponding field (the ``channel`` and ``version`` groups are the
          narrowed ``<track>/<risk>`` and version tokens, the others the whole rest of the line).
          Fields never matched keep their empty-string default. Returns ``None`` unless the
          ``installed:`` row matched -- the presence marker. ``snap info`` prints store metadata
          (``name``/``publisher``/``snap-id`` and the ``channels`` table) for any snap in the store,
          installed or not, so only the ``installed:`` row separates an installed snap from a
          store-only one; a snap absent from the store prints nothing (the command's
          ``|| true`` guard). Pure and testable.
        """
        data: SnapPackageInfo = {
            "name": "",
            "publisher": "",
            "snap_id": "",
            "channel": "",
            "version": "",
        }
        # Presence is the ``installed:`` row (the ``version`` field), not "any
        # tracked row matched": a store-only snap prints name/publisher/snap-id
        # but no ``installed:`` row, and must read as None so snap.package
        # installs it rather than refreshing a snap that is not there.
        installed = False
        for line in output:
            for key, regex in cls.FIELD_REGEXES.items():
                if match := regex.match(line):
                    data[key] = match.group(1)  # type: ignore[literal-required]
                    if key == "version":
                        installed = True
        if not installed:
            return None
        return data

    @classmethod
    async def process(cls, host: Host, package: str) -> SnapPackageInfo | None:
        snap_package_info = getattr(host, "snap_package_info", None)
        if snap_package_info is not None:
            # SimulatedHost seam: the package-keyed store holds the parsed
            # answers; a name absent from it reads as None, like an absent
            # package. Copy the dict so callers never mutate simulated state.
            info = snap_package_info.get(package)
            return dict(info) if info is not None else None
        # Real transport: query the package's fields over asyncssh.
        stdout = await host.run_shell(cls.command(package))
        return cls.parse(stdout.splitlines())


class SnapPackages:
    """The names of the installed snap packages.

    **Commands:**

    ```bash
    snap list 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``snap list`` prints a table whose first line is the ``Name Version Rev Tracking Publisher Notes`` header, so the header
          is discarded and each remaining row contributes its leading
          whitespace-delimited token -- the ``Name`` column. The answer is a bare list of
          names, kept as that ``list[str]`` scalar-list shape (the same exception ``Ipv4Addrs`` and
          the sibling ``PermissiveDomains`` make: the answer is a list of scalars, not record dicts,
          so there is no field to wrap in an entry TypedDict). Names come back in
          ``snap list``'s own listing order, deduplicated at their first occurrence (snap
          never repeats a name, so the dedup is a defensive no-op), and a blank body
          line -- which a naive ``split()[0]`` would raise on -- is skipped rather than crash
          ``parse``.
        One deliberate choice, shared with the sibling [`SnapPackage`][reemote.modules.snap.snap.SnapPackage]. Rather than gating on
          ``snap`` existing, the command is wrapped in ``2>/dev/null || true``: a host without ``snap``
          exits non-zero, so the guard reads as empty output rather than raising
          ``CommandNotFoundError``. An empty list (``[]``) is the answer for a host with nothing
          installed; reemote keeps that empty list for both the nothing-installed and
          the no-``snap``-binary cases, so a caller tests ``if packages:`` and never sees the
          tool's absence as an error.
        Seam note: ``process`` reads the *same* ``snap_package_info`` store the sibling [`SnapPackage`][reemote.modules.snap.snap.SnapPackage] and the
          [`snap.package`][reemote.modules.snap.snap.package] mutators edit, projecting its keys -- the installed names -- rather
          than owning a parallel list the mutators would have to keep in sync (the
          [`apt.AptPackages`][reemote.modules.apt.apt.AptPackages]/``apt_packages`` projection). The name set is therefore never inconsistent
          between the two facts on a simulated host.

        Transport uses ``run_shell`` transport.
    """

    # ``snap list`` prints a table
    # whose first line is the ``Name Version Rev Tracking Publisher Notes``
    # header, so the header is discarded and each remaining row contributes
    # its leading whitespace-delimited token -- the ``Name`` column. The
    # answer is a bare list of names, kept as that ``list[str]`` scalar-list
    # shape (the same exception ``Ipv4Addrs`` and the sibling
    # ``PermissiveDomains`` make: the answer is a list of scalars, not record
    # dicts, so there is no field to wrap in an entry TypedDict). Names come
    # back in ``snap list``'s own listing order, deduplicated at their first
    # occurrence (snap never repeats a name, so the dedup is a defensive
    # no-op), and a blank body line -- which a naive ``split()[0]`` would
    # raise on -- is skipped rather than crash ``parse``.
    #
    # One deliberate choice, shared with the sibling ``SnapPackage``. Rather
    # than gating on ``snap`` existing, the command is wrapped in
    # ``2>/dev/null || true``: a host without ``snap``
    # exits non-zero, so the guard reads as empty output rather than raising
    # ``CommandNotFoundError``. An empty list (``[]``) is the answer for a
    # host with nothing installed; reemote keeps that empty list for both
    # the nothing-installed and the
    # no-``snap``-binary cases, so a caller tests ``if packages:`` and never
    # sees the tool's absence as an error.
    #
    # Seam note: ``process`` reads the *same* ``snap_package_info`` store the
    # sibling ``SnapPackage`` and the ``snap.package`` mutators edit, projecting
    # its keys -- the installed names -- rather than owning a parallel list the
    # mutators would have to keep in sync (the ``apt.AptPackages``/``apt_packages``
    # projection). The name set is therefore never inconsistent between the two
    # facts on a simulated host.

    #: Shell listing the installed snaps over SSH. The ``2>/dev/null ||
    #: true`` tail swallows the non-zero exit a host without ``snap``
    #: produces, so an unavailable tool reads as ``[]`` (see the class
    #: comment), matching the sibling ``SnapPackage``'s guarded command.
    COMMAND = "snap list 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse ``snap list`` rows into installed snap names.

        The first line is the table header and is discarded; every remaining non-blank row
          yields its leading token, the ``Name`` column, in listing order with duplicates
          dropped. Empty output -- nothing installed, or the guarded command on a host
          without ``snap`` -- reads as ``[]``. Pure and testable.
        """
        names: list[str] = []
        for raw in list(output)[1:]:
            line = raw.strip()
            if not line:
                continue
            name = line.split()[0]
            if name not in names:
                names.append(name)
        return names

    @classmethod
    async def process(cls, host: Host) -> list[str]:
        snap_package_info = getattr(host, "snap_package_info", None)
        if snap_package_info is not None:
            # SimulatedHost seam: project the shared snap_package_info store's
            # keys -- the installed names the snap.package mutators edit -- so
            # the two snap facts can never disagree. The dict's key view is
            # copied into a fresh list so callers never mutate simulated state.
            return list(snap_package_info)
        # Real transport: list the installed snaps over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


# --- Facts -------------------------------------------------------------------


class SnapOptions:
    """The configuration of one snap, or snapd's system configuration.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Snap whose configuration is read with `snap get -d`; `system` selects snapd's own configuration. | `'system'` |

    **Commands:**

    ```bash
    snap get -d <package>
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
        TypeError: When an argument has an unsupported type.
        ValueError: When an argument value or host response fails validation.
        CommandError: When a yielded command exits with a non-zero status.

    Note: Implementation details
        Transport uses ``run_shell_result`` transport, retrying through ``run_shell_privileged_auto`` when the read is denied. ``parse`` works by matching rows with ``_EMPTY_CONFIG_RE``,
          decoding JSON output with ``json.loads``, returning ``{}`` when input is empty or
          unmatched.
    """

    @classmethod
    def command(cls, package: str) -> str:
        """Shell reading the configuration JSON document for ``package``.

        """
        return f"snap get -d {shlex.quote(package)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse ``snap get`` JSON into a flat string-valued mapping.

        """
        text = "\n".join(output).strip()
        if (
            not text
            or "has no configuration" in text
            or _EMPTY_CONFIG_RE.search(text)
        ):
            return {}
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid snap configuration JSON: {text}") from exc
        if not isinstance(value, dict):
            raise TypeError("snap configuration must be a JSON object")
        result: dict[str, str] = {}
        cls._flatten(value, result)
        return result

    @classmethod
    def _flatten(
        cls, value: dict[str, Any], result: dict[str, str], prefix: str = ""
    ) -> None:
        for key, item in value.items():
            full_key = f"{prefix}.{key}" if prefix else key
            if isinstance(item, dict):
                cls._flatten(item, result, full_key)
            elif isinstance(item, list):
                result[full_key] = _compact_json(item)
            else:
                result[full_key] = str(item)

    @classmethod
    async def process(cls, host: Host, package: str = "system") -> dict[str, str]:
        snap_options = getattr(host, "snap_options", None)
        if snap_options is not None:
            return dict(snap_options.get(package, {}))
        # Real transport: keep stderr visible so snapd's login-user denial
        # triggers an elevated re-read rather than looking like an empty
        # namespace. ``-d`` guarantees the JSON document the parser expects.
        command = cls.command(package)
        result = await host.run_shell_result(command)
        stdout = result.stdout or ""
        stderr = result.stderr or ""
        if "access denied (try with sudo)" in stderr.lower():
            stdout = await host.run_shell_privileged_auto(command)
        elif result.exit_status == 0:
            pass
        elif result.exit_status == 127 and (
            "snap: not found" in stderr.lower()
            or "snap: command not found" in stderr.lower()
        ):
            return {}
        else:
            combined = f"{stdout}\n{stderr}"
            if "has no configuration" in combined or _EMPTY_CONFIG_RE.search(combined):
                return {}
            raise CommandError(host.name, command, result.exit_status, stderr)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class SnapInstallCommand(Command):
    """``snap install [--classic] <packages> --channel=<channel>``: install snaps.

    The ``present=True`` direction of [`snap.package`][reemote.modules.snap.snap.package], rendered in the exact token order snap expects
      -- the confinement flag between the verb and the names, the channel option last.
      ``classic`` adds snap's ``--classic`` flag (confine-free access to system resources, the
      shape most non-store snaps need); it belongs to ``install`` only, so ``SnapRefreshCommand`` carries
      no such field. The package names and the channel are shell-quoted, so a
      metacharacter can never reach the remote shell unescaped -- a normal channel like
      ``latest/stable`` quotes to itself and renders verbatim.

    Yielded by [`package`][reemote.modules.snap.snap.package] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``channel``, ``classic``.
    """

    packages: tuple[str, ...]
    channel: str = "latest/stable"
    classic: bool = False

    def shell(self) -> str:
        command = "snap install"
        if self.classic:
            command += " --classic"
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"{command} {names} --channel={shlex.quote(self.channel)}"


@dataclass(frozen=True)
class SnapRefreshCommand(Command):
    """``snap refresh <packages> --channel=<channel>``: switch the tracked channel.

    The channel-change path of [`snap.package`][reemote.modules.snap.snap.package] (the ``snap refresh`` branch): yielded for an
      already-installed snap whose tracked ``channel`` differs from the requested one. snap
      has no separate "switch channel" verb -- a ``refresh`` carrying ``--channel`` is what moves
      an installed snap between channels -- so the descriptor names the tool's own verb.
      The names and the channel are shell-quoted as on ``SnapInstallCommand``.

    Yielded by [`package`][reemote.modules.snap.snap.package] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``channel``.
    """

    packages: tuple[str, ...]
    channel: str = "latest/stable"

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"snap refresh {names} --channel={shlex.quote(self.channel)}"


@dataclass(frozen=True)
class SnapRemoveCommand(Command):
    """``snap remove <packages>``: remove snaps.

    The ``present=False`` direction of [`snap.package`][reemote.modules.snap.snap.package] (the bare ``snap remove`` command). snap takes no channel
      or confinement flag when removing, so this descriptor carries the names alone,
      shell-quoted.

    Yielded by [`package`][reemote.modules.snap.snap.package] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``.
    """

    packages: tuple[str, ...]

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"snap remove {names}"


@dataclass(frozen=True)
class SnapOptionsSetCommand(Command):
    """``snap set -s <package> key=value ...``: update snap configuration.

    ``-s`` forces string storage, so JSON-looking values such as ``true``, ``false``,
      and ``null`` round-trip without changing type. Both the namespace and every
      assignment are shell-quoted. ``system`` is passed through unchanged, selecting
      snapd's global configuration namespace.

    Yielded by [`options`][reemote.modules.snap.snap.options] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``package``, ``options``.
    """

    package: str
    options: tuple[str, ...]

    def shell(self) -> str:
        assignments = " ".join(shlex.quote(option) for option in self.options)
        return f"snap set -s {shlex.quote(self.package)} {assignments}"


async def package(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    channel: str = "latest/stable",
    classic: bool = False,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, remove or re-channel snap packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Snaps to
            ensure. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Defaults to None.
        channel (str, optional): The tracking channel to install on or switch an
            installed snap to. Defaults to 'latest/stable'.
        classic (bool, optional): Whether to install with ``--classic`` confinement
            (access to system resources like traditional packages). Applies to the
            install direction only. Defaults to False.
        present (bool, optional): Whether the snaps should be installed. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated snap package commands.

    Descriptor types yielded on changes: ``SnapInstallCommand``, ``SnapRefreshCommand``, ``SnapRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, snap

        # Install snaps (snap writes system state under /snap, so elevate with sudo)
        yield op(
            snap.package,
            name="Install baseline snaps",
            packages=("helix", "bat"),
            sudo=True,
        )

        # Install a classic-confined snap on a specific channel
        yield op(
            snap.package,
            name="Install code with the latest candidate channel",
            packages=("code",),
            channel="latest/candidate",
            classic=True,
            sudo=True,
        )

        # Switch an installed snap to another channel (renders snap refresh --channel=...)
        yield op(
            snap.package,
            name="Move lxd to the 5.21 track",
            packages=("lxd",),
            channel="5.21/stable",
            sudo=True,
        )

        # Remove snaps
        yield op(
            snap.package,
            name="Remove bat",
            packages=("bat",),
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SnapPackage`][reemote.modules.snap.snap.SnapPackage].
        Early-return gates skip yielding when ``not requested`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``no packages requested``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SnapInstallCommand`` then ``SnapRefreshCommand`` then ``SnapRemoveCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # Install, remove or re-channel snap packages, idempotently.
    #
    # Idempotence comes from the ``SnapPackage`` fact, awaited once per
    # requested snap: ``None`` means "not installed", and an installed entry
    # carries the tracked ``channel`` to compare against. That per-package
    # read deliberately replaces a two-fact design -- one could first ask
    # ``SnapPackages`` (the bare ``snap list`` names) whether a snap is
    # installed and only then read ``SnapPackage`` for its channel,
    # but ``SnapPackage``'s None-on-absent answer already carries the same
    # presence information for the handful of names a request names, so one
    # fact serves both questions here (the ``SnapPackages`` fact exists for
    # callers wanting the whole fleet listing in one cheap call). A present
    # snap whose channel differs yields the channel switch -- a ``refresh``
    # (snap has no separate ``switch`` verb); an absent one under
    # ``present=False`` is the
    # no-op reported as ``snap package X is not installed``, folded
    # into the shared ``"no packages to remove"`` reason the apt/dnf/apk
    # package operations use.
    #
    # Commands run in a fixed yield order: install, then remove, then
    # refresh. Installing, removing and refreshing all write system state, so
    # flag the request ``sudo=True`` (Ubuntu -- the snap fleet -- carries
    # passwordless ``sudo`` by default, unlike the Alpine/apk hosts). The
    # fact read itself is unprivileged: ``snap info`` is world-readable.
    # ``**kwargs`` absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``/``doas``).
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

    to_install: list[str] = []
    to_remove: list[str] = []
    to_refresh: list[str] = []
    # Intentionally not a <pkg>=<version> version-pin gate (cf. #81's fnmatch
    # family): snap keys presence on the installed row and re-channels on an
    # exact channel-name compare, so there is no glob-matchable version here.
    for package_name in requested:
        info = await ctx.facts.get(SnapPackage, package_name)
        if present:
            if info is None:
                to_install.append(package_name)
            elif info["channel"] != channel:
                to_refresh.append(package_name)
        elif info is not None:
            to_remove.append(package_name)

    if present:
        if to_install:
            ctx.changed = True
            reasons.append(f"{len(to_install)} package(s) to install")
            yield SnapInstallCommand(
                packages=tuple(to_install), channel=channel, classic=classic
            )
        if to_refresh:
            ctx.changed = True
            reasons.append(f"{len(to_refresh)} package(s) to refresh")
            yield SnapRefreshCommand(packages=tuple(to_refresh), channel=channel)
        if not to_install and not to_refresh:
            reasons.append("all packages present")
    else:
        if to_remove:
            ctx.changed = True
            reasons.append(f"{len(to_remove)} package(s) to remove")
            yield SnapRemoveCommand(packages=tuple(to_remove))
        else:
            reasons.append("no packages to remove")

    ctx.reason = "; ".join(reasons)


def _parse_option(option: str) -> tuple[str | None, str, str]:
    """Split one ``[snap:]key=value`` assignment into its three parts.

    Args:
        option (str): The ``option`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    match = re.fullmatch(
        r"(?:(?P<snap>[^:=\s]+):)?(?P<key>[^=:\s][^=:]*)=(?P<value>.*)", option
    )
    if match is None or not match.group("key").strip():
        raise ValueError(f"Invalid snap option {option!r}; expected [snap:]key=value")
    value = match.group("value").strip()
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        pass
    else:
        if isinstance(parsed, list):
            value = _compact_json(parsed)
    return match.group("snap"), match.group("key").strip(), value


async def options(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...],
    options: str | list[str] | tuple[str, ...],
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure snap configuration options have the requested values.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...]): Snap names to configure. Use
            ``"system"`` for snapd's global configuration namespace.
        options (str | list[str] | tuple[str, ...]): Assignments in ``key=value`` form,
            applied to every named snap, or ``snap:key=value`` form, applied only to the named
            snap. Array-valued assignments are canonicalized to compact JSON before
            comparison. An empty value is snapd's own unset form: ``proxy.http=`` clears the
            option. Prefer tuples when building requests via ``op()``.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
        snap set -s <package> <key>=<value> ...
        ```

        One ``snap set -s`` command per namespace whose values differ.

        A write to ``system`` configures snapd itself rather than one snap, so it changes
        how every later store transaction on the host reaches the store -- a placeholder
        proxy there fails unrelated installs with ``proxyconnect tcp: ... no such host``.
        Reverse such a write in the same deploy, or in the teardown that follows it.

    Descriptor types yielded on changes: ``SnapOptionsSetCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, snap

        # Configure one installed snap
        yield op(
            snap.options,
            name="Configure lxd",
            packages=("lxd",),
            options=("daemon.user.group=lxd",),
            sudo=True,
        )

        # Target one snap among several with the ``snap:key=value`` prefix
        yield op(
            snap.options,
            name="Configure lxd among several snaps",
            packages=("lxd", "microk8s"),
            options=("lxd:daemon.user.group=lxd",),
            sudo=True,
        )

        # Configure snapd's global system namespace (fleet-wide: every later store
        # transaction on the host routes through it, so unset it again with an empty
        # value, as the last request below does)
        yield op(
            snap.options,
            name="Configure snapd proxy",
            packages=("system",),
            options=(
                "proxy.http=http://snap-proxy.invalid:3128/",
                "proxy.https=http://snap-proxy.invalid:3128/",
            ),
            sudo=True,
        )

        # Clear it again -- an empty value is snapd's unset form
        yield op(
            snap.options,
            name="Unset the snapd proxy",
            packages=("system",),
            options=("proxy.http=", "proxy.https="),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SnapOptions`][reemote.modules.snap.snap.SnapOptions].
        Early-return gates skip yielding when ``not requested_packages`` or ``not requested_options`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``no packages requested``; ``no options requested``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SnapOptionsSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The caller is responsible for installing ordinary snaps first; ``system``
    # is virtual and needs no package request. Reads try the login user first and
    # retry denied reads with the host-selected privilege method; writes mutate
    # snapd's root-owned configuration and need elevation.
    requested_packages = (packages,) if isinstance(packages, str) else tuple(packages)
    requested_options = (options,) if isinstance(options, str) else tuple(options)
    if not requested_packages:
        ctx.reason = "no packages requested"
        return
    if not requested_options:
        ctx.reason = "no options requested"
        return

    names = tuple(dict.fromkeys(requested_packages))
    assignments: dict[str, dict[str, str]] = {name: {} for name in names}
    for option in requested_options:
        target, key, value = _parse_option(option)
        targets = names if target is None else (target,)
        for name in targets:
            if name not in assignments:
                raise ValueError(
                    f"Snap option {option!r} refers to snap {name!r} "
                    "which is not in the requested packages"
                )
            assignments[name][key] = value

    reasons: list[str] = []
    for name in names:
        current = await ctx.facts.get(SnapOptions, name)
        changed = {
            key: value
            for key, value in assignments[name].items()
            if current.get(key) != value
        }
        if changed:
            ctx.changed = True
            reasons.append(f"{len(changed)} option(s) to set for {name}")
            yield SnapOptionsSetCommand(
                package=name,
                options=tuple(f"{key}={value}" for key, value in changed.items()),
            )
    ctx.reason = "; ".join(reasons) if reasons else "snap options already configured"


__all__ = [
    "SnapInstallCommand",
    "SnapOptions",
    "SnapOptionsSetCommand",
    "SnapPackage",
    "SnapPackageInfo",
    "SnapPackages",
    "SnapRefreshCommand",
    "SnapRemoveCommand",
    "options",
    "package",
]
