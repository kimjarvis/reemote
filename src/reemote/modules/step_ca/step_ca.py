# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Smallstep ``step-ca`` facts and idempotent operations.
#
# The five public facts inspect installed versions, initialization, configuration and
# certificate metadata. Operations reconcile accounts, pinned binaries, directories,
# initialization, the systemd unit and provisioners. CA passwords are always read from
# files; OIDC client secrets are deliberately not accepted as operation arguments
# because they would appear in process listings and logs.

import json
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import CommandError, Host, PrivilegeUnavailableError

_ABSENT = "__REEMOTE_STEP_CA_ABSENT_7f29b1__"
_DENIAL_MARKERS = (
    "permission denied",
    "a password is required",
    "operation not permitted",
)
_VERSION = re.compile(r"(?:Smallstep CA/|Smallstep CLI/|step version\s+)([^\s]+)")


class StepCaVersion:
    """The installed ``step-ca`` version, or ``None`` when it is absent.

    **Commands:**

    ```bash
    if command -v step-ca >/dev/null 2>&1; then step-ca --version; fi
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    COMMAND = "if command -v step-ca >/dev/null 2>&1; then step-ca --version; fi"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        for line in output:
            match = _VERSION.search(line)
            if match:
                return match.group(1)
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        if hasattr(host, "step_versions"):
            return host.step_versions.get("step-ca")
        return cls.parse((await host.run_shell(cls.COMMAND)).splitlines())


class StepCliVersion:
    """The installed ``step`` CLI version, or ``None`` when it is absent.

    **Commands:**

    ```bash
    if command -v step >/dev/null 2>&1; then step version; fi
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    COMMAND = "if command -v step >/dev/null 2>&1; then step version; fi"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        for line in output:
            match = _VERSION.search(line)
            if match:
                return match.group(1)
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        if hasattr(host, "step_versions"):
            return host.step_versions.get("step")
        return cls.parse((await host.run_shell(cls.COMMAND)).splitlines())


def _protected_command(config_path: str) -> str:
    """Run the ``step_ca._protected_command`` helper.

    Args:
        config_path (str): The ``config_path`` parameter.
    """
    path = shlex.quote(config_path)
    return (
        f"if output=$(LC_ALL=C cat -- {path} 2>&1); then printf '%s' \"$output\"; "
        f"else case \"$output\" in *'No such file or directory'*) "
        f"printf '%s\\n' {_ABSENT};; "
        "*) printf '%s\\n' \"$output\" >&2; exit 1;; esac; fi"
    )


async def _protected_result(host: Host, command: str) -> str:
    """Run the ``step_ca._protected_result`` helper.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandError: When the protected read fails or escalation is unavailable.
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """
    result = await host.run_shell_result(command)
    if result.exit_status == 0:
        return result.stdout or ""
    combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    if any(marker in combined for marker in _DENIAL_MARKERS):
        # Every command reaching here is an ``if``/``case`` compound, and sudo,
        # doas and su exec their argument directly rather than through a shell,
        # so the bare compound would elevate nothing: the escalation tool becomes
        # the first token of ``sh -c``'s parse and the read dies with a shell
        # syntax error instead of an answer (issue #125, finding 13: the hidden
        # ``/etc/step-ca`` parent made ``ensure_directories``' password-file stat
        # escalate on every host, where it failed outright). Wrapping it in
        # ``sh -c`` makes the compound one simple command, so it runs as root --
        # the idiom the ``selinux`` store reads and the ``files`` read-back facts
        # already use for the same reason.
        try:
            return await host.run_shell_privileged_auto(
                f"sh -c {shlex.quote(command)}"
            )
        except PrivilegeUnavailableError as exc:
            raise CommandError(host.name, command, 1, result.stderr) from exc
    raise CommandError(host.name, command, result.exit_status, result.stderr)


async def _protected_text(host: Host, config_path: str) -> str:
    """Run the ``step_ca._protected_text`` helper.

    Args:
        host (Host): The ``host`` parameter.
        config_path (str): The ``config_path`` parameter.
    """
    command = _protected_command(config_path)
    if hasattr(host, "remote_files"):
        content = host.remote_files.get(config_path)
        return _ABSENT if content is None else content.decode()
    return await _protected_result(host, command)


def _protected_exists_command(path: str) -> str:
    """Run the ``step_ca._protected_exists_command`` helper.

    Args:
        path (str): The ``path`` parameter.
    """
    return (
        f"if output=$(LC_ALL=C stat -- {shlex.quote(path)} 2>&1); then printf yes; "
        f"else case \"$output\" in *'No such file or directory'*) printf no;; "
        "*) printf '%s\\n' \"$output\" >&2; exit 1;; esac; fi"
    )


class StepCaInitialized:
    """Whether the CA configuration exists; initialization is never repeated.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `config_path` | `str` | Path of the CA configuration file checked for existence; defaults to `/etc/step-ca/config/ca.json`. | `'/etc/step-ca/config/ca.json'` |

    **Commands:**

    ```bash
    if output=$(LC_ALL=C stat -- <config_path> 2>&1); then printf yes; else printf no; fi
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandError: When the protected read fails or escalation is unavailable.
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses ``run_shell_result`` for the unprivileged read, then ``run_shell_privileged_auto`` on an access denial; the command is wrapped in ``sh -c`` for that elevated retry.
    """

    @classmethod
    def command(cls, config_path: str = "/etc/step-ca/config/ca.json") -> str:
        return _protected_exists_command(config_path)

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        return "".join(output).strip() == "yes"

    @classmethod
    async def process(
        cls, host: Host, config_path: str = "/etc/step-ca/config/ca.json"
    ) -> bool:
        if hasattr(host, "remote_files"):
            return config_path in host.remote_files
        return cls.parse([await _protected_result(host, cls.command(config_path))])


class StepCaConfig:
    """Parsed ``ca.json``, or ``None`` when the CA is not initialized.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `config_path` | `str` | Path of the CA `ca.json` file to parse; defaults to `/etc/step-ca/config/ca.json`. | `'/etc/step-ca/config/ca.json'` |

    **Commands:**

    ```bash
    if output=$(LC_ALL=C cat -- <config_path> 2>&1); then printf '%s' "$output"; else printf '<absent-marker>'; fi
    ```

    **Returns:**

    `dict[str, ```Any```]` | None

    Raises:
        CommandError: When the protected read fails or escalation is unavailable.
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
        TypeError: When an argument has an unsupported type.

    Note: Implementation details
        Transport uses ``run_shell_result`` for the unprivileged read, then ``run_shell_privileged_auto`` on an access denial; the command is wrapped in ``sh -c`` for that elevated retry. ``parse`` works by decoding
          JSON output with ``json.loads``, returning ``None`` when input is empty or unmatched.
    """

    @classmethod
    def command(cls, config_path: str = "/etc/step-ca/config/ca.json") -> str:
        return _protected_command(config_path)

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any] | None:
        text = "\n".join(output).strip()
        if not text or text == _ABSENT:
            return None
        value = json.loads(text)
        if not isinstance(value, dict):
            raise TypeError("step-ca configuration must be a JSON object")
        return value

    @classmethod
    async def process(
        cls, host: Host, config_path: str = "/etc/step-ca/config/ca.json"
    ) -> dict[str, Any] | None:
        return cls.parse([await _protected_text(host, config_path)])


class StepCaCertMetadata(TypedDict):
    """Certificate identity and expiry metadata.

    Returned by [`StepCaCertInfo`][reemote.modules.step_ca.step_ca.StepCaCertInfo].

    Attributes:
        subject (str): Distinguished subject name, or a JSON-encoded structured
            subject.
        issuer (str): Distinguished issuer name, or a JSON-encoded structured
            issuer.
        not_after (str): Certificate expiry timestamp from ``validity.end``; empty when
            absent.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    subject: str
    issuer: str
    not_after: str


def _certificate_name(distinguished_name: Any, structured: Any) -> str:
    """Run the ``step_ca._certificate_name`` helper.

    Args:
        distinguished_name (Any): The ``distinguished_name`` parameter.
        structured (Any): The ``structured`` parameter.
    """
    if isinstance(distinguished_name, str) and distinguished_name:
        return distinguished_name
    if isinstance(structured, str):
        return structured
    if isinstance(structured, dict):
        return json.dumps(structured, sort_keys=True)
    return ""


class StepCaCertInfo:
    """Inspect a local CA certificate through ``step certificate inspect``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `cert_path` | `str` | Path of the CA certificate inspected with `step certificate inspect`; defaults to `/etc/step-ca/certs/root_ca.crt`. | `'/etc/step-ca/certs/root_ca.crt'` |

    **Commands:**

    ```bash
    if command -v step >/dev/null 2>&1 && test -f <cert_path>; then step certificate inspect --format json -- <cert_path>; fi
    ```

    **Returns:**

    ``StepCaCertMetadata`` | None

    ::: reemote.modules.step_ca.step_ca.StepCaCertMetadata
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        TypeError: When an argument has an unsupported type.

    Note: Implementation details
        Transport uses ``run_shell`` transport. ``parse`` works by decoding JSON output with
          ``json.loads``, returning ``None`` when input is empty or unmatched.
    """

    @classmethod
    def command(cls, cert_path: str = "/etc/step-ca/certs/root_ca.crt") -> str:
        path = shlex.quote(cert_path)
        return (
            "if command -v step >/dev/null 2>&1 && "
            f"test -f {path}; then step certificate inspect --format json -- {path}; fi"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> StepCaCertMetadata | None:
        text = "\n".join(output).strip()
        if not text:
            return None
        value = json.loads(text)
        if not isinstance(value, dict):
            raise TypeError("step certificate inspect must return a JSON object")
        validity = value.get("validity", {})
        not_after = validity.get("end", "") if isinstance(validity, dict) else ""
        return StepCaCertMetadata(
            subject=_certificate_name(value.get("subject_dn"), value.get("subject")),
            issuer=_certificate_name(value.get("issuer_dn"), value.get("issuer")),
            not_after=str(
                not_after or value.get("notAfter") or value.get("not_after") or ""
            ),
        )

    @classmethod
    async def process(
        cls, host: Host, cert_path: str = "/etc/step-ca/certs/root_ca.crt"
    ) -> StepCaCertMetadata | None:
        if hasattr(host, "step_certs"):
            value = host.step_certs.get(cert_path)
            return None if value is None else dict(value)
        return cls.parse([await host.run_shell(cls.command(cert_path))])


class _StepGroup:
    """Read the ``_StepGroup`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `group` | `str` | Group name queried with `getent group`. | <em>required</em> |

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """
    @classmethod
    async def process(cls, host: Host, group: str) -> bool:
        if hasattr(host, "os_groups"):
            return group in host.os_groups
        command = f"getent group {shlex.quote(group)}"
        return bool((await host.run_shell(command)).strip())


class _StepUser:
    """Read the ``_StepUser`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user` | `str` | User name queried with `getent passwd`, returning its login shell. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """
    @classmethod
    async def process(cls, host: Host, user: str) -> str | None:
        if hasattr(host, "os_users"):
            entry = host.os_users.get(user)
            return None if entry is None else str(entry.get("shell", ""))
        command = f"getent passwd {shlex.quote(user)}"
        line = (await host.run_shell(command)).strip()
        return line.split(":")[-1] if line else None


class _StepDirectory:
    """Read the ``_StepDirectory`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Directory path whose owner, group and mode are probed. | <em>required</em> |

    **Returns:**

    ``tuple[str, str, str]`` | None

    Raises:
        CommandError: When the protected read fails or escalation is unavailable.
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """
    @classmethod
    async def process(cls, host: Host, path: str) -> tuple[str, str, str] | None:
        if hasattr(host, "directory_stats"):
            stats = host.directory_stats.get(path)
            if not stats:
                return None
            return str(stats["user"]), str(stats["group"]), str(stats["mode"])
        output = await _protected_result(host, _protected_stats_command(path))
        if output == _ABSENT:
            return None
        parts = output.split()
        return (parts[0], parts[1], parts[2]) if len(parts) == 3 else None


class _StepFileStats:
    """Read the ``_StepFileStats`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | File path whose owner, group and mode are probed. | <em>required</em> |

    **Returns:**

    ``tuple[str, str, str]`` | None

    Raises:
        CommandError: When the protected read fails or escalation is unavailable.
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """
    @classmethod
    async def process(cls, host: Host, path: str) -> tuple[str, str, str] | None:
        if hasattr(host, "file_stats"):
            stats = host.file_stats.get(path)
            if not stats:
                return None
            return str(stats["user"]), str(stats["group"]), str(stats["mode"])
        return await _protected_stats(host, path)


def _protected_stats_command(path: str) -> str:
    """Run the ``step_ca._protected_stats_command`` helper.

    Args:
        path (str): The ``path`` parameter.
    """
    return (
        f"if output=$(LC_ALL=C stat -c '%U %G %a' -- {shlex.quote(path)} 2>&1); "
        f'then printf \'%s\' "$output"; else case "$output" in '
        f"*'No such file or directory'*) printf '%s' {_ABSENT};; "
        "*) printf '%s\\n' \"$output\" >&2; exit 1;; esac; fi"
    )


async def _protected_stats(host: Host, path: str) -> tuple[str, str, str] | None:
    """Run the ``step_ca._protected_stats`` helper.

    Args:
        host (Host): The ``host`` parameter.
        path (str): The ``path`` parameter.
    """
    output = await _protected_result(host, _protected_stats_command(path))
    if output == _ABSENT:
        return None
    parts = output.split()
    return (parts[0], parts[1], parts[2]) if len(parts) == 3 else None


class _StepUnit:
    """Read the ``_StepUnit`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the unit file whose raw text is read. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """
    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        if hasattr(host, "remote_files"):
            content = host.remote_files.get(path)
            return None if content is None else content.decode()
        output = await host.run_shell(
            f"if test -f {shlex.quote(path)}; then cat {shlex.quote(path)}; fi"
        )
        return output if output else None


class _StepService:
    """Read the ``_StepService`` host fact.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | Service name checked with `systemctl is-active` and `systemctl is-enabled`. | <em>required</em> |

    **Returns:**

    ``tuple[bool, bool]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """
    @classmethod
    async def process(cls, host: Host, service: str) -> tuple[bool, bool]:
        if hasattr(host, "services"):
            return (
                host.services.get(service) == "active",
                service in host.enabled_services,
            )
        command = (
            f"systemctl is-active --quiet {shlex.quote(service)} && printf a; "
            f"systemctl is-enabled --quiet {shlex.quote(service)} && printf e"
        )
        state = await host.run_shell(command)
        return "a" in state, "e" in state


@dataclass(frozen=True)
class StepGroupAddCommand(Command):
    """Command descriptor for [`ensure_user`][reemote.modules.step_ca.step_ca.ensure_user].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``user``.
    """
    user: str = "step"

    def shell(self) -> str:
        return f"groupadd --system {shlex.quote(self.user)}"


@dataclass(frozen=True)
class StepUserAddCommand(Command):
    """Command descriptor for [`ensure_user`][reemote.modules.step_ca.step_ca.ensure_user].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``user``, ``group``, ``login_shell``.
    """
    user: str = "step"
    group: str = "step"
    login_shell: str = "/usr/sbin/nologin"

    def shell(self) -> str:
        return (
            f"useradd --system --gid {shlex.quote(self.group)} "
            f"--shell {shlex.quote(self.login_shell)} --no-create-home {shlex.quote(self.user)}"
        )


@dataclass(frozen=True)
class StepUserModifyCommand(Command):
    """Command descriptor for [`ensure_user`][reemote.modules.step_ca.step_ca.ensure_user].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``user``, ``login_shell``.
    """
    user: str = "step"
    login_shell: str = "/usr/sbin/nologin"

    def shell(self) -> str:
        return (
            f"usermod --shell {shlex.quote(self.login_shell)} {shlex.quote(self.user)}"
        )


@dataclass(frozen=True)
class StepDirectoryCommand(Command):
    """Command descriptor for [`ensure_directories`][reemote.modules.step_ca.step_ca.ensure_directories].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``user``, ``group``, ``mode``.
    """
    path: str
    user: str
    group: str
    mode: str

    def shell(self) -> str:
        body = (
            f"mkdir -p {shlex.quote(self.path)} && "
            f"chown {shlex.quote(self.user)}:{shlex.quote(self.group)} {shlex.quote(self.path)} && "
            f"chmod {shlex.quote(self.mode)} {shlex.quote(self.path)}"
        )
        return f"sh -c {shlex.quote(body)}"


@dataclass(frozen=True)
class StepPasswordModeCommand(Command):
    """Command descriptor for [`ensure_directories`][reemote.modules.step_ca.step_ca.ensure_directories].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``password_file``, ``user``, ``group``.
    """
    password_file: str
    user: str = "step"
    group: str = "step"

    def shell(self) -> str:
        path = shlex.quote(self.password_file)
        body = (
            f"if test -f {path}; then "
            f"chown {shlex.quote(self.user)}:{shlex.quote(self.group)} {path} && "
            f"chmod 0400 {path}; fi"
        )
        return f"sh -c {shlex.quote(body)}"


@dataclass(frozen=True)
class StepInstallBinariesCommand(Command):
    """Command descriptor for [`install_binaries`][reemote.modules.step_ca.step_ca.install_binaries].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``version``, ``cli_source_url``, ``cli_sha256``, ``ca_source_url``, ``ca_sha256``, ``bin_dir``.
    """
    version: str
    cli_source_url: str
    cli_sha256: str
    ca_source_url: str
    ca_sha256: str
    bin_dir: str = "/usr/local/bin"

    def shell(self) -> str:
        cli_target = shlex.quote(self.bin_dir.rstrip("/") + "/step")
        ca_target = shlex.quote(self.bin_dir.rstrip("/") + "/step-ca")
        body = (
            "set -eu; tmp=$(mktemp -d); "
            "trap 'rm -rf \"$tmp\"' EXIT HUP INT TERM; "
            'mkdir -p "$tmp/cli" "$tmp/ca"; '
            f'curl -fsSL {shlex.quote(self.cli_source_url)} -o "$tmp/cli.tar.gz"; '
            f"printf '%s  %s\\n' {shlex.quote(self.cli_sha256)} \"$tmp/cli.tar.gz\" | sha256sum -c -; "
            'tar -xzf "$tmp/cli.tar.gz" -C "$tmp/cli"; '
            f'curl -fsSL {shlex.quote(self.ca_source_url)} -o "$tmp/ca.tar.gz"; '
            f"printf '%s  %s\\n' {shlex.quote(self.ca_sha256)} \"$tmp/ca.tar.gz\" | sha256sum -c -; "
            'tar -xzf "$tmp/ca.tar.gz" -C "$tmp/ca"; '
            # The two archives use different layouts: the CLI nests its binary
            # under a ``step_<version>/bin/`` directory, while the CA keeps
            # ``step-ca`` at the extraction root. Resolve the CLI binary through
            # that wrapper (falling back to a flat ``step`` for a release that
            # drops it) so a versioned top-level directory no longer breaks the
            # install step.
            'cli_step=$(ls "$tmp"/cli/*/bin/step 2>/dev/null | head -n1); '
            f'install -m 0755 "${{cli_step:-$tmp/cli/step}}" {cli_target}; '
            f'install -m 0755 "$tmp/ca/step-ca" {ca_target}'
        )
        return f"sh -c {shlex.quote(body)}"


@dataclass(frozen=True)
class StepCaInitCommand(Command):
    """Command descriptor for [`initialize_ca`][reemote.modules.step_ca.step_ca.initialize_ca].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``ca_name``, ``dns_names``, ``address``, ``provisioner_name``, ``password_file``, ``config_path``, ``deployment_type``,
      ``user``, ``group``, ``step_bin``.
    """
    ca_name: str
    dns_names: tuple[str, ...]
    address: str
    provisioner_name: str
    password_file: str
    config_path: str
    deployment_type: str = "standalone"
    user: str = "step"
    group: str = "step"
    step_bin: str = "/usr/local/bin/step"

    @property
    def step_path(self) -> str:
        return str(PurePosixPath(self.config_path).parent.parent)

    def shell(self) -> str:
        # The CLI is named by path, not found on PATH: ``initialize_ca`` runs
        # elevated, and sudo's ``secure_path`` on Enterprise Linux is
        # ``/sbin:/bin:/usr/sbin:/usr/bin`` -- no ``/usr/local/bin``, where
        # ``install_binaries`` puts the binaries (issue #125, finding 13). A bare
        # ``step`` therefore answered ``command not found`` there while resolving
        # everywhere else. ``configure_service`` names ``step_ca_bin`` for the
        # same reason.
        args = [self.step_bin, "ca", "init", f"--name={self.ca_name}"]
        args.extend(f"--dns={dns}" for dns in self.dns_names)
        args.extend(
            [
                f"--address={self.address}",
                f"--provisioner={self.provisioner_name}",
                f"--password-file={self.password_file}",
                f"--deployment-type={self.deployment_type}",
            ]
        )
        # Recheck in the privileged shell to close the prepare/apply race. The
        # CLI derives every PKI path from STEPPATH; it has no --ca-config flag.
        body = (
            "set -eu; "
            f"if test -e {shlex.quote(self.config_path)}; then exit 0; fi; "
            f"export STEPPATH={shlex.quote(self.step_path)}; "
            + " ".join(shlex.quote(arg) for arg in args)
            + " </dev/null; "
            f"chown -R {shlex.quote(self.user)}:{shlex.quote(self.group)} "
            f"{shlex.quote(self.step_path)}"
        )
        return f"sh -c {shlex.quote(body)}"


@dataclass(frozen=True)
class StepUnitInstallCommand(Command):
    """Command descriptor for [`configure_service`][reemote.modules.step_ca.step_ca.configure_service].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``content``.
    """
    path: str
    content: str

    def shell(self) -> str:
        body = (
            "set -eu; tmp=$(mktemp); trap 'rm -f \"$tmp\"' EXIT HUP INT TERM; "
            f"printf '%s' {shlex.quote(self.content)} > \"$tmp\"; "
            f'install -o root -g root -m 0644 "$tmp" {shlex.quote(self.path)}'
        )
        return f"sh -c {shlex.quote(body)}"


@dataclass(frozen=True)
class StepServiceCommand(Command):
    """Command descriptor for [`configure_service`][reemote.modules.step_ca.step_ca.configure_service].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``service``, ``running``, ``enabled``, ``daemon_reload``, ``restarted``.
    """
    service: str
    running: bool
    enabled: bool
    daemon_reload: bool = False
    restarted: bool = False

    def shell(self) -> str:
        steps = ["systemctl daemon-reload"] if self.daemon_reload else []
        if self.restarted and self.running:
            steps.append(f"systemctl restart {shlex.quote(self.service)}")
        else:
            steps.append(
                f"systemctl {'start' if self.running else 'stop'} {shlex.quote(self.service)}"
            )
        steps.append(
            f"systemctl {'enable' if self.enabled else 'disable'} {shlex.quote(self.service)}"
        )
        return f"sh -c {shlex.quote(' && '.join(steps))}"


@dataclass(frozen=True)
class StepProvisionerAddCommand(Command):
    """Command descriptor for [`ensure_provisioner`][reemote.modules.step_ca.step_ca.ensure_provisioner].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``provisioner_name``, ``provisioner_type``, ``ca_config``, ``ca_url``, ``create``, ``force_cn``, ``require_eab``,
      ``challenge``, ``client_id``, ``configuration_endpoint``, ``admins``, ``domains``, ``groups``, ``x5c_roots``, ``password_file``,
      ``admin_cert`` and further fields.
    """
    provisioner_name: str
    provisioner_type: str
    ca_config: str
    ca_url: str = "https://localhost:9000"
    create: bool = False
    force_cn: bool = False
    require_eab: bool = False
    challenge: str = ""
    client_id: str = ""
    configuration_endpoint: str = ""
    admins: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    groups: tuple[str, ...] = ()
    x5c_roots: str = ""
    password_file: str = ""
    admin_cert: str = ""
    admin_key: str = ""
    admin_password_file: str = ""
    step_bin: str = "/usr/local/bin/step"
    root_cert: str = ""

    def shell(self) -> str:
        # Elevated, so the CLI is named by path: see ``StepCaInitCommand``.
        args = [self.step_bin, "ca", "provisioner", "add", self.provisioner_name]
        args.append(f"--type={self.provisioner_type}")
        args.extend([f"--ca-config={self.ca_config}", f"--ca-url={self.ca_url}"])
        for enabled, flag in (
            (self.create, "--create"),
            (self.force_cn, "--force-cn"),
            (self.require_eab, "--require-eab"),
        ):
            if enabled:
                args.append(flag)
        for flag, value in (
            ("--root", self.root_cert),
            ("--challenge", self.challenge),
            ("--client-id", self.client_id),
            ("--configuration-endpoint", self.configuration_endpoint),
            ("--x5c-roots", self.x5c_roots),
            ("--password-file", self.password_file),
            ("--admin-cert", self.admin_cert),
            ("--admin-key", self.admin_key),
            ("--admin-password-file", self.admin_password_file),
        ):
            if value:
                args.append(f"{flag}={value}")
        for flag, values in (
            ("--admin", self.admins),
            ("--domain", self.domains),
            ("--group", self.groups),
        ):
            args.extend(f"{flag}={value}" for value in values)
        return " ".join(shlex.quote(arg) for arg in args)


async def ensure_user(
    ctx: OpContext,
    user: str = "step",
    group: str = "step",
    shell: str = "/usr/sbin/nologin",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create the system group and user, or reconcile an existing login shell.

    Args:
        ctx (OpContext): Execution context for the operation.
        user (str, optional): System account name. Defaults to 'step'.
        group (str, optional): Primary group name. Defaults to 'step'.
        shell (str, optional): Login shell. Defaults to '/usr/sbin/nologin'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated account management commands.

    Descriptor types yielded on changes: ``StepGroupAddCommand``, ``StepUserAddCommand``, ``StepUserModifyCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_StepUser``, ``_StepGroup``.
        Descriptors are constructed in code order (``StepGroupAddCommand`` then ``StepUserAddCommand`` then ``StepUserModifyCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """
    reasons = []
    if not await ctx.facts.get(_StepGroup, group=group):
        ctx.changed = True
        reasons.append("group will be created")
        yield StepGroupAddCommand(user=group)
    current = await ctx.facts.get(_StepUser, user=user)
    if current is None:
        ctx.changed = True
        reasons.append("user will be created")
        yield StepUserAddCommand(user=user, group=group, login_shell=shell)
    elif current != shell:
        ctx.changed = True
        reasons.append("login shell will be updated")
        yield StepUserModifyCommand(user=user, login_shell=shell)
    ctx.reason = (
        "; ".join(reasons)
        if reasons
        else f"user {user} and group {group} already exist"
    )


async def install_binaries(
    ctx: OpContext,
    version: str,
    cli_source_url: str,
    cli_sha256: str,
    ca_source_url: str,
    ca_sha256: str,
    bin_dir: str = "/usr/local/bin",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install pinned, checksum-verified Smallstep CLI and CA release archives.

    Args:
        ctx (OpContext): Execution context for the operation.
        version (str): Explicit semantic release version, such as ``0.28.2``.
        cli_source_url (str): CLI archive URL; ``{version}`` is expanded.
        cli_sha256 (str): Expected 64-character hexadecimal CLI archive digest.
        ca_source_url (str): CA archive URL; ``{version}`` is expanded.
        ca_sha256 (str): Expected 64-character hexadecimal CA archive digest.
        bin_dir (str, optional): Binary installation directory. Defaults to
            '/usr/local/bin'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated checksum-verified binary installation command.

    Descriptor types yielded on changes: ``StepInstallBinariesCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`StepCaVersion`][reemote.modules.step_ca.step_ca.StepCaVersion], [`StepCliVersion`][reemote.modules.step_ca.step_ca.StepCliVersion].
        Early-return gates skip yielding when ``all((value == version for value in versions))`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``StepInstallBinariesCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``step`` and ``step-ca`` come from separate Smallstep repositories and
    # release archives whose layouts differ: the CLI nests its binary under a
    # ``step_<version>/bin/`` directory while the CA keeps ``step-ca`` at the
    # archive root, so the installer locates each rather than assuming a root
    # file. Installing either binary changes the request; exact installed
    # versions make it a no-op. The complete mutation runs elevated behind
    # ``sudo=True``.
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise ValueError("version must be an explicit release version")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", cli_sha256):
        raise ValueError("cli_sha256 must be a 64-character hexadecimal digest")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", ca_sha256):
        raise ValueError("ca_sha256 must be a 64-character hexadecimal digest")
    cli_url = cli_source_url.replace("{version}", version)
    ca_url = ca_source_url.replace("{version}", version)
    if "{version}" in cli_url or "{version}" in ca_url:
        raise ValueError("source URLs still contain an unresolved {version}")
    versions = (
        await ctx.facts.get(StepCaVersion),
        await ctx.facts.get(StepCliVersion),
    )
    if all(value == version for value in versions):
        ctx.reason = f"step and step-ca are already {version}"
        return
    ctx.changed = True
    ctx.reason = f"step and step-ca will be installed at {version}"
    yield StepInstallBinariesCommand(
        version, cli_url, cli_sha256, ca_url, ca_sha256, bin_dir
    )


async def ensure_directories(
    ctx: OpContext,
    user: str = "step",
    group: str = "step",
    config_dir: str = "/etc/step-ca/config",
    secrets_dir: str = "/etc/step-ca/secrets",
    data_dir: str = "/etc/step-ca/db",
    password_file: str = "/etc/step-ca/secrets/password.txt",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reconcile CA directories and tighten an existing password file to 0400.

    Args:
        ctx (OpContext): Execution context for the operation.
        user (str, optional): Directory and password owner. Defaults to 'step'.
        group (str, optional): Directory and password group. Defaults to 'step'.
        config_dir (str, optional): Configuration directory. Defaults to
            '/etc/step-ca/config'.
        secrets_dir (str, optional): Secrets directory. Defaults to
            '/etc/step-ca/secrets'.
        data_dir (str, optional): Persistent database directory. Defaults to
            '/etc/step-ca/db'.
        password_file (str, optional): Existing CA password file to restrict.
            Defaults to '/etc/step-ca/secrets/password.txt'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated directory and password permission commands.

    Descriptor types yielded on changes: ``StepPasswordModeCommand``, ``StepDirectoryCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_StepDirectory``, ``_StepFileStats``.
        Descriptors are constructed in code order (``StepPasswordModeCommand`` then ``StepDirectoryCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """
    reasons = []
    for path in dict.fromkeys((config_dir, secrets_dir, data_dir)):
        desired_mode = "700" if path == data_dir else "750"
        desired = (user, group, desired_mode)
        current = await ctx.facts.get(_StepDirectory, path=path)
        if current != desired:
            ctx.changed = True
            reasons.append(f"{path} will be reconciled")
            yield StepDirectoryCommand(path, user, group, desired_mode)
    if await ctx.facts.get(_StepFileStats, path=password_file) not in (
        None,
        (user, group, "400"),
    ):
        ctx.changed = True
        reasons.append("password file will be restricted to 0400")
        yield StepPasswordModeCommand(password_file, user, group)
    ctx.reason = (
        "; ".join(reasons)
        if reasons
        else "CA directories and password permissions are already reconciled"
    )


async def initialize_ca(
    ctx: OpContext,
    ca_name: str,
    dns_names: tuple[str, ...] = ("localhost",),
    address: str = ":443",
    provisioner_name: str = "admin",
    password_file: str = "/etc/step-ca/secrets/password.txt",
    config_path: str = "/etc/step-ca/config/ca.json",
    deployment_type: str = "standalone",
    user: str = "step",
    group: str = "step",
    step_bin: str = "/usr/local/bin/step",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Initialize once, guarded by the existence of ``ca.json``.

    Args:
        ctx (OpContext): Execution context for the operation.
        ca_name (str): Human-readable certificate authority name.
        dns_names (tuple[str, ...], optional): DNS subject alternative names.
            Defaults to ('localhost',).
        address (str, optional): Listen address. Defaults to ':443'.
        provisioner_name (str, optional): Initial JWK provisioner name. Defaults to
            'admin'.
        password_file (str, optional): Existing password file. Defaults to
            '/etc/step-ca/secrets/password.txt'.
        config_path (str, optional): Target ``ca.json`` path. Defaults to
            '/etc/step-ca/config/ca.json'.
        deployment_type (str, optional): One of standalone, linked or hosted.
            Defaults to 'standalone'.
        user (str, optional): Owner of generated CA files. Defaults to 'step'.
        group (str, optional): Group of generated CA files. Defaults to 'step'.
        step_bin (str, optional): CLI executable the elevated shell runs. Defaults
            to '/usr/local/bin/step'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated non-interactive CA initialization command.

    Descriptor types yielded on changes: ``StepCaInitCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`StepCaInitialized`][reemote.modules.step_ca.step_ca.StepCaInitialized].
        Early-return gates skip yielding when ``await ctx.facts.get(StepCaInitialized, config_path=config_path)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``CA is already initialized``; ``CA will be initialized``), and
          ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``StepCaInitCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The password must already exist in a readable file. This operation never
    # generates or logs it, and an initialized CA is never overwritten.
    if not ca_name.strip():
        raise ValueError("ca_name must not be empty")
    if not dns_names or any(not dns.strip() for dns in dns_names):
        raise ValueError("dns_names must contain at least one non-empty name")
    if deployment_type not in ("standalone", "linked", "hosted"):
        raise ValueError("deployment_type must be standalone, linked or hosted")
    if not provisioner_name.strip() or not password_file.strip():
        raise ValueError("provisioner_name and password_file must not be empty")
    if not user.strip() or not group.strip():
        raise ValueError("user and group must not be empty")
    path = PurePosixPath(config_path)
    if (
        not path.is_absolute()
        or path.parent.name != "config"
        or path.name != "ca.json"
        or str(path.parent.parent) == "/"
    ):
        raise ValueError(
            "config_path must be <step_path>/config/ca.json under an absolute STEPPATH"
        )
    if await ctx.facts.get(StepCaInitialized, config_path=config_path):
        ctx.reason = "CA is already initialized"
        return
    ctx.changed = True
    ctx.reason = "CA will be initialized"
    yield StepCaInitCommand(
        ca_name,
        dns_names,
        address,
        provisioner_name,
        password_file,
        config_path,
        deployment_type,
        user,
        group,
        step_bin,
    )


def _systemd_argument(value: str) -> str:
    """Run the ``step_ca._systemd_argument`` helper.

    Args:
        value (str): The ``value`` parameter.
    """
    escaped = value.replace("%", "%%").replace("$", "$$")
    escaped = (
        escaped.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _unit_content(
    user: str,
    step_ca_bin: str,
    config_path: str,
    password_file: str,
    data_dir: str,
    certs_dir: str,
    bind_capability: bool,
) -> str:
    """Run the ``step_ca._unit_content`` helper.

    Args:
        user (str): The ``user`` parameter.
        step_ca_bin (str): The ``step_ca_bin`` parameter.
        config_path (str): The ``config_path`` parameter.
        password_file (str): The ``password_file`` parameter.
        data_dir (str): The ``data_dir`` parameter.
        certs_dir (str): The ``certs_dir`` parameter.
        bind_capability (bool): The ``bind_capability`` parameter.
    """
    config = PurePosixPath(config_path)
    step_path = (
        config.parent.parent if config.parent.name == "config" else config.parent
    )
    step_path = str(step_path)
    lines = [
        "[Unit]",
        "Description=Smallstep Certificate Authority",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        f"User={user}",
        f"Environment={_systemd_argument(f'STEPPATH={step_path}')}",
        "ExecStart="
        + " ".join(
            _systemd_argument(arg)
            for arg in (step_ca_bin, config_path, "--password-file", password_file)
        ),
        "Restart=on-failure",
        "RestartSec=5",
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "ReadWritePaths="
        + " ".join(
            _systemd_argument(path) for path in dict.fromkeys((data_dir, certs_dir))
        ),
    ]
    if bind_capability:
        lines.append("AmbientCapabilities=CAP_NET_BIND_SERVICE")
    lines.extend(["", "[Install]", "WantedBy=multi-user.target", ""])
    return "\n".join(lines)


async def configure_service(
    ctx: OpContext,
    user: str = "step",
    service: str = "step-ca.service",
    unit_path: str = "/etc/systemd/system/step-ca.service",
    step_ca_bin: str = "/usr/local/bin/step-ca",
    config_path: str = "/etc/step-ca/config/ca.json",
    password_file: str = "/etc/step-ca/secrets/password.txt",
    data_dir: str = "/etc/step-ca/db",
    certs_dir: str = "/etc/step-ca/certs",
    running: bool = True,
    enabled: bool = True,
    bind_capability: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install the systemd unit, then reconcile daemon reload and service state.

    Args:
        ctx (OpContext): Execution context for the operation.
        user (str, optional): Unprivileged service account. Defaults to 'step'.
        service (str, optional): systemd unit name. Defaults to 'step-ca.service'.
        unit_path (str, optional): Unit installation path. Defaults to
            '/etc/systemd/system/step-ca.service'.
        step_ca_bin (str, optional): CA executable path. Defaults to
            '/usr/local/bin/step-ca'.
        config_path (str, optional): CA configuration path. Defaults to
            '/etc/step-ca/config/ca.json'.
        password_file (str, optional): CA password file. Defaults to
            '/etc/step-ca/secrets/password.txt'.
        data_dir (str, optional): Writable database directory. Defaults to
            '/etc/step-ca/db'.
        certs_dir (str, optional): Writable certificate directory. Defaults to
            '/etc/step-ca/certs'.
        running (bool, optional): Whether the service should run. Defaults to True.
        enabled (bool, optional): Whether the service should start at boot. Defaults
            to True.
        bind_capability (bool, optional): Grant CAP_NET_BIND_SERVICE for a
            privileged listen port. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated unit installation and service management commands.

    Descriptor types yielded on changes: ``StepServiceCommand``, ``StepUnitInstallCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_StepService``, ``_StepUnit``.
        Early-return gates skip yielding when ``not unit_changed and (not service_changed)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``StepServiceCommand`` then ``StepUnitInstallCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """
    content = _unit_content(
        user,
        step_ca_bin,
        config_path,
        password_file,
        data_dir,
        certs_dir,
        bind_capability,
    )
    unit_changed = await ctx.facts.get(_StepUnit, path=unit_path) != content
    active, boot_enabled = await ctx.facts.get(_StepService, service=service)
    service_changed = active != running or boot_enabled != enabled
    if not unit_changed and not service_changed:
        ctx.reason = f"{service} and its unit are already configured"
        return
    ctx.changed = True
    ctx.reason = f"{service} configuration will be reconciled"
    if unit_changed:
        yield StepUnitInstallCommand(unit_path, content)
    yield StepServiceCommand(
        service, running, enabled, unit_changed, unit_changed and running
    )


async def ensure_provisioner(
    ctx: OpContext,
    provisioner_name: str,
    provisioner_type: str = "ACME",
    ca_config: str = "/etc/step-ca/config/ca.json",
    ca_url: str = "https://localhost:9000",
    create: bool = False,
    force_cn: bool = False,
    require_eab: bool = False,
    challenge: str = "",
    client_id: str = "",
    configuration_endpoint: str = "",
    admins: tuple[str, ...] = (),
    domains: tuple[str, ...] = (),
    groups: tuple[str, ...] = (),
    x5c_roots: str = "",
    password_file: str = "",
    admin_cert: str = "",
    admin_key: str = "",
    admin_password_file: str = "",
    step_bin: str = "/usr/local/bin/step",
    root_cert: str = "",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add an ACME, JWK, OIDC, SCEP or X5C provisioner when its name is absent.

    Args:
        ctx (OpContext): Execution context for the operation.
        provisioner_name (str): Provisioner name to ensure.
        provisioner_type (str, optional): ACME, JWK, OIDC, SCEP or X5C. Defaults to
            'ACME'.
        ca_config (str, optional): CA configuration path. Defaults to
            '/etc/step-ca/config/ca.json'.
        ca_url (str, optional): CA URL passed to the CLI. Defaults to
            'https://localhost:9000'.
        create (bool, optional): Create a new JWK provisioner. Defaults to False.
        force_cn (bool, optional): Require the requested common name. Defaults to
            False.
        require_eab (bool, optional): Require ACME external account binding.
            Defaults to False.
        challenge (str, optional): ACME challenge method. SCEP inline challenge
            secrets are rejected because they would appear in plans and logs. Defaults
            to ''.
        client_id (str, optional): OIDC client ID. Defaults to ''.
        configuration_endpoint (str, optional): OIDC discovery endpoint. Defaults to
            ''.
        admins (tuple[str, ...], optional): OIDC administrator subjects. Defaults to
            ().
        domains (tuple[str, ...], optional): OIDC domain subjects. Defaults to ().
        groups (tuple[str, ...], optional): OIDC group subjects. Defaults to ().
        x5c_roots (str, optional): X5C root certificate path. Defaults to ''.
        password_file (str, optional): Existing JWK encryption password file;
            required with ``create=True``. Defaults to ''.
        admin_cert (str, optional): Administrative certificate path. Defaults to ''.
        admin_key (str, optional): Administrative key path. Defaults to ''.
        admin_password_file (str, optional): Administrative password file. Defaults
            to ''.
        step_bin (str, optional): CLI executable the elevated shell runs. Defaults
            to "/usr/local/bin/step"; named by path for the same reason ``initialize_ca`` names
            it. Defaults to '/usr/local/bin/step'.
        root_cert (str, optional): Root certificate passed as ``--root``; when empty,
            derived as ``<step_path>/certs/root_ca.crt`` from ``ca_config``. Defaults to ''.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated provisioner creation command.

    Descriptor types yielded on changes: ``StepProvisionerAddCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`StepCaConfig`][reemote.modules.step_ca.step_ca.StepCaConfig].
        Early-return gates skip yielding when ``existing.get('name') == provisioner_name`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``StepProvisionerAddCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Existing names are never overwritten. OIDC client secrets are deliberately
    # unsupported: passing them in argv would expose them in plans and logs.
    #
    # The taxonomy separates the two failure sources: ``ValueError`` means the
    # caller passed something unusable, ``OperationError`` means the *host* is not
    # in a shape this operation can act on -- an uninitialized CA, or a name
    # already taken by another type. Both are discovered from the ``StepCaConfig``
    # read, so a program catching only ``ValueError`` would previously mistake a
    # torn-down CA for a bad argument (the sweep's class 29 report did exactly
    # that), and a retry loop would repeat a failure no argument can fix.
    kind = provisioner_type.upper()
    if kind not in ("ACME", "JWK", "OIDC", "SCEP", "X5C"):
        raise ValueError("provisioner_type must be ACME, JWK, OIDC, SCEP or X5C")
    if not provisioner_name.strip():
        raise ValueError("provisioner_name must not be empty")
    if kind == "JWK" and not create:
        raise ValueError("JWK provisioner creation requires create=True")
    config = await ctx.facts.get(StepCaConfig, config_path=ca_config)
    if config is None:
        raise OperationError(
            "CA must be initialized before adding a provisioner: "
            f"no configuration readable at {ca_config!r}"
        )
    authority = config.get("authority")
    existing_provisioners = (
        authority.get("provisioners", [])
        if isinstance(authority, dict)
        else config.get("provisioners", [])
    )
    for existing in existing_provisioners:
        if existing.get("name") == provisioner_name:
            if str(existing.get("type", "")).upper() != kind:
                raise OperationError(
                    f"provisioner {provisioner_name!r} already exists with a different type"
                )
            ctx.reason = f"provisioner {provisioner_name} already exists"
            return
    if kind == "JWK" and (not create or not password_file.strip()):
        raise ValueError(
            "JWK provisioner creation requires create=True and password_file"
        )
    if kind == "OIDC" and (not client_id.strip() or not configuration_endpoint.strip()):
        raise ValueError("OIDC requires client_id and configuration_endpoint")
    if kind == "X5C" and not x5c_roots.strip():
        raise ValueError("X5C requires x5c_roots")
    if kind == "SCEP" and challenge:
        raise ValueError("SCEP challenge secrets cannot be passed in command arguments")
    if (
        kind == "ACME"
        and challenge
        and challenge not in ("http-01", "dns-01", "tls-alpn-01", "device-attest-01")
    ):
        raise ValueError(
            "ACME challenge must be http-01, dns-01, tls-alpn-01 or device-attest-01"
        )
    ctx.changed = True
    ctx.reason = f"provisioner {provisioner_name} will be added"
    if not root_cert:
        root_cert = str(
            PurePosixPath(ca_config).parent.parent / "certs" / "root_ca.crt"
        )
    yield StepProvisionerAddCommand(
        provisioner_name,
        kind,
        ca_config,
        ca_url,
        create,
        force_cn,
        require_eab,
        challenge,
        client_id,
        configuration_endpoint,
        admins,
        domains,
        groups,
        x5c_roots,
        password_file,
        admin_cert,
        admin_key,
        admin_password_file,
        step_bin,
        root_cert,
    )


__all__ = [
    "StepCaCertInfo",
    "StepCaCertMetadata",
    "StepCaConfig",
    "StepCaInitCommand",
    "StepCaInitialized",
    "StepCaVersion",
    "StepCliVersion",
    "StepDirectoryCommand",
    "StepGroupAddCommand",
    "StepInstallBinariesCommand",
    "StepPasswordModeCommand",
    "StepProvisionerAddCommand",
    "StepServiceCommand",
    "StepUnitInstallCommand",
    "StepUserAddCommand",
    "StepUserModifyCommand",
    "configure_service",
    "ensure_directories",
    "ensure_provisioner",
    "ensure_user",
    "initialize_ca",
    "install_binaries",
]
