# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# pam-u2f facts and operations.
#
# Facts inspect the installed PAM module, its configuration, centralized
# credential mappings and active PAM service rules. Operations install distro
# packages and manage the three protected files through spool-and-install.
# Enrollment is deliberately manual: pamu2fcfg requires a physical authenticator.

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from ...commands import Command, TransferCommand
from ...core import OpContext, OperationError
from ...hosts import Host, PrivilegeUnavailableError
from ...trace import load_fact

_CONFIG_PATH = "/etc/security/pam_u2f.conf"
_MAPPINGS_PATH = "/etc/u2f_mappings"
_CONFIG_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_SERVICE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
_USER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\$?\Z")


def _validate_service(service: str) -> None:
    """Run the ``pam_u2f._validate_service`` helper.

    Args:
        service (str): The ``service`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if service in {".", ".."} or not _SERVICE_RE.fullmatch(service):
        raise ValueError(f"not a PAM service name: {service!r}")


def _service_path(service: str, pam_dir: str = "/etc/pam.d") -> str:
    """Run the ``pam_u2f._service_path`` helper.

    Args:
        service (str): The ``service`` parameter.
        pam_dir (str, optional): The ``pam_dir`` parameter. Defaults to '/etc/pam.d'.
    """
    _validate_service(service)
    return f"{pam_dir.rstrip('/')}/{service}"


def _spool_path(dest: str, purpose: str) -> str:
    """Run the ``pam_u2f._spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
        purpose (str): The ``purpose`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-pam-u2f-{purpose}-{digest}/content"


def _render_config(settings: tuple[tuple[str, str], ...]) -> str:
    """Run the ``pam_u2f._render_config`` helper.

    Args:
        settings (tuple[tuple[str, str], ...]): The ``settings`` parameter.
    """
    return "".join(f"{key} = {value}\n" for key, value in sorted(settings))


def _render_mappings(mappings: tuple[tuple[str, tuple[str, ...]], ...]) -> str:
    """Run the ``pam_u2f._render_mappings`` helper.

    Args:
        mappings (tuple[tuple[str, tuple[str, ...]], ...]): The ``mappings`` parameter.
    """
    return "".join(
        f"{user}:{':'.join(entries)}\n" for user, entries in sorted(mappings)
    )


def _validate_config(settings: tuple[tuple[str, str], ...]) -> None:
    """Run the ``pam_u2f._validate_config`` helper.

    Args:
        settings (tuple[tuple[str, str], ...]): The ``settings`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    seen: set[str] = set()
    for key, value in settings:
        if key in seen:
            raise ValueError(f"duplicate pam_u2f setting: {key!r}")
        seen.add(key)
        if key == "conf":
            raise ValueError("conf is ignored inside pam_u2f.conf")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key != key.strip():
            raise ValueError(f"not a pam_u2f setting name: {key!r}")
        if not isinstance(value, str) or any(char in value for char in "\r\n\0"):
            raise ValueError(f"setting {key!r} must be a single-line string")
    content = _render_config(settings)
    if len(content.encode("utf-8")) > 4096:
        raise ValueError("pam_u2f.conf must not exceed 4 KiB")


def _validate_mappings(
    mappings: tuple[tuple[str, tuple[str, ...]], ...],
) -> None:
    """Run the ``pam_u2f._validate_mappings`` helper.

    Args:
        mappings (tuple[tuple[str, tuple[str, ...]], ...]): The ``mappings`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    seen: set[str] = set()
    for user, entries in mappings:
        if user in seen:
            raise ValueError(f"duplicate U2F user: {user!r}")
        seen.add(user)
        if not _USER_RE.fullmatch(user):
            raise ValueError(f"not a U2F username: {user!r}")
        if not entries:
            raise ValueError(f"user {user!r} must have at least one credential")
        for entry in entries:
            if not isinstance(entry, str) or not entry or any(
                char in entry for char in ":\r\n\0"
            ):
                raise ValueError(f"invalid U2F credential for {user!r}")
            fields = entry.split(",")
            if len(fields) != 4 or any(
                not field or any(char.isspace() for char in field)
                for field in fields[:3]
            ) or any(char.isspace() for char in fields[3]):
                raise ValueError(f"invalid U2F credential for {user!r}")


def _validate_rule(rule: str) -> None:
    """Run the ``pam_u2f._validate_rule`` helper.

    Args:
        rule (str): The ``rule`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    fields = rule.split()
    if (
        len(fields) < 3
        or fields[0] != "auth"
        or fields[1] not in {"required", "requisite", "sufficient", "optional"}
        or PurePosixPath(fields[2]).name != "pam_u2f.so"
        or any(char in rule for char in "\r\n\0")
    ):
        raise ValueError(
            "rule must be an active auth PAM rule using pam_u2f.so "
            "(for example: auth required pam_u2f.so cue)"
        )


def _validate_mode(mode: str) -> int:
    """Run the ``pam_u2f._validate_mode`` helper.

    Args:
        mode (str): The ``mode`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not re.fullmatch(r"0?[0-7]{3}", mode):
        raise ValueError("mode must be octal digits, for example 0600 or 0440")
    return int(mode, 8)


# --- Facts -------------------------------------------------------------------


class PamU2fInstalled:
    """Whether the pam_u2f PAM module is present in a standard library path.

    **Commands:**

    ```bash
    for dir in /lib /lib64 /usr/lib /usr/lib64 /usr/local/lib /usr/local/lib64; do
        find "$dir" -name pam_u2f.so -print -quit 2>/dev/null
    done
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        A portable ``-print -quit`` loop replaces a ``find | head`` pipeline.
          Missing directories are harmless, and the module's architecture subdirectory
          is found without assuming x86_64 or glibc.

        Transport uses ``run_shell`` transport.
    """

    # The proposal's ``find | head`` pipeline is replaced by a portable
    # ``-print -quit`` loop. Missing directories are harmless, and the module's
    # architecture subdirectory is found without assuming x86_64 or glibc.
    COMMAND = (
        "for dir in /lib /lib64 /usr/lib /usr/lib64 /usr/local/lib /usr/local/lib64; do "
        'find "$dir" -name pam_u2f.so -print -quit 2>/dev/null; done'
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Return whether any module path was printed. Pure and testable.

        """
        return any(line.strip() for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        installed = getattr(host, "pam_u2f_installed", None)
        if installed is not None:
            return installed
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _Unreadable:
    """Present but unreadable on the first tier of ``_PamU2fFile``.

    """


_UNREADABLE = _Unreadable()


class _PamU2fFile:
    """Raw protected-file read, or None when absent (shared private fact).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the raw file to read. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    MARKER = "#reemote-pam-u2f-file"
    UNREADABLE = "#reemote-pam-u2f-unreadable"

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        inner = (
            f'test -e {quoted} && {{ printf "{cls.MARKER}\\n"; '
            f'cat -- {quoted} || printf "{cls.UNREADABLE}\\n"; }} || true'
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        if getattr(host, "remote_files", None) is not None:
            content = await cls._read(
                host, path, privileged=sudo or su or doas
            )
            if content is _UNREADABLE and not (sudo or su or doas):
                content = await cls._read(host, path, privileged=True)
            return None if content is _UNREADABLE else content
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(path), sudo=sudo, su=su, doas=doas
            )
            return _parse_file(stdout)
        content = await cls._read(host, path, privileged=False)
        if content is _UNREADABLE:
            try:
                content = await cls._read(host, path, privileged=True)
            except PrivilegeUnavailableError:
                return None
        return None if content is _UNREADABLE else content

    @classmethod
    async def _read(cls, host: Host, path: str, *, privileged: bool) -> str | None | _Unreadable:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(path)
            if data is None:
                return None
            can_read = getattr(host, "login_can_read", None)
            if not privileged and can_read is not None and not can_read(path):
                return _UNREADABLE
            return data.decode("utf-8")
        command = cls.command(path)
        if privileged:
            stdout = await host.run_shell_privileged_auto(command)
        else:
            stdout = await host.run_shell(command)
        if stdout == f"{cls.MARKER}\n{cls.UNREADABLE}\n":
            return _UNREADABLE
        return _parse_file(stdout)


def _parse_file(stdout: str) -> str | None:
    """Run the ``pam_u2f._parse_file`` helper.

    Args:
        stdout (str): The ``stdout`` parameter.
    """
    prefix = f"{_PamU2fFile.MARKER}\n"
    if not stdout.startswith(prefix):
        return None
    content = stdout[len(prefix) :]
    if content == f"{_PamU2fFile.UNREADABLE}\n":
        return None
    return content


class _PamU2fMetadata:
    """Root ownership and mode of a managed file (shared private fact).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the file whose ownership and mode are read. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``tuple[int, str, str]`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        # Self-wrap the compound ``if`` read in ``sh -c`` so an elevated
        # (sudo/doas) call elevates the whole statement: those tools exec their
        # payload directly rather than through a shell, so a bare
        # ``sudo if [ -e ... ]; then ...; fi`` dies with a bash syntax error on
        # the target. Matches ``_PamU2fFile.command`` and the install descriptor.
        inner = f"if [ -e {quoted} ]; then stat -c '%a %U %G' -- {quoted}; fi"
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> tuple[int, str, str] | None:
        fields = next(iter(output), "").split()
        if len(fields) != 3 or not re.fullmatch(r"[0-7]+", fields[0]):
            return None
        return int(fields[0], 8), fields[1], fields[2]

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> tuple[int, str, str] | None:
        stats = getattr(host, "file_stats", None)
        if stats is not None:
            value = stats.get(path)
            if value is None:
                return None
            # SimulatedHost stores modes as decimal digits spelling octal.
            mode = value["mode"]
            permissions = int(mode, 8) if isinstance(mode, str) else int(str(mode), 8)
            return permissions, value["user"], value["group"]
        command = cls.command(path)
        stdout = (
            await host.run_shell_privileged(command, sudo=sudo, su=su, doas=doas)
            if sudo or su or doas
            else await host.run_shell(command)
        )
        return cls.parse(stdout.splitlines())


class PamU2fConfig:
    """The active ``name = value`` settings in pam_u2f.conf.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the pam_u2f configuration file; defaults to `/etc/security/pam_u2f.conf`. | `'/etc/security/pam_u2f.conf'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'test -e <path> && { printf "#reemote-pam-u2f-file\\n"; cat -- <path>; } || true'
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by matching
          rows with ``_CONFIG_RE``.
    """

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse active assignments, ignoring comments and malformed lines.

        """
        settings: dict[str, str] = {}
        for line in output:
            match = _CONFIG_RE.match(line.strip())
            if match and not line.lstrip().startswith("#"):
                settings[match.group(1)] = match.group(2)
        return settings

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str = _CONFIG_PATH,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, str]:
        content = await load_fact(_PamU2fFile, host, path, sudo=sudo, su=su, doas=doas)
        return cls.parse((content or "").splitlines())


class PamU2fMappings:
    """Centralized U2F credential lines grouped by username.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `authfile` | `str` | Path of the centralized credential mappings file; defaults to `/etc/u2f_mappings`. | `'/etc/u2f_mappings'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'test -e <authfile> && { printf "#reemote-pam-u2f-file\\n"; cat -- <authfile>; } || true'
    ```

    **Returns:**

    ``dict[str, list[str]]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, list[str]]:
        """Group complete mapping lines, ignoring comments and malformed rows.

        """
        mappings: dict[str, list[str]] = {}
        for raw in output:
            line = raw.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            user, entries = line.split(":", 1)
            if not user or not entries:
                continue
            mappings.setdefault(user, []).append(line)
        return mappings

    @classmethod
    async def process(
        cls,
        host: Host,
        authfile: str = _MAPPINGS_PATH,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, list[str]]:
        content = await load_fact(_PamU2fFile, host, authfile, sudo=sudo, su=su, doas=doas)
        return cls.parse((content or "").splitlines())


class PamServiceU2fRule:
    """Whether a PAM service has an active pam_u2f.so rule.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | PAM service name whose file under `pam_dir` is checked (for example `sudo`). | `'sudo'` |
    | `pam_dir` | `str` | Directory holding the PAM service files. | `'/etc/pam.d'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'test -e /etc/pam.d/<service> && { printf "#reemote-pam-u2f-file\\n"; cat -- /etc/pam.d/<service>; } || true'
    ```

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Detect the module token only on active, non-comment PAM lines.

        """
        for raw in output:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split()
            if (
                len(fields) >= 3
                and fields[0] == "auth"
                and PurePosixPath(fields[2]).name == "pam_u2f.so"
            ):
                return True
        return False

    @classmethod
    async def process(
        cls,
        host: Host,
        service: str = "sudo",
        pam_dir: str = "/etc/pam.d",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> bool:
        path = _service_path(service, pam_dir)
        content = await load_fact(_PamU2fFile, host, path, sudo=sudo, su=su, doas=doas)
        return cls.parse((content or "").splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class PamU2fInstallCommand(Command):
    """Install pam-u2f with the target's apt-get, dnf or apk package manager.

    Yielded by [`install_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.install_pam_u2f] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        # Self-wrap the package-manager dispatch in ``sh -c`` so the elevated
        # request elevates the whole ``if`` statement: sudo/doas exec their
        # payload directly, so a bare ``sudo if command -v apt-get ...; fi``
        # dies with a bash syntax error before installing anything. Matches the
        # sibling ``PamU2fFileInstallCommand``/``PamU2fFilePermissionsCommand``
        # descriptors, which already self-wrap their compound shells.
        inner = (
            "if command -v apt-get >/dev/null 2>&1; then "
            "DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "
            "libpam-u2f pamu2fcfg; "
            "elif command -v dnf >/dev/null 2>&1; then "
            "dnf install -y epel-release && dnf install -y pam-u2f; "
            "elif command -v apk >/dev/null 2>&1; then apk add --no-cache pam-u2f; "
            "else echo 'pam_u2f: no supported package manager' >&2; exit 1; fi"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class PamU2fFileUploadCommand(TransferCommand):
    """Spool managed text without putting credentials or configuration in logs.

    Yielded by [`configure_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.configure_pam_u2f] when a change is planned.

    Dataclass fields: ``content``, ``dest``, ``label``.
    """

    content: str
    dest: str
    label: str = "file"

    def __str__(self) -> str:
        return f"scp <pam_u2f {self.label}> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"umask 077 && mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode("utf-8")), self.dest)
        await host.run_shell(f"chmod 0600 -- {shlex.quote(self.dest)}")


@dataclass(frozen=True)
class PamU2fFileInstallCommand(Command):
    """Install a spooled file as root:root with an explicit restrictive mode.

    Yielded by [`configure_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.configure_pam_u2f] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``mode``.
    """

    spool: str
    dest: str
    mode: int

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        inner = (
            f"mkdir -p {parent} && cp -- {spool} {dest} && "
            f"chown root:root {dest} && chmod {self.mode:04o} {dest} && "
            f"rm -rf -- {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class PamU2fFilePermissionsCommand(Command):
    """Repair ownership and mode without rewriting matching file content.

    Yielded by [`configure_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.configure_pam_u2f] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``dest``, ``mode``.
    """

    dest: str
    mode: int

    def shell(self) -> str:
        dest = shlex.quote(self.dest)
        inner = f"chown root:root {dest} && chmod {self.mode:04o} {dest}"
        return f"sh -c {shlex.quote(inner)}"


async def install_pam_u2f(
    ctx: OpContext,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install the pam_u2f module and registration utility.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The distro package installation command when pam_u2f is absent.

    Descriptor types yielded on changes: ``PamU2fInstallCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, pam_u2f

        yield op(pam_u2f.install_pam_u2f, name="Install pam-u2f", sudo=True)
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PamU2fInstalled`][reemote.modules.pam_u2f.pam_u2f.PamU2fInstalled].
        ``ctx.reason`` explains no-op or change decisions (for example ``pam_u2f module is not installed``; ``pam_u2f module is already installed``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``PamU2fInstallCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra has no pam_u2f operation; this implements the supplied proposal.
    # Debian/Ubuntu split pamu2fcfg from libpam-u2f, while dnf/apk ship one
    # pam-u2f package. On Enterprise Linux pam-u2f lives only in EPEL, which a
    # bare EL9/EL10 host does not enable, so the dnf branch installs
    # epel-release first and only then the package (two separate dnf runs, so
    # the second reads the repository file the first laid down). Runtime manager
    # selection keeps the request deterministic across hosts and needs no
    # sibling package-manager imports.
    if not await ctx.facts.get(PamU2fInstalled):
        ctx.changed = True
        ctx.reason = "pam_u2f module is not installed"
        yield PamU2fInstallCommand()
    else:
        ctx.reason = "pam_u2f module is already installed"


async def configure_pam_u2f(
    ctx: OpContext,
    settings: tuple[tuple[str, str], ...],
    path: str = _CONFIG_PATH,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the complete pam_u2f.conf configuration and its permissions.

    Args:
        ctx (OpContext): Execution context for the operation.
        settings (tuple[tuple[str, str], ...]): Hashable ``(name, value)`` pairs. The
            configuration is replaced with exactly these active settings.
        path (str, optional): Configuration file path. Defaults to _CONFIG_PATH.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated pam_u2f configuration spool-and-install commands.

    Descriptor types yielded on changes: ``PamU2fFileUploadCommand``, ``PamU2fFileInstallCommand``, ``PamU2fFilePermissionsCommand``.

    Examples:

        ```python
        from reemote import op, pam_u2f

        yield op(
            pam_u2f.configure_pam_u2f,
            name="Configure centralized U2F credentials",
            settings=(("authfile", "/etc/u2f_mappings"),),
            sudo=True,
        )
        ```

    Note: Implementation details
        Early-return gates skip yielding when ``current == content`` or ``metadata == (420, 'root', 'root')`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``pam_u2f.conf content and permissions are already correct``; ``pam_u2f.conf content matches; repairing root ownership or mode``;
          ``pam_u2f.conf content differs, will reinstall``), and ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``PamU2fFileUploadCommand`` then ``PamU2fFileInstallCommand`` then ``PamU2fFilePermissionsCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # pyinfra has no pam_u2f operation; this implements the supplied proposal.
    # The proposal's dict argument is deliberately represented as hashable pairs
    # because OperationRequest rejects mutable containers. The file is rendered
    # deterministically and spooled before an elevated root:root 0644 install.
    _validate_config(settings)
    content = _render_config(settings)
    current = await load_fact(
        _PamU2fFile, ctx.host, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    metadata = await load_fact(
        _PamU2fMetadata, ctx.host, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if current == content:
        if metadata == (0o644, "root", "root"):
            ctx.reason = "pam_u2f.conf content and permissions are already correct"
            return
        ctx.changed = True
        ctx.reason = "pam_u2f.conf content matches; repairing root ownership or mode"
        yield PamU2fFilePermissionsCommand(path, 0o644)
        return
    ctx.changed = True
    ctx.reason = "pam_u2f.conf content differs, will reinstall"
    spool = _spool_path(path, "config")
    yield PamU2fFileUploadCommand(content, spool, "config")
    yield PamU2fFileInstallCommand(spool, path, 0o644)


async def sync_u2f_mappings(
    ctx: OpContext,
    user_mappings: tuple[tuple[str, tuple[str, ...]], ...],
    authfile: str = _MAPPINGS_PATH,
    mode: str = "0600",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Synchronize centralized U2F credentials and restrictive permissions.

    Args:
        ctx (OpContext): Execution context for the operation.
        user_mappings (tuple[tuple[str, tuple[str, ...]], ...]): Hashable users
            mapped to tuples of credential entries, without username prefixes.
        authfile (str, optional): Central credential file path. Defaults to
            _MAPPINGS_PATH.
        mode (str, optional): Octal file mode, 0600 or 0440. Defaults to '0600'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated credential spool-and-install commands.

    Descriptor types yielded on changes: ``PamU2fFileUploadCommand``, ``PamU2fFileInstallCommand``, ``PamU2fFilePermissionsCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, pam_u2f

        yield op(
            pam_u2f.sync_u2f_mappings,
            name="Install enrolled credentials",
            user_mappings=(("alice", ("KEY_HANDLE,PUBLIC_KEY,1,",)),),
            sudo=True,
        )
        ```

    Note: Implementation details
        Early-return gates skip yielding when ``current == content`` or ``metadata == (permissions, 'root', 'root')`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``U2F mappings content and permissions are already correct``; ``U2F mappings content matches; repairing root ownership or mode``;
          ``U2F mappings differ, will reinstall``), and ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``PamU2fFileUploadCommand`` then ``PamU2fFileInstallCommand`` then ``PamU2fFilePermissionsCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # pyinfra has no pam_u2f operation; this implements the supplied proposal.
    # Mutable dicts become hashable tuples. Credentials are public authentication
    # material, never private keys; enrollment still requires a manual touch.
    _validate_mappings(user_mappings)
    permissions = _validate_mode(mode)
    if permissions & 0o137:
        raise ValueError("U2F mapping mode must not grant execute or other permissions")
    content = _render_mappings(user_mappings)
    current = await load_fact(
        _PamU2fFile, ctx.host, authfile, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    metadata = await load_fact(
        _PamU2fMetadata, ctx.host, authfile, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if current == content:
        if metadata == (permissions, "root", "root"):
            ctx.reason = "U2F mappings content and permissions are already correct"
            return
        ctx.changed = True
        ctx.reason = "U2F mappings content matches; repairing root ownership or mode"
        yield PamU2fFilePermissionsCommand(authfile, permissions)
        return
    ctx.changed = True
    ctx.reason = "U2F mappings differ, will reinstall"
    spool = _spool_path(authfile, "mappings")
    yield PamU2fFileUploadCommand(content, spool, "mappings")
    yield PamU2fFileInstallCommand(spool, authfile, permissions)


async def enable_pam_u2f_service(
    ctx: OpContext,
    service: str = "sudo",
    rule: str = "auth required pam_u2f.so authfile=/etc/u2f_mappings cue",
    pam_dir: str = "/etc/pam.d",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a PAM service contains an active pam_u2f authentication rule.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str, optional): PAM service filename under /etc/pam.d. Defaults to
            'sudo'.
        rule (str, optional): Complete active PAM rule to append. Defaults to 'auth
            required pam_u2f.so authfile=/etc/u2f_mappings cue'.
        pam_dir (str, optional): PAM configuration directory. Defaults to
            '/etc/pam.d'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated PAM service spool-and-install commands.

    Descriptor types yielded on changes: ``PamU2fFileUploadCommand``, ``PamU2fFileInstallCommand``, ``PamU2fFilePermissionsCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.

    Examples:

        ```python
        from reemote import op, pam_u2f

        yield op(
            pam_u2f.enable_pam_u2f_service,
            name="Require U2F for sudo",
            service="sudo",
            rule="auth required pam_u2f.so authfile=/etc/u2f_mappings cue nouserok",
            sudo=True,
        )
        ```

    Note: Implementation details
        Early-return gates skip yielding when ``PamServiceU2fRule.parse(current.splitlines())`` or ``metadata == (420, 'root', 'root')`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``PamU2fFileUploadCommand`` then ``PamU2fFileInstallCommand`` then ``PamU2fFilePermissionsCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # pyinfra has no pam_u2f operation; this implements the supplied proposal.
    # Any active pam_u2f rule satisfies presence; existing controls/options are
    # never rewritten. Append preserves the rest of the stack and comments. A
    # missing service file is rejected rather than creating a broken PAM stack --
    # and as ``OperationError`` naming the host, because the absence is host state
    # rather than a bad argument: a stock Alpine image ships no sudo package and so
    # no /etc/pam.d/sudo at all, and the caller's deploy, not the library, decides
    # whether that host is a skip.
    _validate_service(service)
    _validate_rule(rule)
    path = _service_path(service, pam_dir)
    current = await load_fact(
        _PamU2fFile, ctx.host, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if current is None:
        raise OperationError(
            f"PAM service file does not exist on {ctx.host.name}: {path}"
        )
    metadata = await load_fact(
        _PamU2fMetadata, ctx.host, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if PamServiceU2fRule.parse(current.splitlines()):
        if metadata == (0o644, "root", "root"):
            ctx.reason = f"{path} already contains an active pam_u2f.so rule"
            return
        ctx.changed = True
        ctx.reason = f"{path} has a pam_u2f.so rule; repairing root ownership or mode"
        yield PamU2fFilePermissionsCommand(path, 0o644)
        return
    ctx.changed = True
    ctx.reason = f"{path} has no active pam_u2f.so rule, will append it"
    content = current + ("" if current.endswith("\n") or not current else "\n") + rule + "\n"
    spool = _spool_path(path, "pam")
    yield PamU2fFileUploadCommand(content, spool, "PAM rule")
    yield PamU2fFileInstallCommand(spool, path, 0o644)


__all__ = [
    "PamServiceU2fRule",
    "PamU2fConfig",
    "PamU2fFileInstallCommand",
    "PamU2fFilePermissionsCommand",
    "PamU2fFileUploadCommand",
    "PamU2fInstallCommand",
    "PamU2fInstalled",
    "PamU2fMappings",
    "configure_pam_u2f",
    "enable_pam_u2f_service",
    "install_pam_u2f",
    "sync_u2f_mappings",
]
