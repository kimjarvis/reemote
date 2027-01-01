# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Facts and operations for managing Ruff on remote hosts.

import copy
import json
import math
import posixpath
import shlex
from collections.abc import AsyncGenerator, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import Host
from ..files import files

__all__ = [
    "RuffCheckIssues",
    "RuffFormatCommand",
    "RuffFormatDiff",
    "RuffInstallCommand",
    "RuffIssue",
    "RuffLintCommand",
    "RuffPath",
    "RuffVersion",
    "check",
    "config",
    "fix",
    "format",
    "installed",
]


# --- Facts ---


class RuffIssue(TypedDict):
    """``RuffIssue`` response fields.

    Returned by [`RuffCheckIssues`][reemote.modules.ruff.ruff.RuffCheckIssues].

    Attributes:
        code (str): The diagnostic code, such as ``F401``.
        message (str): The human-readable diagnostic message.
        filename (str): Absolute path to the affected file.
        location (dict[str, int]): One-based ``row`` and ``column`` of the start.
        end_location (dict[str, int]): One-based ``row`` and ``column`` of the end.
        fix (dict[str, Any] | None): Fix metadata, or None when no fix is available.
        name (str): The kebab-case rule name.
        severity (str): The diagnostic severity.
        url (str): Documentation URL for the rule.
        noqa_row (int): Row where a ``noqa`` suppression would apply.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    code: str
    message: str
    filename: str
    location: dict[str, int]
    end_location: dict[str, int]
    fix: dict[str, Any] | None
    name: str
    severity: str
    url: str
    noqa_row: int


class RuffVersion:
    """Return the installed Ruff version, or None when Ruff is unavailable.

    **Commands:**

    ```bash
    command -v ruff >/dev/null 2>&1 || exit 0; ruff --version
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Maps ``ruff --version`` to a version string. The command lookup guard
          makes an absent binary a normal None result rather than the transport's
          special exit-127 CommandNotFoundError.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # The proposal's fact maps ``ruff --version`` to a version string. The
    # command lookup guard makes an absent binary a normal None result rather
    # than the transport's special exit-127 CommandNotFoundError.
    COMMAND = "command -v ruff >/dev/null 2>&1 || exit 0; ruff --version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Extract the version token from ``ruff --version`` output.

        """
        for line in output:
            tokens = line.strip().split()
            if len(tokens) >= 2 and tokens[0] == "ruff":
                return tokens[1]
            if len(tokens) == 1 and tokens[0] != "ruff":
                return tokens[0]
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        state = getattr(host, "ruff_version", None)
        if state is not None:
            # SimulatedHost uses an empty string as its deterministic absent
            # baseline because None means "no simulated seam" to facts.
            return state or None
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse([stdout])


class RuffPath:
    """Return the Ruff executable path, or None when Ruff is unavailable.

    **Commands:**

    ```bash
    command -v ruff 2>/dev/null || true
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        A shell builtin lookup avoids assuming a particular installer or binary
          directory. The guard also masks exit 127 on hosts without the binary.

        Transport uses ``run_shell`` transport.
    """

    # A shell builtin lookup avoids assuming a particular installer or binary
    # directory. The guard also masks exit 127 on hosts without the binary.
    COMMAND = "command -v ruff 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Return the first non-empty executable path.

        """
        return next((line.strip() for line in output if line.strip()), None)

    @classmethod
    async def process(cls, host: Host) -> str | None:
        state = getattr(host, "ruff_path", None)
        if state is not None:
            return state or None
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse([stdout])


def _with_cwd(command: str, cwd: str | None) -> str:
    """Run the ``ruff._with_cwd`` helper.

    Args:
        command (str): The ``command`` parameter.
        cwd (str | None): The ``cwd`` parameter.
    """
    if cwd is None:
        return command
    return f"cd {shlex.quote(cwd)} && {command}"


def _check_options(
    paths: Sequence[str],
    select: Sequence[str] | None,
    ignore: Sequence[str] | None,
    config: str | None,
) -> str:
    """Run the ``ruff._check_options`` helper.

    Args:
        paths (Sequence[str]): The ``paths`` parameter.
        select (Sequence[str] | None): The ``select`` parameter.
        ignore (Sequence[str] | None): The ``ignore`` parameter.
        config (str | None): The ``config`` parameter.
    """
    parts = ["ruff", "check", "--output-format", "json"]
    if select:
        parts.extend(["--select", ",".join(select)])
    if ignore:
        parts.extend(["--ignore", ",".join(ignore)])
    if config is not None:
        parts.extend(["--config", config])
    parts.extend(paths)
    return " ".join(shlex.quote(part) for part in parts)


class RuffCheckIssues:
    """Return Ruff lint diagnostics for the selected paths.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `paths` | `Sequence[str]` | Files or directories passed to Ruff; defaults to the current directory `'.'`. | `('.',)` |
    | `select` | <code>Sequence[str] &#124; None</code> | Optional rule codes passed as a comma-separated `--select` list; `None` uses Ruff's configured rule selection. | `None` |
    | `ignore` | <code>Sequence[str] &#124; None</code> | Optional rule codes passed as a comma-separated `--ignore` list; `None` ignores no extra rules. | `None` |
    | `config` | <code>str &#124; None</code> | Optional explicit configuration file passed as `--config`; `None` discovers configuration normally. | `None` |
    | `cwd` | <code>str &#124; None</code> | Optional remote working directory the command runs in (`cd <cwd> && ...`); `None` runs in the login directory. | `None` |

    **Commands:**

    ```bash
    ruff check --output-format json [--select <rules>] [--ignore <rules>] [--config <path>] <paths>
    ```

    **Returns:**

    ``list[RuffIssue]``

    ::: reemote.modules.ruff.ruff.RuffIssue
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Ruff exits 1 when diagnostics exist; reemote's shell transport tolerates
          ordinary non-zero statuses for facts, so both clean and diagnosed runs reach
          the JSON parser. Exit 127 still raises CommandNotFoundError.

        Transport uses ``run_shell`` transport. ``parse`` works by decoding JSON output with
          ``json.loads``, returning ``deepcopy`` results so callers never mutate simulated state,
          returning ``[]`` when input is empty or unmatched.
    """

    # Ruff exits 1 when diagnostics exist; reemote's shell transport tolerates
    # ordinary non-zero statuses for facts, so both clean and diagnosed runs
    # reach the JSON parser. Exit 127 still raises CommandNotFoundError.
    @classmethod
    def command(
        cls,
        paths: Sequence[str] = (".",),
        select: Sequence[str] | None = None,
        ignore: Sequence[str] | None = None,
        config: str | None = None,
        cwd: str | None = None,
    ) -> str:
        return _with_cwd(
            _check_options(paths, select, ignore, config),
            cwd,
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[RuffIssue]:
        """Parse Ruff's JSON diagnostic array, ignoring malformed payloads.

        """
        try:
            decoded = json.loads("\n".join(output))
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
            return []
        if not isinstance(decoded, list):
            return []
        return [copy.deepcopy(entry) for entry in decoded if isinstance(entry, dict)]

    @classmethod
    async def process(
        cls,
        host: Host,
        paths: Sequence[str] = (".",),
        select: Sequence[str] | None = None,
        ignore: Sequence[str] | None = None,
        config: str | None = None,
        cwd: str | None = None,
    ) -> list[RuffIssue]:
        state = getattr(host, "ruff_check_issues", None)
        if state is not None:
            return copy.deepcopy(state)
        stdout = await host.run_shell(
            cls.command(paths, select, ignore, config, cwd),
        )
        # Keep stdout intact: splitlines() would alter valid JSON strings that
        # contain Unicode line-separator characters.
        return cls.parse([stdout])


class RuffFormatDiff:
    """Return Ruff's formatting diff, or an empty string when already formatted.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `paths` | `Sequence[str]` | Files or directories passed to Ruff; defaults to the current directory `'.'`. | `('.',)` |
    | `config` | <code>str &#124; None</code> | Optional explicit configuration file passed as `--config`; `None` discovers configuration normally. | `None` |
    | `cwd` | <code>str &#124; None</code> | Optional remote working directory the command runs in (`cd <cwd> && ...`); `None` runs in the login directory. | `None` |

    **Commands:**

    ```bash
    ruff format --check --diff [--config <path>] <paths>
    ```

    **Returns:**

    ``str``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Exit 1 means at least one file would change and is the normal fact result; the
          unified diff itself is written to stdout by Ruff.

        Transport uses ``run_shell`` transport.
    """

    # Exit 1 means at least one file would change and is the normal fact result;
    # the unified diff itself is written to stdout by Ruff.
    @classmethod
    def command(
        cls,
        paths: Sequence[str] = (".",),
        config: str | None = None,
        cwd: str | None = None,
    ) -> str:
        parts = ["ruff", "format", "--check", "--diff"]
        if config is not None:
            parts.extend(["--config", config])
        parts.extend(paths)
        return _with_cwd(" ".join(shlex.quote(part) for part in parts), cwd)

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Join stdout lines without discarding meaningful diff whitespace.

        """
        return "\n".join(output).rstrip("\n")

    @classmethod
    async def process(
        cls,
        host: Host,
        paths: Sequence[str] = (".",),
        config: str | None = None,
        cwd: str | None = None,
    ) -> str:
        state = getattr(host, "ruff_format_diff", None)
        if state is not None:
            return state
        stdout = await host.run_shell(cls.command(paths, config, cwd))
        return cls.parse([stdout])


# --- Operations ---


@dataclass(frozen=True)
class RuffInstallCommand(Command):
    """Install, upgrade, reinstall, or remove Ruff with a supported installer.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``installer``, ``version``, ``present``.
    """

    installer: Literal["uv", "pipx", "pip"]
    version: str | None
    present: bool

    def shell(self) -> str:
        package = "ruff" if self.version is None else f"ruff=={self.version}"
        if not self.present:
            if self.installer == "uv":
                return "uv tool uninstall ruff"
            if self.installer == "pipx":
                return "pipx uninstall ruff"
            return "pip uninstall -y ruff"
        if self.installer == "uv":
            return f"uv tool install --force {shlex.quote(package)}"
        if self.installer == "pipx":
            return f"pipx install --force {shlex.quote(package)}"
        return f"pip install --upgrade {shlex.quote(package)}"


def _installer_command(
    installer: Literal["uv", "pipx", "pip"],
    version: str | None,
    present: bool,
) -> RuffInstallCommand:
    """Run the ``ruff._installer_command`` helper.

    Args:
        installer (Literal['uv', 'pipx', 'pip']): The ``installer`` parameter.
        version (str | None): The ``version`` parameter.
        present (bool): The ``present`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if installer not in ("uv", "pipx", "pip"):
        raise ValueError("installer must be 'uv', 'pipx' or 'pip'")
    return RuffInstallCommand(
        installer=installer,
        version=version,
        present=present,
    )


async def installed(
    ctx: OpContext,
    present: bool = True,
    version: str | None = None,
    installer: Literal["uv", "pipx", "pip"] = "uv",
    bin_dir: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, pin, relocate-check, or remove Ruff.

    Args:
        ctx (OpContext): Execution context for the operation.
        present (bool, optional): Whether Ruff should be installed. Defaults to
            True.
        version (str | None, optional): Exact version to require. Defaults to None.
        installer (Literal['uv', 'pipx', 'pip'], optional): Installer to use:
            ``uv``, ``pipx``, or ``pip``. Defaults to 'uv'.
        bin_dir (str | None, optional): Expected parent directory of the Ruff
            executable. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The installer command, only when Ruff is missing or differs.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RuffVersion`][reemote.modules.ruff.ruff.RuffVersion], [`RuffPath`][reemote.modules.ruff.ruff.RuffPath].
        Early-return gates skip yielding when ``not present`` or ``version_matches and placement_matches`` or ``current_version is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``ruff is not installed``; ``ruff is installed, will remove it``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
    """

    # This implements the proposal rather than an existing pyinfra operation.
    # ``standalone`` is deliberately unsupported because the proposal does not
    # define its download URL, platform mapping, or checksum policy. ``bin_dir``
    # is a placement assertion: installers retain control of their own binary
    # layout, and a mismatch triggers a forced reinstall. For root-owned tool
    # directories, flag the request ``sudo=True``.
    command = _installer_command(installer, version, present)
    current_version = await ctx.facts.get(RuffVersion)

    if not present:
        if current_version is None:
            ctx.reason = "ruff is not installed"
            return
        ctx.changed = True
        ctx.reason = "ruff is installed, will remove it"
        yield command
        return

    current_path = None
    if bin_dir is not None:
        current_path = await ctx.facts.get(RuffPath)

    version_matches = current_version is not None and (
        version is None or current_version == version
    )
    placement_matches = bin_dir is None or (
        current_path is not None
        and posixpath.dirname(current_path) == posixpath.normpath(bin_dir)
    )

    if version_matches and placement_matches:
        detail = f"ruff {current_version} is installed"
        if bin_dir is not None:
            detail += f" in {bin_dir}"
        ctx.reason = detail
        return

    if current_version is None:
        reason = "ruff is not installed, will install it"
    elif not version_matches:
        reason = f"ruff {current_version} differs from {version}, will reinstall it"
    else:
        reason = f"ruff is not installed in {bin_dir}, will reinstall it"
    ctx.changed = True
    ctx.reason = reason
    yield command


def _toml_key(key: str) -> str:
    """Run the ``ruff._toml_key`` helper.

    Args:
        key (str): The ``key`` parameter.
    """
    if key and all(char.isalnum() or char in "_-" for char in key) and key.isascii():
        return key
    return json.dumps(key, ensure_ascii=False)


def _toml_value(value: Any) -> str:
    """Run the ``ruff._toml_value`` helper.

    Args:
        value (Any): The ``value`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("TOML floats must be finite")
        return repr(value)
    if isinstance(value, tuple):
        if value and all(
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[0], str)
            for item in value
        ):
            return (
                "{ "
                + ", ".join(
                    f"{_toml_key(key)} = {_toml_value(item)}"
                    for key, item in value
                )
                + " }"
            )
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    raise ValueError(
        f"unsupported TOML configuration value: {type(value).__name__}",
    )


def _toml_dumps(config: tuple[tuple[str, Any], ...]) -> str:
    """Run the ``ruff._toml_dumps`` helper.

    Args:
        config (tuple[tuple[str, Any], ...]): The ``config`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not all(isinstance(item, tuple) and len(item) == 2 for item in config):
        raise ValueError("config must be a tuple of (key, value) pairs")
    return "".join(
        f"{_toml_key(key)} = {_toml_value(value)}\n"
        for key, value in config
    )


async def config(
    ctx: OpContext,
    path: str = "ruff.toml",
    config: tuple[tuple[str, Any], ...] | None = None,
    present: bool = True,
    user: str | None = None,
    group: str | None = None,
    mode: str = "0644",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage a Ruff TOML configuration file.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str, optional): Remote configuration path. Defaults to 'ruff.toml'.
        config (tuple[tuple[str, Any], ...] | None, optional): Hashable TOML
            key/value pairs. Nested tables are tuples of pairs and arrays are tuples.
            Defaults to None.
        present (bool, optional): Whether the configuration should exist. Defaults
            to True.
        user (str | None, optional): Owner user. Defaults to None.
        group (str | None, optional): Owner group. Defaults to None.
        mode (str, optional): Octal permission mode. Defaults to '0644'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    File transfer, installation, and metadata commands when needed.

    Note: Implementation details
        Early-return gates skip yielding when ``not present`` or ``install_changed`` holds, leaving
          ``ctx.changed`` unset for that branch.
    """

    # The proposal's dict is represented as tuple-of-pairs because OperationRequest
    # hashing rejects dictionaries and lists. The small TOML renderer is local and
    # deterministic, so both deploy phases produce byte-identical spool content.
    # Content writes delegate to files.install for spool-and-install behavior;
    # when that writes, its install command already applies the requested
    # metadata. Only an unchanged content write needs a separate files.file
    # pass to converge metadata drift.
    if not present:
        async for command in files.file(
            ctx,
            path=path,
            present=False,
            user=user,
            group=group,
            mode=mode,
        ):
            yield command
        return

    content = _toml_dumps(config or ())
    async for command in files.install(
        ctx,
        content=content,
        dest=path,
        mode=mode,
        user=user,
        group=group,
    ):
        yield command
    install_changed = ctx.changed
    if install_changed:
        return

    async for command in files.file(
        ctx,
        path=path,
        present=True,
        user=user,
        group=group,
        mode=mode,
    ):
        yield command
    file_changed = ctx.changed
    file_reason = ctx.reason

    ctx.changed = file_changed
    ctx.reason = file_reason or f"ruff configuration {path} converged"


@dataclass(frozen=True)
class RuffLintCommand(Command):
    """Render a Ruff lint command with optional fixes and rule selection.

    Yielded by [`fix`][reemote.modules.ruff.ruff.fix] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``paths``, ``select``, ``ignore``, ``config``, ``cwd``, ``fix``, ``unsafe_fixes``.
    """

    paths: tuple[str, ...]
    select: tuple[str, ...]
    ignore: tuple[str, ...]
    config: str | None
    cwd: str | None
    fix: bool
    unsafe_fixes: bool

    def shell(self) -> str:
        parts = ["ruff", "check"]
        if self.fix:
            parts.append("--fix")
        if self.unsafe_fixes:
            parts.append("--unsafe-fixes")
        if self.select:
            parts.extend(["--select", ",".join(self.select)])
        if self.ignore:
            parts.extend(["--ignore", ",".join(self.ignore)])
        if self.config is not None:
            parts.extend(["--config", self.config])
        parts.extend(self.paths)
        return _with_cwd(" ".join(shlex.quote(part) for part in parts), self.cwd)


def _has_applicable_fix(issue: dict[str, Any], unsafe_fixes: bool) -> bool:
    """Run the ``ruff._has_applicable_fix`` helper.

    Args:
        issue (dict[str, Any]): The ``issue`` parameter.
        unsafe_fixes (bool): The ``unsafe_fixes`` parameter.
    """
    fix = issue.get("fix")
    if not isinstance(fix, dict):
        return False
    applicability = fix.get("applicability", "safe")
    return applicability == "safe" or (
        unsafe_fixes and applicability == "unsafe"
    )


async def fix(
    ctx: OpContext,
    paths: tuple[str, ...] = (".",),
    select: tuple[str, ...] | None = None,
    ignore: tuple[str, ...] | None = None,
    unsafe_fixes: bool = False,
    config: str | None = None,
    cwd: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply Ruff automatic fixes only when applicable diagnostics exist.

    Args:
        ctx (OpContext): Execution context for the operation.
        paths (tuple[str, ...], optional): Files or directories to lint. Defaults to
            ('.',).
        select (tuple[str, ...] | None, optional): Rule codes to enable. Defaults to
            None.
        ignore (tuple[str, ...] | None, optional): Rule codes to ignore. Defaults to
            None.
        unsafe_fixes (bool, optional): Include fixes marked unsafe. Defaults to
            False.
        config (str | None, optional): Explicit configuration path. Defaults to
            None.
        cwd (str | None, optional): Remote working directory. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    ruff check --fix
    ```

    ``ruff check --fix`` when at least one applicable fix exists.

    Descriptor types yielded on changes: ``RuffLintCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RuffCheckIssues`][reemote.modules.ruff.ruff.RuffCheckIssues].
        Early-return gates skip yielding when ``not applicable`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``no applicable ruff fixes``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``RuffLintCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's fix operation is fact-gated by RuffCheckIssues. Ruff reports
    # applicability in each fix object; a non-null fix marked unsafe is skipped
    # unless unsafe_fixes is enabled. The tuple arguments keep requests hashable.
    issues = await ctx.facts.get(
        RuffCheckIssues,
        paths,
        select,
        ignore,
        config,
        cwd,
    )
    applicable = sum(
        _has_applicable_fix(issue, unsafe_fixes)
        for issue in issues
    )
    if not applicable:
        ctx.reason = "no applicable ruff fixes"
        return

    ctx.changed = True
    ctx.reason = f"{applicable} applicable ruff fix(es), will apply them"
    yield RuffLintCommand(
        paths=paths,
        select=select or (),
        ignore=ignore or (),
        config=config,
        cwd=cwd,
        fix=True,
        unsafe_fixes=unsafe_fixes,
    )


@dataclass(frozen=True)
class RuffFormatCommand(Command):
    """Render ``ruff format`` for the selected paths.

    Yielded by [`format`][reemote.modules.ruff.ruff.format] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``paths``, ``config``, ``cwd``.
    """

    paths: tuple[str, ...]
    config: str | None
    cwd: str | None

    def shell(self) -> str:
        parts = ["ruff", "format"]
        if self.config is not None:
            parts.extend(["--config", self.config])
        parts.extend(self.paths)
        return _with_cwd(" ".join(shlex.quote(part) for part in parts), self.cwd)


async def format(
    ctx: OpContext,
    paths: tuple[str, ...] = (".",),
    check_only: bool = False,
    config: str | None = None,
    cwd: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Format files when Ruff reports a formatting difference.

    Args:
        ctx (OpContext): Execution context for the operation.
        paths (tuple[str, ...], optional): Files or directories to format. Defaults
            to ('.',).
        check_only (bool, optional): Fail instead of writing when a diff exists.
            Defaults to False.
        config (str | None, optional): Explicit configuration path. Defaults to
            None.
        cwd (str | None, optional): Remote working directory. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    ruff format
    ```

    ``ruff format`` when formatting would change the selected paths.

    Descriptor types yielded on changes: ``RuffFormatCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RuffFormatDiff`][reemote.modules.ruff.ruff.RuffFormatDiff].
        Early-return gates skip yielding when ``not diff`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``ruff formatting is already correct``; ``ruff formatting differs, will format the selected paths``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``RuffFormatCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # RuffFormatDiff is empty when the targets already match the formatter. A
    # check-only request turns a non-empty diff into a prepare-time gate failure.
    diff = await ctx.facts.get(RuffFormatDiff, paths, config, cwd)
    if not diff:
        ctx.reason = "ruff formatting is already correct"
        return
    if check_only:
        raise OperationError(f"ruff formatting check failed:\n{diff}")

    ctx.changed = True
    ctx.reason = "ruff formatting differs, will format the selected paths"
    yield RuffFormatCommand(paths=paths, config=config, cwd=cwd)


async def check(
    ctx: OpContext,
    paths: tuple[str, ...] = (".",),
    select: tuple[str, ...] | None = None,
    ignore: tuple[str, ...] | None = None,
    config: str | None = None,
    cwd: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Fail preparation when Ruff lint diagnostics remain.

    Args:
        ctx (OpContext): Execution context for the operation.
        paths (tuple[str, ...], optional): Files or directories to lint. Defaults to
            ('.',).
        select (tuple[str, ...] | None, optional): Rule codes to enable. Defaults to
            None.
        ignore (tuple[str, ...] | None, optional): Rule codes to ignore. Defaults to
            None.
        config (str | None, optional): Explicit configuration path. Defaults to
            None.
        cwd (str | None, optional): Remote working directory. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    No commands; this operation is a read-only assertion gate.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RuffCheckIssues`][reemote.modules.ruff.ruff.RuffCheckIssues].
        ``ctx.reason`` explains no-op or change decisions (for example ``ruff check passed``), and ``ctx.changed``
          tracks whether descriptors are yielded.
    """

    # The proposal describes a verification gate. Raising during prepare prevents
    # later mutating requests from being sent, unlike yielding a shell whose
    # failure would only surface during apply.
    issues = await ctx.facts.get(
        RuffCheckIssues,
        paths,
        select,
        ignore,
        config,
        cwd,
    )
    if issues:
        issue = issues[0]
        location = issue.get("location", {})
        raise OperationError(
            "ruff check failed: "
            f"{issue.get('filename', '<unknown>')}:"
            f"{location.get('row', '?')}:"
            f"{location.get('column', '?')}: "
            f"{issue.get('code', '?')} {issue.get('message', '')}",
        )
    ctx.reason = "ruff check passed"
    # Keep this read-only gate an async generator even though it never yields.
    for command in ():
        yield command
