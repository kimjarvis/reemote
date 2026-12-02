# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """Linux ``sysctl.d`` drop-in facts and idempotent file operations.
#
# The three facts list drop-ins, parse one drop-in and read the live kernel
# settings. The four operations manage a whole file, edit one key, reload the
# system or prune unmanaged files. Writes use the project's spool-transfer plus
# elevated-install pattern; no operation imports a sibling namespace.
# """

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import Host, PrivilegeUnavailableError


def _parse_conf(text: str) -> dict[str, str]:
    """Parse assignments, keeping stripped strings and the last duplicate."""
    settings: dict[str, str] = {}
    for raw_line in text.splitlines():
        # Inline comments are part of sysctl values on Linux; only whole-line
        # ``#``/``;`` comments are ignored (unlike naive split-on-# parsers).
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")) or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            settings[key] = value.strip()
    return settings


def _format_conf(settings: dict[str, str]) -> str:
    """Render deterministic whole-file content with a final newline."""
    lines = ["# Managed by reemote"]
    lines.extend(f"{key} = {settings[key]}" for key in sorted(settings))
    return "\n".join(lines) + "\n"


def _edit_conf(content: str | None, key: str, value: str | None) -> str | None:
    """Replace the first active key, drop duplicates, or remove the key."""
    if content is None and value is None:
        return None
    pattern = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=")
    if value is None and not any(
        pattern.match(line) for line in (content or "").splitlines()
    ):
        return content
    lines: list[str] = []
    replaced = False
    for line in (content or "").splitlines():
        if pattern.match(line):
            if value is None or replaced:
                continue
            lines.append(f"{key} = {value}")
            replaced = True
        else:
            lines.append(line)
    if value is not None and not replaced:
        lines.append(f"{key} = {value}")
    return "\n".join(lines) + "\n" if lines else ""


def _validate_key(key: str) -> None:
    """Reject newlines and separators that could inject extra assignments."""
    if not key or key != key.strip() or any(c.isspace() or c == "=" for c in key):
        raise ValueError("sysctl key must be non-empty and contain no whitespace or '='")


def _validate_value(value: str | int) -> None:
    if "\r" in str(value) or "\n" in str(value):
        raise ValueError("sysctl value must be a single line")


def _string_value(value: Any) -> str:
    return " ".join(str(item) for item in value) if isinstance(value, list) else str(value)


class _UnreadableDropIn:
    """Sentinel for a drop-in the current privilege tier cannot read."""


_UNREADABLE = _UnreadableDropIn()


async def _path_hidden_from_login(host: Host, path: str) -> bool:
    """Whether an absent file may be hidden by a non-traversable parent."""
    visible = getattr(host, "login_path_visible", None)
    if visible is not None:
        return not visible(path)
    directory = str(PurePosixPath(path).parent)
    branches = []
    while directory and directory != "/":
        quoted = shlex.quote(directory)
        opener = "if" if not branches else "elif"
        branches.append(
            f'{opener} [ -e {quoted} ]; then [ -x {quoted} ] '
            f'|| printf "{_SysctlDropInContent.PATH_HIDDEN}\\n";'
        )
        parent = str(PurePosixPath(directory).parent)
        if parent == directory:
            break
        directory = parent
    if not branches:
        return False
    command = " ".join(branches) + " fi"
    stdout = await host.run_shell(command)
    return _SysctlDropInContent.PATH_HIDDEN in stdout.splitlines()


async def _read_drop_in(
    host: Host, path: str, *, privileged: bool
) -> str | None | _UnreadableDropIn:
    """Read one tier, preserving absent, empty and unreadable as distinct."""
    remote_files = getattr(host, "remote_files", None)
    if remote_files is not None:
        if not privileged:
            visible = getattr(host, "login_path_visible", None)
            if visible is not None and not visible(path):
                return _UNREADABLE
        data = remote_files.get(path)
        if data is None:
            return None
        if not privileged:
            can_read = getattr(host, "login_can_read", None)
            if can_read is not None and not can_read(path):
                return _UNREADABLE
        return data.decode("utf-8")
    command = _SysctlDropInContent.command(path)
    if privileged:
        try:
            stdout = await host.run_shell_privileged_auto(command)
        except PrivilegeUnavailableError:
            return _UNREADABLE
    else:
        stdout = await host.run_shell(command)
    prefix = f"{_SysctlDropInContent.MARKER}\n"
    if not stdout.startswith(prefix):
        return None
    if stdout == prefix + f"{_SysctlDropInContent.UNREADABLE}\n":
        return _UNREADABLE
    return stdout[len(prefix) :]


# --- Facts -------------------------------------------------------------------


class SysctlDropInFiles:
    """The sorted ``*.conf`` drop-in paths in one sysctl.d directory.

    **Commands:**

    ```bash
    for f in <path>/*.conf; do test -f "$f" && printf '%s\\n' "$f"; done
    ```

    **Returns:**

    ```python
    list[str]
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_drop_in_files.py``.
    """

    # A reemote original implementing the proposed ``SysctlDropInFiles`` fact.
    # The unmatched glob fails ``test -f`` and contributes no row; only regular
    # files (including symlinks to regular files) directly inside the directory
    # are listed. Shell glob order is lexical under LC_ALL=C. The simulation
    # projects the shared remote_files store and sorts explicitly.

    @classmethod
    def command(cls, path: str = "/etc/sysctl.d") -> str:
        return (
            f"LC_ALL=C; for f in {shlex.quote(path)}/*.conf; do "
            'test -f "$f" && printf \'%s\\n\' "$f"; done'
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        return sorted(line for line in output if line)

    @classmethod
    async def process(cls, host: Host, path: str = "/etc/sysctl.d") -> list[str]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: project the shared content store. Normalize a
            # trailing slash so callers get the same path spelling as the glob.
            prefix = path.rstrip("/") + "/"
            return sorted(
                name
                for name in remote_files
                if name.startswith(prefix)
                and "/" not in name[len(prefix) :]
                and name.endswith(".conf")
            )
        stdout = await host.run_shell(cls.command(path))
        return cls.parse(stdout.splitlines())


class SysctlDropInConfig:
    """One drop-in's parsed ``key -> value`` settings, or ``{}`` when absent.

    **Commands:**

    ```bash
    sh -c 'test -f <file_path> && { printf "#reemote-sysctl-d-content\\n"; cat -- <file_path> || printf "#reemote-sysctl-d-unreadable\\n"; } || true'
    ```

    **Returns:**

    ```python
    dict[str, str]
    ```

    **Raises:**

    ```python
    CommandError, CommandNotFoundError, HostConnectionError, PermissionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_drop_in_config.py``.
    """

    # A reemote original implementing the proposed ``SysctlDropInConfig`` fact.
    # Whole-line comments and blank rows are ignored; values retain inline '#'
    # and ';' characters because sysctl treats them as value text. The final
    # assignment wins. A missing file reads as {} as proposed. The two-tier raw
    # read retries unreadable files elevated and raises PermissionError when
    # neither tier can read them, rather than treating failure as empty content.

    @classmethod
    def command(cls, file_path: str) -> str:
        return _SysctlDropInContent.command(file_path)

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        return _parse_conf("\n".join(output))

    @classmethod
    async def process(cls, host: Host, file_path: str) -> dict[str, str]:
        content = await _SysctlDropInContent.process(host, file_path)
        return _parse_conf(content) if content is not None else {}


class SysctlEffective:
    """The live kernel settings, as a dict of ``key -> string value``.

    **Commands:**

    ```bash
    sysctl -a 2>/dev/null || true
    ```

    **Returns:**

    ```python
    dict[str, str]
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_effective.py``.
    """

    # A reemote original implementing the proposed ``SysctlEffective`` fact.
    # Unlike sysctl.Sysctl, values remain strings: this fact is the textual
    # counterpart of SysctlDropInConfig, making config/runtime comparisons
    # direct. Rows without '=' are ignored; stderr and unknown-key failures are
    # swallowed by the guard. The shared sysctls simulation seam is projected
    # to strings (lists join with spaces).

    COMMAND = "sysctl -a 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        settings: dict[str, str] = {}
        for line in output:
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key:
                settings[key] = value.strip()
        return settings

    @classmethod
    async def process(cls, host: Host) -> dict[str, str]:
        sysctls = getattr(host, "sysctls", None)
        if sysctls is not None:
            # SimulatedHost seam: copy and stringify the shared runtime state.
            return {key: _string_value(value) for key, value in sysctls.items()}
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


class _SysctlDropInContent:
    """Private raw-content read backing the key-preserving setting edit."""

    MARKER = "#reemote-sysctl-d-content"
    UNREADABLE = "#reemote-sysctl-d-unreadable"
    PATH_HIDDEN = "#reemote-sysctl-d-path-hidden"

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        inner = (
            f'test -f {quoted} && {{ printf "{cls.MARKER}\\n"; '
            f'cat -- {quoted} || printf "{cls.UNREADABLE}\\n"; }} || true'
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        content = await _read_drop_in(host, path, privileged=False)
        if content is _UNREADABLE or (
            content is None and await _path_hidden_from_login(host, path)
        ):
            content = await _read_drop_in(host, path, privileged=True)
        if content is _UNREADABLE:
            raise PermissionError(f"cannot read sysctl.d file {path!r} on {host.name}")
        return content


def _spool_path(dest: str) -> str:
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-sysctl-d-{digest}/sysctl.conf"


@dataclass(frozen=True)
class SysctlDFileUploadCommand(TransferCommand):
    """Spool whole-file content to a deterministic path under ``/tmp``."""

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <sysctl.d conf> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class SysctlDFileInstallCommand(Command):
    """Install spooled content, set its mode and remove the spool directory."""

    spool: str
    dest: str
    mode: str = "0644"
    dir_path: str = "/etc/sysctl.d"

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        directory = shlex.quote(self.dir_path)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} {directory} && "
            f"cp {spool} {dest} && chmod {shlex.quote(self.mode)} {dest} "
            f"&& rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class SysctlDFileRemoveCommand(Command):
    """Remove one managed drop-in file."""

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class SysctlDReloadCommand(Command):
    """Apply one drop-in or the complete sysctl.d configuration."""

    path: str | None = None

    def shell(self) -> str:
        if self.path is None:
            return "sysctl --system"
        return f"sysctl -p {shlex.quote(self.path)}"


async def _write(ctx: OpContext, path: str, content: str, mode: str, dir_path: str):
    """Yield the shared spool/install pair for a whole-file replacement."""
    spool = _spool_path(path)
    yield SysctlDFileUploadCommand(content=content, dest=spool)
    yield SysctlDFileInstallCommand(spool=spool, dest=path, mode=mode, dir_path=dir_path)


async def file(
    ctx: OpContext,
    path: str,
    settings: tuple[tuple[str, str | int], ...] = (),
    present: bool = True,
    apply: bool = True,
    mode: str = "0644",
    dir_path: str = "/etc/sysctl.d",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a whole sysctl.d drop-in matches the given settings.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Absolute path of the drop-in file.
        settings (tuple[tuple[str, str | int], ...]): Key/value assignments;
            a tuple is required because operation arguments must be hashable.
            Defaults to ().
        present (bool, optional): Whether the file should exist. Defaults to True.
        apply (bool, optional): Apply changed configuration: ``sysctl -p`` for
            writes, or ``sysctl --system`` for removals. Defaults to True.
        mode (str, optional): Permission mode used when writing the file.
            Defaults to "0644".
        dir_path (str): Drop-in directory to create when installing.
            Defaults to "/etc/sysctl.d".
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated spool, install, removal and reload commands.

    **Raises:**

    ```python
    CommandError, CommandNotFoundError, HostConnectionError, PermissionError, PrivilegeError, ValueError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_file.py``.
    """

    # Proposed ``sysctl_d.file`` adapted to reemote: settings are tuple-of-pairs
    # (op() rejects dicts), and the path is explicit rather than the proposal's
    # confusing name/path pair. Parsed settings are compared, so comments and
    # assignment order do not trigger writes. Mode is applied on writes, not
    # probed independently. Removal reloads the system because the removed
    # assignments cannot be unset by reloading a file that no longer exists.
    desired = {key: str(value) for key, value in settings}
    for key, value in desired.items():
        _validate_key(key)
        _validate_value(value)
    current = await ctx.facts.get(SysctlDropInConfig, path)
    if not present:
        # The parsed fact cannot distinguish absent from an existing empty
        # file, so consult the listing for the file's parent directory.
        parent = str(PurePosixPath(path).parent)
        existing = path in await ctx.facts.get(SysctlDropInFiles, parent)
        if not existing:
            ctx.reason = f"sysctl.d file already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"sysctl.d file {path} present, will remove"
        yield SysctlDFileRemoveCommand(path=path)
        if apply:
            yield SysctlDReloadCommand()
        return
    if current == desired and await ctx.facts.get(SysctlDropInFiles, str(PurePosixPath(path).parent)):
        ctx.reason = f"sysctl.d file already up to date ({path})"
        return
    ctx.changed = True
    ctx.reason = f"sysctl.d file {path} missing or differs from the settings"
    content = _format_conf(desired)
    async for command in _write(ctx, path, content, mode, dir_path):
        yield command
    if apply:
        yield SysctlDReloadCommand(path=path)


async def setting(
    ctx: OpContext,
    file: str,
    key: str,
    value: str | int = "",
    present: bool = True,
    apply: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure one assignment in a sysctl.d drop-in has the desired value.

    Args:
        ctx (OpContext): Execution context for the operation.
        file (str): Path of the drop-in file to edit.
        key (str): Kernel parameter name.
        value (str | int): Desired assignment value. Defaults to "".
        present (bool, optional): Whether the assignment should exist.
            Defaults to True.
        apply (bool, optional): Apply the file after a changed edit.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated spool, install and reload commands.

    **Raises:**

    ```python
    CommandError, CommandNotFoundError, HostConnectionError, PermissionError, PrivilegeError, ValueError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_setting.py``.
    """

    # Proposed ``sysctl_d.setting``: preserve unrelated lines and comments,
    # collapse duplicate assignments for the key, and append a missing key.
    # A private raw-content fact backs the edit; the public parsed fact alone
    # cannot preserve comments. Removing the last assignment leaves an empty
    # file; an absent file with nothing to remove stays absent. Needs root for
    # the install and reload.
    _validate_key(key)
    _validate_value(value)
    current = await ctx.facts.get(_SysctlDropInContent, file)
    desired = _edit_conf(current, key, str(value) if present else None)
    if desired == current:
        ctx.reason = f"{key} already {'present' if present else 'absent'} in {file}"
        return
    ctx.changed = True
    ctx.reason = (
        f"{key} differs in {file}, will update"
        if present
        else f"{key} present in {file}, will remove"
    )
    async for command in _write(ctx, file, desired or "", "0644", str(PurePosixPath(file).parent)):
        yield command
    if apply:
        yield SysctlDReloadCommand(path=file)


async def reload(
    ctx: OpContext,
    file: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply one sysctl.d file or the complete system configuration.

    Args:
        ctx (OpContext): Execution context for the operation.
        file (str | None, optional): Drop-in to apply; ``None`` applies all
            standard configuration with ``sysctl --system``. Defaults to None.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The reload command, always (the operation is stateless).

    **Raises:**

    ```python
    None
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_reload.py``.
    """

    # Proposed ``sysctl_d.reload``: intentionally stateless and always yielded.
    ctx.changed = True
    ctx.reason = (
        "will reload the system sysctl configuration"
        if file is None
        else f"will reload {file}"
    )
    yield SysctlDReloadCommand(path=file)


async def prune(
    ctx: OpContext,
    keep: tuple[str, ...],
    path: str = "/etc/sysctl.d",
    apply: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Remove every drop-in in a directory outside an explicit allowlist.

    Args:
        ctx (OpContext): Execution context for the operation.
        keep (tuple[str, ...]): Absolute drop-in paths to retain.
        path (str): Directory whose drop-ins are pruned. Defaults to "/etc/sysctl.d".
        apply (bool, optional): Run ``sysctl --system`` after a removal.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated removal and optional system reload commands.

    **Raises:**

    ```python
    HostConnectionError
    ```

    Examples:
        Examples can be found in ``examples/modules/sysctl_d/sysctl_d_prune.py``.
    """

    # Proposed ``sysctl_d.prune``: keep contains absolute paths (matching the
    # listing fact's return shape); tuple-of-pairs/keep-list hashing rules make
    # the allowlist a tuple. Only direct *.conf children are candidates, and a
    # directory with no drop-ins is a no-op.
    keep_set = set(keep)
    existing = await ctx.facts.get(SysctlDropInFiles, path)
    removed = [candidate for candidate in existing if candidate not in keep_set]
    ctx.reason = (
        f"will remove {len(removed)} unmanaged sysctl.d file(s) from {path}"
        if removed
        else f"no unmanaged sysctl.d files in {path}"
    )
    ctx.changed = bool(removed)
    for candidate in removed:
        yield SysctlDFileRemoveCommand(path=candidate)
    if removed and apply:
        yield SysctlDReloadCommand()


__all__ = [
    "SysctlDFileInstallCommand",
    "SysctlDFileRemoveCommand",
    "SysctlDFileUploadCommand",
    "SysctlDReloadCommand",
    "SysctlDropInConfig",
    "SysctlDropInFiles",
    "SysctlEffective",
    "file",
    "prune",
    "reload",
    "setting",
]
