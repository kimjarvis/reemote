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
from ...trace import load_fact


def _parse_conf(text: str) -> dict[str, str]:
    """Parse assignments, keeping stripped strings and the last duplicate.

    Args:
        text (str): The ``text`` parameter.
    """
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
    """Render deterministic whole-file content with a final newline.

    Args:
        settings (dict[str, str]): The ``settings`` parameter.
    """
    lines = ["# Managed by reemote"]
    lines.extend(f"{key} = {settings[key]}" for key in sorted(settings))
    return "\n".join(lines) + "\n"


def _edit_conf(content: str | None, key: str, value: str | None) -> str | None:
    """Replace the first active key, drop duplicates, or remove the key.

    Args:
        content (str | None): The ``content`` parameter.
        key (str): The ``key`` parameter.
        value (str | None): The ``value`` parameter.
    """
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
    """Reject newlines and separators that could inject extra assignments.

    Args:
        key (str): The ``key`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not key or key != key.strip() or any(c.isspace() or c == "=" for c in key):
        raise ValueError("sysctl key must be non-empty and contain no whitespace or '='")


def _validate_value(value: str | int) -> None:
    """Run the ``sysctl_d._validate_value`` helper.

    Args:
        value (str | int): The ``value`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if "\r" in str(value) or "\n" in str(value):
        raise ValueError("sysctl value must be a single line")


def _string_value(value: Any) -> str:
    """Run the ``sysctl_d._string_value`` helper.

    Args:
        value (Any): The ``value`` parameter.
    """
    return " ".join(str(item) for item in value) if isinstance(value, list) else str(value)


class _UnreadableDropIn:
    """Sentinel for a drop-in the current privilege tier cannot read.

    """


_UNREADABLE = _UnreadableDropIn()


async def _path_hidden_from_login(host: Host, path: str) -> bool:
    """Whether an absent file may be hidden by a non-traversable parent.

    Args:
        host (Host): The ``host`` parameter.
        path (str): The ``path`` parameter.
    """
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
    """Read one tier, preserving absent, empty and unreadable as distinct.

    Args:
        host (Host): The ``host`` parameter.
        path (str): The ``path`` parameter.
        privileged (bool): The ``privileged`` parameter.
    """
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

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Directory whose `*.conf` drop-in files are listed; defaults to `/etc/sysctl.d`. | `'/etc/sysctl.d'` |

    **Commands:**

    ```bash
    for f in <path>/*.conf; do test -f "$f" && printf '%s\\n' "$f"; done
    ```

    **Returns:**

    ``list[str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The unmatched glob fails ``test -f`` and contributes no row; only regular files
          (including symlinks to regular files) directly inside the directory are
          listed. Shell glob order is lexical under LC_ALL=C. The simulation projects
          the shared remote_files store and sorts explicitly.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results.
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

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `file_path` | `str` | Path of the drop-in file whose `key = value` settings are parsed. | <em>required</em> |

    **Commands:**

    ```bash
    sh -c 'test -f <file_path> && { printf "#reemote-sysctl-d-content\\n"; cat -- <file_path> || printf "#reemote-sysctl-d-unreadable\\n"; } || true'
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Whole-line comments and blank rows are ignored; values retain inline '#' and
          ';' characters because sysctl treats them as value text. The final assignment
          wins. A missing file reads as {}. The two-tier raw read retries
          unreadable files elevated and raises PermissionError when neither tier can
          read them, rather than treating failure as empty content.

        Transport uses fact composition over sibling reads.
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
        content = await load_fact(_SysctlDropInContent, host, file_path)
        return _parse_conf(content) if content is not None else {}


class SysctlEffective:
    """The live kernel settings, as a dict of ``key -> string value``.

    **Commands:**

    ```bash
    sysctl -a 2>/dev/null || true
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Unlike sysctl.Sysctl, values remain strings: this fact is the textual
          counterpart of SysctlDropInConfig, making config/runtime comparisons direct.
          Rows without '=' are ignored; stderr and unknown-key failures are swallowed by
          the guard. The shared sysctls simulation seam is projected to strings (lists
          join with spaces).

        Transport uses ``run_shell`` transport.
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
    """Private raw-content read backing the key-preserving setting edit.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the drop-in file whose raw text is read. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PermissionError: When PermissionError conditions are encountered.
    """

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


class _BusyboxSysctl:
    """Whether ``sysctl`` is the BusyBox applet rather than procps (system reload).

    One shell line answers the question the whole-system reload actually needs -- does
      the ``sysctl`` on ``PATH`` resolve to the busybox binary -- by resolving both names to
      their final targets and comparing them: on Alpine ``/sbin/sysctl`` is a symlink into the
      busybox binary, while Ubuntu and Enterprise Linux ship the procps (or procps-ng)
      ``/usr/sbin/sysctl`` even where a ``busybox`` binary is installed for other applets, so comparing
      paths rather than looking for ``busybox`` is what keeps an Ubuntu host from being read
      as BusyBox. The applet rejects ``--system`` with ``unrecognized option``, which is the only reason the
      reload has two renderings at all.

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """

    # The probe extends ``PATH`` with the sbin directories before looking the
    # names up, for the same reason ``server._BusyboxApplets`` does: both
    # ``/sbin/sysctl`` (Alpine) and ``/usr/sbin/sysctl`` (Ubuntu, Enterprise
    # Linux) live outside the minimal PATH a non-login SSH session gets, and an
    # unextended lookup reports a present binary as missing.
    _SBIN_PATH = "/usr/local/sbin:/usr/sbin:/sbin"

    #: Shell resolving the ``sysctl`` binary and the busybox binary and echoing
    #: ``busybox`` only when they are the same file.
    COMMAND = (
        f'PATH="$PATH:{_SBIN_PATH}"; '
        'a=$(readlink -f "$(command -v sysctl 2>/dev/null)" 2>/dev/null); '
        'b=$(readlink -f "$(command -v busybox 2>/dev/null)" 2>/dev/null); '
        '[ -n "$a" ] && [ "$a" = "$b" ] && echo busybox || true'
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Parse the probe output into the applet answer.

        A ``busybox`` line means ``sysctl`` landed on the busybox binary; any other output --
          empty above all, which is what a host without either name prints -- is a procps
          layout, so the reload keeps ``--system``.
        """
        for line in output:
            if line.strip() == "busybox":
                return True
        return False

    @classmethod
    async def process(cls, host: Host) -> bool:
        applet = getattr(host, "busybox_sysctl", None)
        if applet is not None:
            # SimulatedHost seam: ``command_paths`` stores what ``command -v``
            # prints rather than a symlink's target, so it cannot express
            # "``sysctl`` resolves to the busybox binary".
            return applet
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


def _spool_path(dest: str) -> str:
    """Run the ``sysctl_d._spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-sysctl-d-{digest}/sysctl.conf"


@dataclass(frozen=True)
class SysctlDFileUploadCommand(TransferCommand):
    """Spool whole-file content to a deterministic path under ``/tmp``.

    Yielded by ``_write`` when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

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
    """Install spooled content, set its mode and remove the spool directory.

    Yielded by ``_write`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``mode``, ``dir_path``.
    """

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
    """Remove one managed drop-in file.

    Yielded by [`file`][reemote.modules.sysctl_d.sysctl_d.file] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


#: The drop-in directories a whole-system reload walks, lowest precedence first,
#: so that applying them in this order lets a higher-priority assignment override
#: a lower one exactly as ``sysctl --system`` does. ``/etc/sysctl.conf`` follows
#: the glob list and is applied last.
_SYSTEM_RELOAD_DIRECTORIES = (
    "/lib/sysctl.d",
    "/usr/lib/sysctl.d",
    "/usr/local/lib/sysctl.d",
    "/run/sysctl.d",
    "/etc/sysctl.d",
)

#: BusyBox rendering of the system reload: the applet has no ``--system``, so the
#: same precedence is walked explicitly. Shell word expansion visits one pattern
#: completely before the next, so a single ``for`` over the glob list keeps the
#: directory order, and an unmatched glob degrades to a literal name that the
#: ``-f`` test drops. Every file's status is collected because a reload that
#: silently skipped an unreadable drop-in would report convergence it did not do.
_BUSYBOX_SYSTEM_RELOAD = (
    "status=0; "
    "for f in "
    + " ".join(f"{directory}/*.conf" for directory in _SYSTEM_RELOAD_DIRECTORIES)
    + " /etc/sysctl.conf; do "
    'if [ -f "$f" ]; then sysctl -p "$f" || status=1; fi; '
    "done; "
    "exit $status"
)


@dataclass(frozen=True)
class SysctlDReloadCommand(Command):
    """Apply one drop-in or the complete sysctl.d configuration.

    A scoped reload is the same command on every family; the whole-system form depends
      on which ``sysctl`` the host has. ``busybox=False`` (procps) runs ``sysctl --system``; ``busybox=True`` walks the
      identical precedence with the applet's ``sysctl -p``, which is the only option it
      understands.

    Yielded by [`file`][reemote.modules.sysctl_d.sysctl_d.file] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``busybox``.
    """

    path: str | None = None
    busybox: bool = False

    def shell(self) -> str:
        if self.path is not None:
            return f"sysctl -p {shlex.quote(self.path)}"
        if self.busybox:
            return f"sh -c {shlex.quote(_BUSYBOX_SYSTEM_RELOAD)}"
        return "sysctl --system"


async def _system_reload(ctx: OpContext, busybox: bool | None) -> SysctlDReloadCommand:
    """Build this host's whole-system reload descriptor.

    An explicit ``busybox`` argument from the caller always wins; ``None`` probes once
      through ``_BusyboxSysctl``. Operations reach this only on a branch that actually reloads the
      system, so a converged host never pays for the probe.

    Args:
        ctx (OpContext): Execution context for the operation.
        busybox (bool | None): The ``busybox`` parameter.
    """
    if busybox is None:
        busybox = await ctx.facts.get(_BusyboxSysctl)
    return SysctlDReloadCommand(busybox=busybox)


async def _write(ctx: OpContext, path: str, content: str, mode: str, dir_path: str):
    """Yield the shared spool/install pair for a whole-file replacement.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The ``path`` parameter.
        content (str): The ``content`` parameter.
        mode (str): The ``mode`` parameter.
        dir_path (str): The ``dir_path`` parameter.

    **Commands yielded:**

    Descriptor types yielded on changes: ``SysctlDFileUploadCommand``, ``SysctlDFileInstallCommand``.
    """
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
    busybox: bool | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a whole sysctl.d drop-in matches the given settings.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Absolute path of the drop-in file.
        settings (tuple[tuple[str, str | int], ...], optional): Key/value
            assignments; a tuple is required because operation arguments must be
            hashable. Defaults to ().
        present (bool, optional): Whether the file should exist. Defaults to True.
        apply (bool, optional): Apply changed configuration: ``sysctl -p`` for writes, or
            the whole-system reload for removals. Defaults to True.
        mode (str, optional): Permission mode used when writing the file. Defaults
            to '0644'.
        dir_path (str, optional): Drop-in directory to create when installing.
            Defaults to '/etc/sysctl.d'.
        busybox (bool | None, optional): Force the BusyBox rendering of the
            whole-system reload that follows a removal; ``None`` (the default) probes
            once whether ``sysctl`` is the BusyBox applet. Writes ignore it, since they
            reload only the managed file. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    sysctl -p
    sysctl --system
    ```

    Generated spool, install, removal and reload commands.

    Descriptor types yielded on changes: ``SysctlDFileRemoveCommand``, ``SysctlDReloadCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SysctlDropInConfig`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInConfig], [`SysctlDropInFiles`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInFiles].
        Early-return gates skip yielding when ``not present`` or ``current == desired and await ctx.facts.get(SysctlDropInFiles, str(PurePosixPath(path).parent))`` or ``not existing`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``SysctlDFileRemoveCommand`` then ``SysctlDReloadCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Proposed ``sysctl_d.file`` adapted to reemote: settings are tuple-of-pairs
    # (op() rejects dicts), and the path is explicit rather than the proposal's
    # confusing name/path pair. Parsed settings are compared, so comments and
    # assignment order do not trigger writes. Mode is applied on writes, not
    # probed independently. Removal reloads the system because the removed
    # assignments cannot be unset by reloading a file that no longer exists; that
    # reload is the only place this operation needs to know which ``sysctl`` the
    # host has, so it is the only one that consults ``busybox``.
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
            yield await _system_reload(ctx, busybox)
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
        value (str | int, optional): Desired assignment value. Defaults to ''.
        present (bool, optional): Whether the assignment should exist. Defaults to
            True.
        apply (bool, optional): Apply the file after a changed edit. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    sysctl --system
    ```

    Generated spool, install and reload commands.

    Descriptor types yielded on changes: ``SysctlDReloadCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_SysctlDropInContent``.
        Early-return gates skip yielding when ``desired == current`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``SysctlDReloadCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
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
    busybox: bool | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply one sysctl.d file or the complete system configuration.

    Args:
        ctx (OpContext): Execution context for the operation.
        file (str | None, optional): Drop-in to apply; ``None`` applies all standard
            configuration, through ``sysctl --system`` on a procps host and through a ``sysctl -p`` walk
            of the same precedence where ``sysctl`` is the BusyBox applet. Defaults to
            None.
        busybox (bool | None, optional): Force the BusyBox rendering of the
            whole-system reload; ``None`` (the default) probes once whether ``sysctl`` is
            the BusyBox applet. A scoped ``file`` reload needs no probe. Defaults to
            None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    sysctl --system
    sysctl -p
    ```

    The reload command, always (the operation is stateless).

    Descriptor types yielded on changes: ``SysctlDReloadCommand``.

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``will reload the system sysctl configuration``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SysctlDReloadCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Proposed ``sysctl_d.reload``: intentionally stateless and always yielded.
    ctx.changed = True
    ctx.reason = (
        "will reload the system sysctl configuration"
        if file is None
        else f"will reload {file}"
    )
    if file is None:
        yield await _system_reload(ctx, busybox)
    else:
        yield SysctlDReloadCommand(path=file)


async def prune(
    ctx: OpContext,
    keep: tuple[str, ...],
    path: str = "/etc/sysctl.d",
    apply: bool = True,
    busybox: bool | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Remove every drop-in in a directory outside an explicit allowlist.

    Args:
        ctx (OpContext): Execution context for the operation.
        keep (tuple[str, ...]): Absolute drop-in paths to retain.
        path (str, optional): Directory whose drop-ins are pruned. Defaults to
            '/etc/sysctl.d'.
        apply (bool, optional): Run the whole-system reload after a removal.
            Defaults to True.
        busybox (bool | None, optional): Force the BusyBox rendering of that reload;
            ``None`` (the default) probes once whether ``sysctl`` is the BusyBox applet. A
            prune that removes nothing needs no probe. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated removal and optional system reload commands.

    Descriptor types yielded on changes: ``SysctlDFileRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`SysctlDropInFiles`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInFiles].
        Descriptors are constructed in code order (``SysctlDFileRemoveCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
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
        yield await _system_reload(ctx, busybox)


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
