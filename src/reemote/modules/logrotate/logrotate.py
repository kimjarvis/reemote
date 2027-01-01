# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Logrotate facts and operations.
#
# The public facts inspect the installed version, parsed configuration and rotation
# state. Operations manage one drop-in rule, validate configuration, force a rotation
# and reconcile the systemd timer. Like every module namespace, this one imports
# nothing from its siblings: configuration reads share the ``remote_files``
# SimulatedHost seam and timer reads share the systemd simulation stores.

import hashlib
import io
import re
import shlex
import textwrap
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import Host

_STATUS_PATH = "/var/lib/logrotate/status"
_FREQUENCIES = {"hourly", "daily", "weekly", "monthly", "yearly"}
_VERSION = re.compile(r"\blogrotate(?:\s+version)?\s+([^\s]+)")
_STATUS_TIMESTAMP = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:-(\d{1,2}):(\d{1,2}):(\d{1,2}))?$"
)
_ENDSCRIPT = re.compile(r"^\s*endscript\s*$", re.MULTILINE)


class LogrotateRule(TypedDict):
    """``LogrotateRule`` response fields.

    Returned by [`LogrotateConfig`][reemote.modules.logrotate.logrotate.LogrotateConfig].

    Attributes:
        source (str): Configuration file containing this rule.
        paths (list[str]): Quoted log path patterns from the rule header.
        frequency (str | None): Rotation frequency, or None when the rule does not
            set one.
        rotate (int | None): Retention count, or None when the rule does not set
            one.
        compress (bool): Whether compression is enabled.
        delaycompress (bool): Whether compression is delayed by one cycle.
        missingok (bool): Whether missing log files are ignored.
        notifempty (bool): Whether empty log files are skipped.
        create (list[str] | None): ``create`` mode, owner and group, or None when
            absent.
        sharedscripts (bool): Whether scripts run once for the whole rule.
        prerotate (str | None): Prerotate script text, or None when absent.
        postrotate (str | None): Postrotate script text, or None when absent.
        directives (list[str]): Other active directives, preserved as stripped
            source lines.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    source: str
    paths: list[str]
    frequency: str | None
    rotate: int | None
    compress: bool
    delaycompress: bool
    missingok: bool
    notifempty: bool
    create: list[str] | None
    sharedscripts: bool
    prerotate: str | None
    postrotate: str | None
    directives: list[str]


class LogrotateStatusEntry(TypedDict):
    """``LogrotateStatusEntry`` response fields.

    Returned by [`LogrotateStatus`][reemote.modules.logrotate.logrotate.LogrotateStatus].

    Attributes:
        last_rotated (str): Normalized ISO-like timestamp from the state file.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    last_rotated: str


def _empty_rule(source: str, paths: list[str]) -> LogrotateRule:
    """Run the ``logrotate._empty_rule`` helper.

    Args:
        source (str): The ``source`` parameter.
        paths (list[str]): The ``paths`` parameter.
    """
    return {
        "source": source,
        "paths": paths,
        "frequency": None,
        "rotate": None,
        "compress": False,
        "delaycompress": False,
        "missingok": False,
        "notifempty": False,
        "create": None,
        "sharedscripts": False,
        "prerotate": None,
        "postrotate": None,
        "directives": [],
    }


def _parse_config_text(source: str, text: str) -> list[LogrotateRule]:
    """Run the ``logrotate._parse_config_text`` helper.

    Args:
        source (str): The ``source`` parameter.
        text (str): The ``text`` parameter.
    """
    rules: list[LogrotateRule] = []
    current: LogrotateRule | None = None
    script_name: str | None = None
    script_lines: list[str] = []

    for line in text.splitlines():
        stripped = line.strip()
        if current is None:
            try:
                tokens = shlex.split(stripped, comments=True)
            except ValueError:
                continue
            if not tokens or tokens[-1] != "{":
                continue
            paths = tokens[:-1]
            if paths:
                current = _empty_rule(source, paths)
            continue

        if script_name is not None:
            if stripped == "endscript":
                current[script_name] = "\n".join(script_lines)
                script_name = None
                script_lines = []
            else:
                script_lines.append(line.strip())
            continue

        if stripped.split("#", 1)[0].strip() == "}":
            rules.append(current)
            current = None
            continue
        if not stripped or stripped.startswith("#"):
            continue

        keyword_parts = stripped.split(None, 1)
        keyword = keyword_parts[0]
        remainder = keyword_parts[1] if len(keyword_parts) == 2 else ""
        if keyword in _FREQUENCIES:
            current["frequency"] = keyword
        elif keyword == "rotate":
            try:
                current["rotate"] = int(remainder.strip())
            except ValueError:
                current["directives"].append(stripped)
        elif keyword in {"compress", "delaycompress", "missingok", "notifempty", "sharedscripts"}:
            current[keyword] = True
        elif keyword == "create":
            try:
                values = shlex.split(remainder.strip(), comments=True)
            except ValueError:
                values = []
            if values:
                current["create"] = values
            else:
                current["directives"].append(stripped)
        elif keyword in {"prerotate", "postrotate"}:
            script_name = keyword
            script_lines = []
        else:
            current["directives"].append(stripped)

    return rules


def _config_records(output: Iterable[str]) -> list[tuple[str, str]]:
    """Decode the NUL-delimited path/content records emitted by the fact.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    parts = "".join(output).split("\0")
    if parts and parts[-1] == "":
        parts.pop()
    return [(parts[index], parts[index + 1]) for index in range(0, len(parts) - 1, 2)]


# --- Facts -------------------------------------------------------------------


class LogrotateVersion:
    """The installed ``logrotate`` version, or ``None`` when it is absent.

    **Commands:**

    ```bash
    logrotate --version 2>/dev/null || true
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The guard makes a missing binary an absent value rather than a failed gather.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # A reemote original: pyinfra has no dedicated logrotate fact. The guard
    # makes a missing binary an absent value rather than a failed gather.
    COMMAND = "logrotate --version 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        for line in output:
            match = _VERSION.search(line)
            if match:
                return match.group(1)
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        version = getattr(host, "logrotate_version", None)
        if version is not None:
            return version or None
        return cls.parse((await host.run_shell(cls.COMMAND)).splitlines())


class LogrotateConfig:
    """Parsed rotation rules from the main configuration and drop-in directory.

    **Commands:**

    ```bash
    for f in /etc/logrotate.conf /etc/logrotate.d/*; do test -f "$f" && { printf '%s\x00' "$f"; cat -- "$f"; printf '\x00'; }; done 2>/dev/null || true
    ```

    **Returns:**

    ``list[LogrotateRule]``

    ::: reemote.modules.logrotate.logrotate.LogrotateRule
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        One round trip reads the main file and every regular drop-in; NUL separators
          avoid collisions with marker-like config text. Global directives and malformed
          blocks are ignored. Unknown directives inside a rule remain visible in ``directives``
          rather than being lost. Sorting decoded records keeps rule order independent
          of the remote shell's locale and matches the SimulatedHost projection.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results.
    """

    # A reemote original. One round trip reads the main file and every regular
    # drop-in; NUL separators avoid collisions with marker-like config text.
    # Global directives and malformed blocks are ignored. Unknown directives
    # inside a rule remain visible in ``directives`` rather than being lost.
    # Sorting decoded records keeps rule order independent of the remote
    # shell's locale and matches the SimulatedHost projection.
    COMMAND = (
        'for f in /etc/logrotate.conf /etc/logrotate.d/*; do '
        'test -f "$f" && { printf \'%s\\0\' "$f"; cat -- "$f"; '
        'printf \'\\0\'; }; done 2>/dev/null || true'
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[LogrotateRule]:
        rules: list[LogrotateRule] = []
        for source, content in sorted(_config_records(output)):
            rules.extend(_parse_config_text(source, content))
        return rules

    @classmethod
    async def process(cls, host: Host) -> list[LogrotateRule]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            paths = sorted(
                path
                for path in remote_files
                if path == "/etc/logrotate.conf"
                or (
                    path.startswith("/etc/logrotate.d/")
                    and "/" not in path[len("/etc/logrotate.d/") :]
                )
            )
            records = [
                f"{path}\0{remote_files[path].decode('utf-8')}\0" for path in paths
            ]
            return cls.parse(records)
        return cls.parse([await host.run_shell(cls.COMMAND)])


class LogrotateStatus:
    """Last-rotation timestamps keyed by log path.

    **Commands:**

    ```bash
    test -f /var/lib/logrotate/status && cat -- /var/lib/logrotate/status 2>/dev/null || true
    ```

    **Returns:**

    ``dict[str, LogrotateStatusEntry]``

    ::: reemote.modules.logrotate.logrotate.LogrotateStatusEntry
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The version header and malformed rows are skipped; both date-only and older
          timestamp spellings normalize to ISO-like text.

        Transport uses ``run_shell`` transport. ``parse`` works by tokenizing with ``shlex.split``.
    """

    # A reemote original. The version header and malformed rows are skipped;
    # both date-only and older timestamp spellings normalize to ISO-like text.
    COMMAND = f"test -f {_STATUS_PATH} && cat -- {_STATUS_PATH} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, LogrotateStatusEntry]:
        entries: dict[str, LogrotateStatusEntry] = {}
        for line in output:
            try:
                fields = shlex.split(line, comments=True)
            except ValueError:
                continue
            if len(fields) < 2:
                continue
            match = _STATUS_TIMESTAMP.match(fields[1])
            if not match:
                continue
            year, month, day, hour, minute, second = match.groups()
            timestamp = f"{year}-{int(month):02d}-{int(day):02d}"
            if hour is not None:
                timestamp += f"T{int(hour):02d}:{int(minute):02d}:{int(second):02d}"
            entries[fields[0]] = {"last_rotated": timestamp}
        return entries

    @classmethod
    async def process(cls, host: Host) -> dict[str, LogrotateStatusEntry]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(_STATUS_PATH)
            return cls.parse(data.decode("utf-8").splitlines() if data else [])
        return cls.parse((await host.run_shell(cls.COMMAND)).splitlines())


class _RuleFile:
    """Raw managed drop-in text, distinguishing an absent file from empty.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the managed drop-in rule file to read. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """

    MARKER = "#reemote-logrotate-file"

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


class _TimerState:
    """Read the ``_TimerState`` host fact.

    **Commands:**

    ```bash
    systemctl is-active logrotate.timer 2>/dev/null || true
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """
    COMMAND = "systemctl is-active logrotate.timer 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        value = "".join(output).strip()
        return value or None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        services = getattr(host, "services", None)
        if services is not None:
            return services.get("logrotate.timer")
        return cls.parse([await host.run_shell(cls.COMMAND)])


class _TimerEnabled:
    """Read the ``_TimerEnabled`` host fact.

    **Commands:**

    ```bash
    systemctl is-enabled logrotate.timer 2>/dev/null || true
    ```

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """
    COMMAND = "systemctl is-enabled logrotate.timer 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        return "".join(output).strip() == "enabled"

    @classmethod
    async def process(cls, host: Host) -> bool:
        enabled_services = getattr(host, "enabled_services", None)
        if enabled_services is not None:
            return "logrotate.timer" in enabled_services
        return cls.parse([await host.run_shell(cls.COMMAND)])


# --- Operations --------------------------------------------------------------


def _spool_path(dest: str) -> str:
    """Run the ``logrotate._spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-logrotate-{digest}/logrotate.conf"


def _validate_path(value: str, label: str) -> None:
    """Run the ``logrotate._validate_path`` helper.

    Args:
        value (str): The ``value`` parameter.
        label (str): The ``label`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not value.startswith("/") or "\0" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{label} must be an absolute single-line path")


def _render_rule(
    paths: tuple[str, ...],
    frequency: str,
    rotate: int,
    compress: bool,
    delaycompress: bool,
    missingok: bool,
    notifempty: bool,
    create: tuple[str, str, str] | None,
    sharedscripts: bool,
    prerotate: str | None,
    postrotate: str | None,
) -> str:
    """Run the ``logrotate._render_rule`` helper.

    Args:
        paths (tuple[str, ...]): The ``paths`` parameter.
        frequency (str): The ``frequency`` parameter.
        rotate (int): The ``rotate`` parameter.
        compress (bool): The ``compress`` parameter.
        delaycompress (bool): The ``delaycompress`` parameter.
        missingok (bool): The ``missingok`` parameter.
        notifempty (bool): The ``notifempty`` parameter.
        create (tuple[str, str, str] | None): The ``create`` parameter.
        sharedscripts (bool): The ``sharedscripts`` parameter.
        prerotate (str | None): The ``prerotate`` parameter.
        postrotate (str | None): The ``postrotate`` parameter.
    """
    header = " ".join(shlex.quote(path) for path in paths)
    lines = [f"{header} {{", f"    {frequency}", f"    rotate {rotate}"]
    for enabled, directive in (
        (compress, "compress"),
        (delaycompress, "delaycompress"),
        (missingok, "missingok"),
        (notifempty, "notifempty"),
    ):
        if enabled:
            lines.append(f"    {directive}")
    if create is not None:
        values = " ".join(shlex.quote(value) for value in create)
        lines.append(f"    create {values}")
    if sharedscripts:
        lines.append("    sharedscripts")
    for name, script in (("prerotate", prerotate), ("postrotate", postrotate)):
        if script is None:
            continue
        lines.append(f"    {name}")
        lines.extend(f"        {line}" for line in textwrap.dedent(script).strip().splitlines())
        lines.append("    endscript")
    lines.append("}")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class LogrotateUploadCommand(TransferCommand):
    """Spool one rendered logrotate rule in a private ``/tmp`` directory.

    Yielded by [`rule`][reemote.modules.logrotate.logrotate.rule] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <logrotate rule> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        # The path is deterministic so prepare and apply describe the same
        # request, but it must never be reusable by another local user. Create
        # the directory atomically with 0700, or reject an existing path unless
        # it is already a real directory owned by this login user with mode
        # 0700. In particular, do not use ``mkdir -p`` here: it would silently
        # accept an attacker-precreated directory in shared /tmp.
        prepare = (
            f"if [ -e {parent} ] || [ -L {parent} ]; then "
            f"test -d {parent} && test ! -L {parent} && "
            f"test \"$(stat -c %u {parent})\" = \"$(id -u)\" && "
            f"test \"$(stat -c %a {parent})\" = 700; "
            f"else umask 077 && mkdir -m 0700 {parent}; fi"
        )
        await host.run_shell(prepare, check=True)
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class LogrotateValidateCommand(Command):
    """Run ``logrotate -d`` against a staged or installed configuration.

    With ``copy_check`` the file is first copied to a sibling ``.check`` path and validated
      there. The driver elevates every shell descriptor of a ``sudo``/``doas`` request,
      and logrotate refuses (with a non-zero exit from 3.21 onward, silently ignoring
      the file before that) to read a configuration owned by a non-root user; the
      spooled upload file is login-user-owned, so an elevated pre-install validation of
      the spool directly fails on newer logrotate. The copy is created by the running
      user -- root under elevation, so it passes the ownership check, while an
      unelevated request skips the check altogether -- and is removed whatever the
      validator reports.

    Yielded by [`rule`][reemote.modules.logrotate.logrotate.rule] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``config_file``, ``copy_check``.
    """

    config_file: str
    copy_check: bool = False

    def shell(self) -> str:
        config = shlex.quote(self.config_file)
        if not self.copy_check:
            return f"logrotate -d {config}"
        check = shlex.quote(f"{self.config_file}.check")
        inner = (
            f"cp {config} {check} && chmod 600 {check} && "
            f"logrotate -d {check}; rc=$?; rm -f {check}; exit $rc"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class LogrotateInstallCommand(Command):
    """Install a spooled logrotate rule as root-owned mode ``0644``.

    Yielded by [`rule`][reemote.modules.logrotate.logrotate.rule] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str
    dest: str

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        inner = (
            f"mkdir -p {parent} && cp {spool} {dest} && "
            f"chown root:root {dest} && chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class LogrotateRemoveCommand(Command):
    """Remove one managed logrotate drop-in.

    Yielded by [`rule`][reemote.modules.logrotate.logrotate.rule] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``config_file``.
    """

    config_file: str

    def shell(self) -> str:
        return f"rm -f -- {shlex.quote(self.config_file)}"


@dataclass(frozen=True)
class LogrotateRotateCommand(Command):
    """Force one rotation, optionally using an explicit state file.

    Yielded by [`rotate`][reemote.modules.logrotate.logrotate.rotate] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``config_file``, ``state``.
    """

    config_file: str
    state: str | None = None

    def shell(self) -> str:
        parts = ["logrotate", "-vf"]
        if self.state is not None:
            parts.extend(["-s", shlex.quote(self.state)])
        parts.append(shlex.quote(self.config_file))
        return " ".join(parts)


@dataclass(frozen=True)
class LogrotateServiceCommand(Command):
    """Start, stop, enable or disable the logrotate systemd timer.

    Yielded by [`service`][reemote.modules.logrotate.logrotate.service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``unit``.
    """

    action: str
    unit: str

    def shell(self) -> str:
        return f"systemctl {self.action} {shlex.quote(self.unit)}"


async def rule(
    ctx: OpContext,
    paths: tuple[str, ...],
    config_file: str = "/etc/logrotate.d/reemote",
    frequency: str = "daily",
    rotate: int = 7,
    compress: bool = True,
    delaycompress: bool = True,
    missingok: bool = True,
    notifempty: bool = True,
    create: tuple[str, str, str] | None = None,
    sharedscripts: bool = True,
    prerotate: str | None = None,
    postrotate: str | None = None,
    present: bool = True,
    validate: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage one logrotate drop-in rule from typed parameters.

    Args:
        ctx (OpContext): Execution context for the operation.
        paths (tuple[str, ...]): Absolute log paths or glob patterns.
        config_file (str, optional): Drop-in path to manage. Defaults to
            '/etc/logrotate.d/reemote'.
        frequency (str, optional): Rotation interval. Defaults to 'daily'.
        rotate (int, optional): Number of old logs to retain. Defaults to 7.
        compress (bool, optional): Compress rotated logs. Defaults to True.
        delaycompress (bool, optional): Delay compression one cycle. Defaults to
            True.
        missingok (bool, optional): Ignore missing logs. Defaults to True.
        notifempty (bool, optional): Skip empty logs. Defaults to True.
        create (tuple[str, str, str] | None, optional): Mode, owner and group for
            recreated logs. Defaults to None.
        sharedscripts (bool, optional): Run scripts once per rule. Defaults to True.
        prerotate (str | None, optional): Script run before rotation. Defaults to
            None.
        postrotate (str | None, optional): Script run after rotation. Defaults to
            None.
        present (bool, optional): Create or remove the drop-in. Defaults to True.
        validate (bool, optional): Validate staged content with ``logrotate -d`` before
            installation. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Spool, optional validation and install commands when the desired content differs,
      or a removal command when present is False and the file exists.

    Descriptor types yielded on changes: ``LogrotateUploadCommand``, ``LogrotateInstallCommand``, ``LogrotateRemoveCommand``, ``LogrotateValidateCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_RuleFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``LogrotateUploadCommand`` then ``LogrotateInstallCommand`` then ``LogrotateRemoveCommand``
          then ``LogrotateValidateCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original: pyinfra has no logrotate operation to mirror. The
    # whole-file comparison is deliberately textual, so unrelated formatting
    # churns once and then converges. Sequence values are tuples because op()
    # requires hashable arguments. Writes under /etc need root (``sudo=True``);
    # the transfer remains unprivileged in a login-user-owned 0700 spool
    # directory, and validation runs on the exact spooled bytes before the
    # elevated install (through a root-owned check copy, so it also passes
    # on logrotate versions that exit non-zero on user-owned files).
    _validate_path(config_file, "config_file")
    if present:
        if not paths:
            raise ValueError("paths must contain at least one log path")
        for path in paths:
            _validate_path(path, "each log path")
        if frequency not in _FREQUENCIES:
            raise ValueError(f"frequency must be one of {sorted(_FREQUENCIES)}")
        if not isinstance(rotate, int) or isinstance(rotate, bool) or rotate < 0:
            raise ValueError("rotate must be a non-negative integer")
        if delaycompress and not compress:
            raise ValueError("delaycompress requires compress=True")
        if create is not None:
            if len(create) != 3:
                raise ValueError("create must contain mode, owner and group")
            mode, owner, group = create
            if not re.fullmatch(r"[0-7]{3,4}", mode):
                raise ValueError("create mode must be three or four octal digits")
            if not owner or not group or any(
                "\0" in value or "\n" in value or "\r" in value
                for value in (owner, group)
            ):
                raise ValueError("create owner and group must be non-empty single-line values")
        for script in (prerotate, postrotate):
            if script is not None and ("\0" in script or _ENDSCRIPT.search(script)):
                raise ValueError("scripts must not contain NUL or an endscript line")

    current = await ctx.facts.get(_RuleFile, config_file)
    if not present:
        if current is None:
            ctx.reason = f"{config_file} is already absent"
            return
        ctx.changed = True
        ctx.reason = f"remove {config_file}"
        yield LogrotateRemoveCommand(config_file)
        return

    content = _render_rule(
        paths,
        frequency,
        rotate,
        compress,
        delaycompress,
        missingok,
        notifempty,
        create,
        sharedscripts,
        prerotate,
        postrotate,
    )
    if current == content:
        ctx.reason = f"{config_file} already matches the desired rule"
        return

    spool = _spool_path(config_file)
    ctx.changed = True
    ctx.reason = f"install logrotate rule at {config_file}"
    yield LogrotateUploadCommand(content, spool)
    if validate:
        # Validate through a copied check file: the request is usually
        # elevated, and an elevated ``logrotate -d`` rejects the
        # login-user-owned spool bytes wholesale on current versions.
        yield LogrotateValidateCommand(spool, copy_check=True)
    yield LogrotateInstallCommand(spool, config_file)


async def validate(
    ctx: OpContext,
    config_file: str = "/etc/logrotate.conf",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Validate a logrotate configuration with a debug dry run.

    Args:
        ctx (OpContext): Execution context for the operation.
        config_file (str, optional): Configuration file to check. Defaults to
            '/etc/logrotate.conf'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The debug validation command, always (the operation is stateless).

    Descriptor types yielded on changes: ``LogrotateValidateCommand``.

    Note: Implementation details
        Descriptors are constructed in code order (``LogrotateValidateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original and intentionally stateless: every request runs the
    # dry run, even when the previous plan was unchanged. A non-zero exit raises
    # CommandError at apply time and stops the deploy.
    _validate_path(config_file, "config_file")
    ctx.changed = True
    ctx.reason = f"validate {config_file}"
    yield LogrotateValidateCommand(config_file)


async def rotate(
    ctx: OpContext,
    config_file: str = "/etc/logrotate.conf",
    state: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Force an immediate logrotate run.

    Args:
        ctx (OpContext): Execution context for the operation.
        config_file (str, optional): Configuration file to rotate. Defaults to
            '/etc/logrotate.conf'.
        state (str | None, optional): Explicit state file passed with ``-s``.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The forced rotation command, always (the operation is stateless).

    Descriptor types yielded on changes: ``LogrotateRotateCommand``.

    Note: Implementation details
        Descriptors are constructed in code order (``LogrotateRotateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original and intentionally non-idempotent. ``-f`` bypasses the
    # normal interval gate; ``-v`` makes the apply log useful for auditing.
    _validate_path(config_file, "config_file")
    if state is not None:
        _validate_path(state, "state")
    ctx.changed = True
    reason = f"force rotation using {config_file}"
    if state is not None:
        reason += f" with state {state}"
    ctx.reason = reason
    yield LogrotateRotateCommand(config_file, state)


async def service(
    ctx: OpContext,
    running: bool = True,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the ``logrotate.timer`` systemd unit.

    Args:
        ctx (OpContext): Execution context for the operation.
        running (bool, optional): Whether the timer should be active. Defaults to
            True.
        enabled (bool, optional): Whether the timer should be enabled on boot.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated systemctl start/stop and enable/disable commands, only when the timer
      state differs.

    Descriptor types yielded on changes: ``LogrotateServiceCommand``.

    Raises:
        TypeError: When an argument has an unsupported type.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_TimerState``, ``_TimerEnabled``.
        Descriptors are constructed in code order (``LogrotateServiceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original. This operation intentionally targets systemd only;
    # hosts using another scheduler should manage their cron/OpenRC job through
    # the existing server, crontab or openrc namespaces. Private probes keep the
    # zero-cross-module-import invariant and share the standard simulated
    # systemd stores. Flag privileged requests ``sudo=True``.
    if not isinstance(running, bool) or not isinstance(enabled, bool):
        raise TypeError("running and enabled must be booleans")
    state = await ctx.facts.get(_TimerState)
    is_enabled = await ctx.facts.get(_TimerEnabled)
    reasons: list[str] = []
    if running and state != "active":
        ctx.changed = True
        reasons.append("logrotate.timer is not active, will start")
        yield LogrotateServiceCommand("start", "logrotate.timer")
    elif not running and state == "active":
        ctx.changed = True
        reasons.append("logrotate.timer is active, will stop")
        yield LogrotateServiceCommand("stop", "logrotate.timer")
    else:
        reasons.append("logrotate.timer running state already matches")
    if enabled and not is_enabled:
        ctx.changed = True
        reasons.append("logrotate.timer is not enabled, will enable")
        yield LogrotateServiceCommand("enable", "logrotate.timer")
    elif not enabled and is_enabled:
        ctx.changed = True
        reasons.append("logrotate.timer is enabled, will disable")
        yield LogrotateServiceCommand("disable", "logrotate.timer")
    else:
        reasons.append("logrotate.timer boot state already matches")
    ctx.reason = "; ".join(reasons)


__all__ = [
    "LogrotateConfig",
    "LogrotateInstallCommand",
    "LogrotateRemoveCommand",
    "LogrotateRotateCommand",
    "LogrotateRule",
    "LogrotateServiceCommand",
    "LogrotateStatus",
    "LogrotateStatusEntry",
    "LogrotateUploadCommand",
    "LogrotateValidateCommand",
    "LogrotateVersion",
    "rotate",
    "rule",
    "service",
    "validate",
]
