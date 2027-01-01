# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The systemd-journald namespace: effective configuration and journal state,
# drop-in management, persistent storage, and journalctl maintenance actions.
# Like every namespace this one imports nothing from its siblings. Configuration
# reads use the shared remote_files simulation seam; writes use the spool-and-
# install pattern rather than shell redirections into root-owned files.

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import Host

_CONFIG_COMMAND = (
    "systemd-analyze cat-config systemd/journald.conf 2>/dev/null || "
    "cat /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf "
    "2>/dev/null || true"
)
_PERSISTENT_DIR = "/var/log/journal"
_PERSISTENT_DROPIN = "/etc/systemd/journald.conf.d/99-reemote-persistent.conf"
_CONFIG_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
_SIZE_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)([BKMGT]?)$")
_SIZE_MULTIPLIERS = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def _parse_config(output: Iterable[str]) -> dict[str, str]:
    """Parse active assignments in ``[Journal]`` sections, last value wins.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    config: dict[str, str] = {}
    in_journal = False
    for line in output:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_journal = stripped == "[Journal]"
            continue
        if in_journal and "=" in stripped:
            key, value = stripped.split("=", 1)
            key = key.strip()
            if key:
                config[key] = value.strip()
    return config


def _simulated_config(remote_files: dict[str, bytes]) -> dict[str, str]:
    """Merge the admin-managed main config and drop-ins in filename order.

    Args:
        remote_files (dict[str, bytes]): The ``remote_files`` parameter.
    """
    paths = sorted(
        path
        for path in remote_files
        if path == "/etc/systemd/journald.conf"
        or (
            path.startswith("/etc/systemd/journald.conf.d/")
            and path.endswith(".conf")
            and path.count("/") == 4
        )
    )
    return {
        path: _parse_config(remote_files[path].decode("utf-8").splitlines())
        for path in paths
    }


def _merge_config(files: dict[str, dict[str, str]]) -> dict[str, str]:
    """Merge parsed files in the same order the real config walk uses.

    Args:
        files (dict[str, dict[str, str]]): The ``files`` parameter.
    """
    config: dict[str, str] = {}
    for path in sorted(files):
        config.update(files[path])
    return config


def _setting_value(value: str | int | bool) -> str:
    """Render a hashable setting value, rejecting embedded line breaks.

    Args:
        value (str | int | bool): The ``value`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if isinstance(value, bool):
        rendered = "yes" if value else "no"
    else:
        rendered = str(value)
    if "\n" in rendered or "\r" in rendered or "\x00" in rendered:
        raise ValueError("journald setting values must be single-line text")
    trailing_backslashes = len(rendered) - len(rendered.rstrip("\\"))
    if trailing_backslashes % 2:
        raise ValueError("journald setting values must not end with a line continuation")
    return rendered


def _render_config(settings: tuple[tuple[str, str | int | bool], ...]) -> str:
    """Render a complete ``[Journal]`` drop-in, with duplicate keys collapsed.

    Args:
        settings (tuple[tuple[str, str | int | bool], ...]): The ``settings`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    values: dict[str, str] = {}
    for key, value in settings:
        if not _CONFIG_PATTERN.fullmatch(key):
            raise ValueError(f"invalid journald setting name: {key!r}")
        values[key] = _setting_value(value)
    return "[Journal]\n" + "".join(f"{key}={values[key]}\n" for key in sorted(values))


def _parse_size(value: str) -> int:
    """Parse journalctl's byte-size suffix vocabulary into bytes.

    Args:
        value (str): The ``value`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    match = _SIZE_PATTERN.fullmatch(value)
    if not match:
        raise ValueError(f"invalid journal size: {value!r}")
    return int(Decimal(match.group(1)) * _SIZE_MULTIPLIERS[match.group(2)])


def _spool_path(dest: str) -> str:
    """Return the deterministic, destination-specific temporary spool path.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-journald-{digest}/journald.conf"


# --- Facts -------------------------------------------------------------------


class JournaldConfig:
    """The effective ``[Journal]`` settings from the main config and drop-ins.

    **Commands:**

    ```bash
    systemd-analyze cat-config systemd/journald.conf 2>/dev/null || cat /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf 2>/dev/null || true
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``systemd-analyze cat-config`` preserves systemd's drop-in precedence and includes vendor/runtime
          directories; the cat fallback covers systems without that subcommand. Only
          assignments in a [Journal] section are retained; later files/assignments win.
          The command ends in ``|| true`` so a host with no journald config still reads {}.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original. ``systemd-analyze cat-config`` preserves systemd's
    # drop-in precedence and includes vendor/runtime directories; the cat
    # fallback covers systems without that subcommand. Only assignments in a
    # [Journal] section are retained; later files/assignments win. The command
    # ends in ``|| true`` so a host with no journald config still reads {}.
    COMMAND = _CONFIG_COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse cat-config output into the effective settings dictionary.

        """
        return _parse_config(output)

    @classmethod
    async def process(cls, host: Host) -> dict[str, str]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: project the standard admin-managed paths.
            return _merge_config(_simulated_config(remote_files))
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class JournaldDiskUsage:
    """The active and archived journals' disk usage in bytes, or None.

    **Commands:**

    ```bash
    LC_ALL=C journalctl --disk-usage 2>/dev/null || true
    ```

    **Returns:**

    ``int`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        journalctl prints a human-readable sentence such as "Archived and active
          journals take up 1.5G in the file system." The final ``|| true`` makes an
          unreadable/absent journal read as None. ``LC_ALL=C`` keeps the parsed sentence
          stable across host locales.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # A reemote original. journalctl prints a human-readable sentence such as
    # "Archived and active journals take up 1.5G in the file system." The final
    # ``|| true`` makes an unreadable/absent journal read as None. ``LC_ALL=C``
    # keeps the parsed sentence stable across host locales.
    COMMAND = "LC_ALL=C journalctl --disk-usage 2>/dev/null || true"
    _PATTERN = re.compile(
        r"take up\s+(\d+(?:\.\d+)?)\s*([BKMGT]?)(?:i?B)?\b", re.IGNORECASE
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> int | None:
        """Extract the byte count from journalctl's disk-usage sentence.

        """
        for line in output:
            match = cls._PATTERN.search(line)
            if match:
                suffix = match.group(2).upper()
                return int(Decimal(match.group(1)) * _SIZE_MULTIPLIERS[suffix])
        return None

    @classmethod
    async def process(cls, host: Host) -> int | None:
        state = getattr(host, "journald_disk_usage", None)
        if state is not None:
            return state
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class JournaldStorageMode:
    """The effective journal persistence mode and persistent-directory state.

    **Commands:**

    ```bash
    systemd-analyze cat-config systemd/journald.conf 2>/dev/null || cat /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf 2>/dev/null || true; if test -d /var/log/journal; then printf '#reemote-journald-persistent\\n'; fi
    ```

    **Returns:**

    ``str``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Explicit persistent/volatile/none settings are authoritative. With the default
          auto mode, an existing persistent directory means persistent storage;
          otherwise the runtime is volatile. Invalid values fall back to auto, matching
          systemd's handling.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original. Explicit persistent/volatile/none settings are
    # authoritative. With the default auto mode, an existing persistent
    # directory means persistent storage; otherwise the runtime is volatile.
    # Invalid values fall back to auto, matching systemd's handling.
    COMMAND = (
        f"{_CONFIG_COMMAND}; if test -d {_PERSISTENT_DIR}; then "
        "printf '#reemote-journald-persistent\\n'; fi"
    )
    _MARKER = "#reemote-journald-persistent"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Resolve configured storage and persistent-directory presence.

        """
        lines = list(output)
        mode = _parse_config(lines).get("Storage", "auto").strip().lower()
        if mode not in {"persistent", "volatile", "none", "auto"}:
            mode = "auto"
        if mode == "auto":
            return "persistent" if cls._MARKER in lines else "volatile"
        return mode

    @classmethod
    async def process(cls, host: Host) -> str:
        remote_files = getattr(host, "remote_files", None)
        directory_stats = getattr(host, "directory_stats", None)
        if remote_files is not None and directory_stats is not None:
            lines = [
                "[Journal]",
                *(
                    f"{key}={value}"
                    for key, value in _merge_config(_simulated_config(remote_files)).items()
                ),
            ]
            if _PERSISTENT_DIR in directory_stats:
                lines.append(cls._MARKER)
            return cls.parse(lines)
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class JournaldVerifyStatus:
    """Whether ``journalctl --verify`` reports intact journal files.

    **Commands:**

    ```bash
    if journalctl --verify; then printf '#reemote-journald-verify True\\n'; else printf '#reemote-journald-verify False\\n'; fi
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Verification returns nonzero for corruption, so the shell converts that status
          into a marker rather than letting the transport raise. A missing journalctl
          binary likewise reports False.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original. Verification returns nonzero for corruption, so the
    # shell converts that status into a marker rather than letting the transport
    # raise. A missing journalctl binary likewise reports False.
    COMMAND = (
        "if journalctl --verify; then "
        "printf '#reemote-journald-verify True\\n'; else "
        "printf '#reemote-journald-verify False\\n'; fi"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Return the verification marker, defaulting to False when absent.

        """
        return any(line == "#reemote-journald-verify True" for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        state = getattr(host, "journald_verify_status", None)
        if state is not None:
            return state
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _JournaldDropin:
    """Raw drop-in text for idempotence, or None when the file is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the journald drop-in file to read. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """

    MARKER = "#reemote-journald-dropin"

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        return stdout[len(prefix) :] if stdout.startswith(prefix) else None


class _JournaldPersistentDirectory:
    """The persistent directory's ``(mode, owner, group)``, or None.

    **Commands:**

    ```bash
    stat -c '%a %U %G' /var/log/journal 2>/dev/null || true
    ```

    **Returns:**

    ``tuple[str, str, str]`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """

    COMMAND = "stat -c '%a %U %G' /var/log/journal 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> tuple[str, str, str] | None:
        for line in output:
            fields = line.split()
            if len(fields) == 3:
                return fields[0].zfill(4), fields[1], fields[2]
        return None

    @classmethod
    async def process(cls, host: Host) -> tuple[str, str, str] | None:
        directory_stats = getattr(host, "directory_stats", None)
        if directory_stats is not None:
            row = directory_stats.get(_PERSISTENT_DIR)
            if isinstance(row, dict):
                return (
                    str(row.get("mode", "")).zfill(4),
                    str(row.get("user", "")),
                    str(row.get("group", "")),
                )
            return None
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class JournaldConfigUploadCommand(TransferCommand):
    """Spool a journald drop-in to a destination-derived ``/tmp`` path.

    Yielded by [`config`][reemote.modules.systemd_journald.systemd_journald.config] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <journald drop-in> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class JournaldConfigInstallCommand(Command):
    """Install a spooled journald drop-in ``0644`` and remove its spool.

    Yielded by [`config`][reemote.modules.systemd_journald.systemd_journald.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str
    dest: str

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} && install -m 0644 {spool} {dest} "
            f"&& rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class JournaldConfigRemoveCommand(Command):
    """Remove one journald drop-in file.

    Yielded by [`config`][reemote.modules.systemd_journald.systemd_journald.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class JournaldRestartCommand(Command):
    """Restart ``systemd-journald.service`` after a configuration change.

    Yielded by [`config`][reemote.modules.systemd_journald.systemd_journald.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        return "systemctl restart systemd-journald.service"


@dataclass(frozen=True)
class JournaldDirectoryCommand(Command):
    """Create/repair or remove the persistent journal directory.

    Yielded by [`persistent`][reemote.modules.systemd_journald.systemd_journald.persistent] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``enabled``.
    """

    enabled: bool

    def shell(self) -> str:
        if self.enabled:
            # sudo execs its argument directly rather than through a shell, so
            # an unwrapped ``&&`` chain would elevate only the leading mkdir and
            # leave chown/chmod running as the login user -- EPERM against the
            # root-owned directory. Wrapping keeps the whole repair inside the
            # escalation, matching JournaldConfigInstallCommand above.
            inner = (
                f"mkdir -p {_PERSISTENT_DIR} && "
                f"chown root:systemd-journal {_PERSISTENT_DIR} && "
                f"chmod 2755 {_PERSISTENT_DIR}"
            )
            return f"sh -c {shlex.quote(inner)}"
        return f"rm -rf -- {_PERSISTENT_DIR}"


@dataclass(frozen=True)
class JournaldMaintenanceCommand(Command):
    """Render one journalctl maintenance action.

    Yielded by [`persistent`][reemote.modules.systemd_journald.systemd_journald.persistent] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``size``, ``time``, ``files``.
    """

    action: str
    size: str | None = None
    time: str | None = None
    files: int | None = None

    def shell(self) -> str:
        if self.action == "rotate":
            return "journalctl --rotate"
        if self.action == "flush":
            return "journalctl --flush"
        parts = ["journalctl"]
        if self.size is not None:
            parts.append(f"--vacuum-size={shlex.quote(self.size)}")
        if self.time is not None:
            parts.append(f"--vacuum-time={shlex.quote(self.time)}")
        if self.files is not None:
            parts.append(f"--vacuum-files={self.files}")
        return " ".join(parts)


def _dropin_path(dropin_name: str) -> str:
    """Validate a drop-in basename and return its absolute path.

    Args:
        dropin_name (str): The ``dropin_name`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if (
        not dropin_name.endswith(".conf")
        or dropin_name in {".conf", "..conf"}
        or "/" in dropin_name
        or "\x00" in dropin_name
        or "\n" in dropin_name
    ):
        raise ValueError("dropin_name must be a .conf filename without directories")
    return f"/etc/systemd/journald.conf.d/{dropin_name}"


async def config(
    ctx: OpContext,
    settings: tuple[tuple[str, str | int | bool], ...] = (),
    dropin_name: str = "99-reemote.conf",
    present: bool = True,
    restarted: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a complete systemd-journald drop-in matches the given settings.

    Args:
        ctx (OpContext): Execution context for the operation.
        settings (tuple[tuple[str, str | int | bool], ...], optional): Ordered
            setting pairs; duplicate keys use the last value. A tuple, not a dict,
            because operation arguments must be hashable. Defaults to ().
        dropin_name (str, optional): Filename under ``/etc/systemd/journald.conf.d/``. Defaults to
            '99-reemote.conf'.
        present (bool, optional): Whether the drop-in should exist. Defaults to
            True.
        restarted (bool, optional): Restart journald after a changed write or
            removal. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl restart systemd-journald.service
    ```

    Spool transfer plus elevated install, or removal, followed by a restart when
      requested and the file changed.

    Descriptor types yielded on changes: ``JournaldConfigUploadCommand``, ``JournaldConfigInstallCommand``, ``JournaldConfigRemoveCommand``, ``JournaldRestartCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_JournaldDropin``.
        Early-return gates skip yielding when ``current == desired`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``JournaldConfigUploadCommand`` then ``JournaldConfigInstallCommand`` then ``JournaldConfigRemoveCommand``
          then ``JournaldRestartCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original adapting the proposal. The proposed dict is replaced
    # by a hashable tuple of pairs. Whole-file comparison deliberately replaces
    # stale settings rather than merging them. Writing under /etc needs root;
    # the transfer itself remains unprivileged.
    path = _dropin_path(dropin_name)
    desired = _render_config(settings) if present else None
    current = await ctx.facts.get(_JournaldDropin, path)
    if current == desired:
        ctx.reason = f"{path} already {'present' if present else 'absent'}"
        return
    ctx.changed = True
    if present:
        ctx.reason = f"{path} missing or differs, will write"
        spool = _spool_path(path)
        yield JournaldConfigUploadCommand(content=desired, dest=spool)
        yield JournaldConfigInstallCommand(spool=spool, dest=path)
    else:
        ctx.reason = f"{path} present, will remove"
        yield JournaldConfigRemoveCommand(path=path)
    if restarted:
        yield JournaldRestartCommand()


async def persistent(
    ctx: OpContext,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure persistent journal storage is enabled or removed.

    Args:
        ctx (OpContext): Execution context for the operation.
        enabled (bool, optional): Create the persistent directory, set ``Storage=persistent``,
            restart and flush when changed. ``False`` sets ``Storage=volatile``, restarts and removes
            the directory. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl restart systemd-journald.service
    journalctl --rotate
    journalctl --flush
    ```

    Directory/configuration mutations, a restart when configuration changes, and a
      flush when enabling persistent storage or repairing its directory.

    Descriptor types yielded on changes: ``JournaldConfigUploadCommand``, ``JournaldConfigInstallCommand``, ``JournaldRestartCommand``, ``JournaldDirectoryCommand``, ``JournaldMaintenanceCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`JournaldConfig`][reemote.modules.systemd_journald.systemd_journald.JournaldConfig], ``_JournaldPersistentDirectory``, ``_JournaldDropin``.
        Descriptors are constructed in code order (``JournaldConfigUploadCommand`` then ``JournaldConfigInstallCommand`` then ``JournaldRestartCommand``
          then ``JournaldDirectoryCommand`` then ``JournaldMaintenanceCommand``) and their ``shell()``/``transfer()`` methods render command
          lines when the driver materializes the plan, so value validation inside
          ``shell()`` fires at render time. Requests elevate command execution with
          ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. Both halves are fact-gated: the directory's exact
    # mode/owner/group, the dedicated drop-in, and the effective Storage setting.
    # The dedicated 99-reemote-persistent.conf keeps this decision separate from
    # config()'s user-managed drop-in. All mutations need root.
    state = await ctx.facts.get(JournaldConfig)
    mode = state.get("Storage", "auto").strip().lower()
    directory = await ctx.facts.get(_JournaldPersistentDirectory)
    current_dropin = await ctx.facts.get(_JournaldDropin, _PERSISTENT_DROPIN)
    desired_mode = "persistent" if enabled else "volatile"
    desired_dropin = _render_config((("Storage", desired_mode),))
    if mode != desired_mode and current_dropin == desired_dropin:
        raise ValueError(
            f"{_PERSISTENT_DROPIN} already requests Storage={desired_mode}, "
            f"but the effective Storage setting is {mode!r}; a later drop-in overrides it"
        )

    reasons: list[str] = []
    directory_repaired = False
    if enabled:
        if directory != ("2755", "root", "systemd-journal"):
            ctx.changed = True
            directory_repaired = True
            reasons.append("persistent journal directory missing or has wrong metadata, will repair")
            yield JournaldDirectoryCommand(enabled=True)
        else:
            reasons.append("persistent journal directory already correct")

    if current_dropin != desired_dropin:
        ctx.changed = True
        reasons.append(f"Storage={desired_mode} drop-in missing or differs, will configure and restart")
        spool = _spool_path(_PERSISTENT_DROPIN)
        yield JournaldConfigUploadCommand(content=desired_dropin, dest=spool)
        yield JournaldConfigInstallCommand(spool=spool, dest=_PERSISTENT_DROPIN)
        yield JournaldRestartCommand()
    else:
        reasons.append(f"Storage={desired_mode} drop-in already correct")

    if enabled:
        if mode != "persistent" or directory_repaired:
            yield JournaldMaintenanceCommand(action="flush")
    elif directory is not None:
        ctx.changed = True
        reasons.append("persistent journal directory present, will remove")
        yield JournaldDirectoryCommand(enabled=False)
    else:
        reasons.append("persistent journal directory already absent")
    ctx.reason = "; ".join(reasons)


async def vacuum(
    ctx: OpContext,
    size: str | None = None,
    time: str | None = None,
    files: int | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Prune archived journals by size, age, or file count.

    Args:
        ctx (OpContext): Execution context for the operation.
        size (str | None, optional): Maximum disk usage, for example "500M". When
            set, the operation is skipped unless current usage exceeds it. Defaults to
            None.
        time (str | None, optional): Maximum archived-journal age, for example
            "14d". Defaults to None.
        files (int | None, optional): Maximum number of archived journal files.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    journalctl --rotate
    journalctl --flush
    ```

    The journalctl vacuum command when the size threshold is exceeded, or always for
      time/file limits which have no pre-state fact.

    Descriptor types yielded on changes: ``JournaldMaintenanceCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`JournaldDiskUsage`][reemote.modules.systemd_journald.systemd_journald.JournaldDiskUsage].
        Early-return gates skip yielding when ``usage is not None and usage <= _parse_size(size)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``journal disk usage unavailable, will run requested vacuum``; ``journal archive thresholds requested, will vacuum``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``JournaldMaintenanceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. Disk usage can gate a size threshold. Age and count
    # thresholds need the archive inventory to pre-compute, which the proposed
    # fact set does not expose; journalctl itself applies those limits and only
    # removes eligible archived files. This operation needs root.
    if size is None and time is None and files is None:
        raise ValueError("vacuum requires at least one of size, time, or files")
    if size is not None:
        if not isinstance(size, str):
            raise ValueError("size must be journalctl size text")
        _parse_size(size)
    if time is not None and (
        not isinstance(time, str) or not time or any(c in time for c in "\r\n\x00")
    ):
        raise ValueError("time must be non-empty single-line journalctl duration text")
    if files is not None and (
        not isinstance(files, int) or isinstance(files, bool) or files < 0
    ):
        raise ValueError("files must be a non-negative integer")
    if size is not None:
        usage = await ctx.facts.get(JournaldDiskUsage)
        if usage is not None and usage <= _parse_size(size):
            ctx.reason = f"journal disk usage {usage} bytes is within {size}"
            return
        if usage is None:
            ctx.reason = "journal disk usage unavailable, will run requested vacuum"
    else:
        ctx.reason = "journal archive thresholds requested, will vacuum"
    ctx.changed = True
    yield JournaldMaintenanceCommand(action="vacuum", size=size, time=time, files=files)


async def rotate(
    ctx: OpContext,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Rotate all active journal files immediately.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    journalctl --rotate
    journalctl --flush
    ```

    The ``journalctl --rotate`` command, always.

    Descriptor types yielded on changes: ``JournaldMaintenanceCommand``.

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``journal rotation requested``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``JournaldMaintenanceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original and intentionally stateless: rotation is a requested
    # maintenance action, not a declarative state. Needs root.
    ctx.changed = True
    ctx.reason = "journal rotation requested"
    yield JournaldMaintenanceCommand(action="rotate")


async def flush(
    ctx: OpContext,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Flush runtime journal data into persistent storage.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    journalctl --flush
    journalctl --rotate
    ```

    The ``journalctl --flush`` command, always.

    Descriptor types yielded on changes: ``JournaldMaintenanceCommand``.

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``journal flush requested``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``JournaldMaintenanceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original and intentionally stateless: flushing requests a
    # synchronization action rather than converging a declarative value.
    ctx.changed = True
    ctx.reason = "journal flush requested"
    yield JournaldMaintenanceCommand(action="flush")


__all__ = [
    "JournaldConfig",
    "JournaldConfigInstallCommand",
    "JournaldConfigRemoveCommand",
    "JournaldConfigUploadCommand",
    "JournaldDirectoryCommand",
    "JournaldDiskUsage",
    "JournaldMaintenanceCommand",
    "JournaldRestartCommand",
    "JournaldStorageMode",
    "JournaldVerifyStatus",
    "config",
    "flush",
    "persistent",
    "rotate",
    "vacuum",
]
