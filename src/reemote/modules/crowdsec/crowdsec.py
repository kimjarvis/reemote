# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# CrowdSec inventory and management through ``cscli``. CLI grammar and JSON shapes were
# checked against CrowdSec's Go source: version is plain text, decisions JSON is an
# array of alerts with nested decisions, machines use ``machineId`` and bouncers use
# ``name``. Facts preserve raw row fields.

import hashlib
import io
import json
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import IO, Any

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host

_MARKER = "#reemote-crowdsec-acquis-config"


def _json(output: Iterable[str]) -> Any:
    """Decode one JSON document; unreadable output has an empty fallback.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    try:
        return json.loads("\n".join(output))
    except (json.JSONDecodeError, TypeError, RecursionError):
        return None


def _rows(data: Any, key: str | None = None) -> list[dict[str, Any]]:
    """Run the ``crowdsec._rows`` helper.

    Args:
        data (Any): The ``data`` parameter.
        key (str | None, optional): The ``key`` parameter. Defaults to None.
    """
    if isinstance(data, dict) and key is not None:
        data = data.get(key)
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _named_rows(data: Any, key: str | None = None) -> dict[str, dict[str, Any]]:
    """Run the ``crowdsec._named_rows`` helper.

    Args:
        data (Any): The ``data`` parameter.
        key (str | None, optional): The ``key`` parameter. Defaults to None.
    """
    result: dict[str, dict[str, Any]] = {}
    for row in _rows(data, key):
        name = row.get("name") or row.get("machineId") or row.get("machine_id")
        if isinstance(name, str) and name:
            result[name] = dict(row)
    return result


def _require_text(value: str, label: str) -> str:
    """Run the ``crowdsec._require_text`` helper.

    Args:
        value (str): The ``value`` parameter.
        label (str): The ``label`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty string without NUL")
    return value


def _flags(sudo: bool, su: bool, doas: bool) -> dict[str, bool]:
    """Run the ``crowdsec._flags`` helper.

    Args:
        sudo (bool): The ``sudo`` parameter.
        su (bool): The ``su`` parameter.
        doas (bool): The ``doas`` parameter.
    """
    return {"sudo": sudo, "su": su, "doas": doas}


def _spool_path(kind: str, identity: str) -> str:
    """Run the ``crowdsec._spool_path`` helper.

    Args:
        kind (str): The ``kind`` parameter.
        identity (str): The ``identity`` parameter.
    """
    digest = hashlib.sha1(identity.encode()).hexdigest()[:16]
    return f"/tmp/reemote-crowdsec-{kind}-{digest}/{kind}"


class _CrowdSecFact:
    """Shared seam-first, identity-aware transport for CrowdSec facts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``Any``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
        NotImplementedError: When called on the abstract base rather than a concrete
            subclass.
    """

    SEAM: str
    COMMAND: str

    @classmethod
    def command(cls) -> str:
        """Return the unelevated base command string for fixture metadata.

        """
        return cls.COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
        raise NotImplementedError

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Any:
        seam = f"elevated_{cls.SEAM}" if sudo or su or doas else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            return deepcopy(state)
        if sudo or su or doas:
            result = await host.run_shell_privileged_result(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, cls.COMMAND, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse([stdout])


class CrowdSecVersion(_CrowdSecFact):
    """The installed CrowdSec engine version, or None when unavailable.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli version
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Upstream ``cscli version`` prints ``version: <v>`` followed by build metadata, and has no JSON mode. The JSON fallback accepts a ``version`` key in a JSON object without making JSON the required transport.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_version`` state store, deep-copying simulated values before returning. ``parse``
          works by decoding JSON output with ``json.loads``, returning ``None`` when input is
          empty or unmatched.
    """

    # Unlike the proposal, upstream ``cscli version`` prints ``version: <v>``
    # followed by build metadata, and has no JSON mode. The JSON fallback accepts
    # proposal-shaped output without making JSON the required transport.
    SEAM = "crowdsec_version"
    COMMAND = "cscli version"

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        return await super().process(host, sudo=sudo, su=su, doas=doas) or None

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        text = "\n".join(output).strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("version"), str):
            return data["version"]
        match = re.search(r"^version:\s*(\S+)", text, re.MULTILINE | re.IGNORECASE)
        return match.group(1) if match else None


class CrowdSecDecisions(_CrowdSecFact):
    """Active decisions flattened from CrowdSec's alerts JSON response.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli decisions list -o json
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Upstream JSON is an array of alerts, not a flat decision array. Each alert's
          decisions are flattened while retaining the alert id for correlation.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_decisions`` state store, deep-copying simulated values before returning.
    """

    # Upstream JSON is an array of alerts, not a flat decision array. Each alert's
    # decisions are flattened while retaining the alert id for correlation.
    SEAM = "crowdsec_decisions"
    COMMAND = "cscli decisions list -o json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        data = _json(output)
        alerts = data if isinstance(data, list) else _rows(data, "alerts")
        result: list[dict[str, Any]] = []
        for alert in alerts:
            for decision in _rows(alert.get("decisions")):
                row = dict(decision)
                if "alert_id" not in row and alert.get("id") is not None:
                    row["alert_id"] = alert["id"]
                result.append(row)
        return result


class CrowdSecCollections(_CrowdSecFact):
    """Installed Hub collections keyed by collection name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli collections list -o json
    ```

    **Returns:**

    ``dict[str, dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_collections`` state store, deep-copying simulated values before returning.
    """

    SEAM = "crowdsec_collections"
    COMMAND = "cscli collections list -o json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, Any]]:
        return _named_rows(_json(output), "collections")


class CrowdSecBouncers(_CrowdSecFact):
    """Registered remediation components keyed by bouncer name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli bouncers list -o json
    ```

    **Returns:**

    ``dict[str, dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_bouncers`` state store, deep-copying simulated values before returning.
    """

    SEAM = "crowdsec_bouncers"
    COMMAND = "cscli bouncers list -o json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, Any]]:
        return _named_rows(_json(output), "bouncers")


class CrowdSecMachines(_CrowdSecFact):
    """Machines enrolled with the Local API, keyed by machine ID.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli machines list -o json
    ```

    **Returns:**

    ``dict[str, dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_machines`` state store, deep-copying simulated values before returning.
    """

    SEAM = "crowdsec_machines"
    COMMAND = "cscli machines list -o json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, Any]]:
        return _named_rows(_json(output), "machines")


class CrowdSecHubStatus(_CrowdSecFact):
    """Installed Hub items grouped by type, with local status and version.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    cscli hub list -o json
    ```

    **Returns:**

    ``dict[str, list[dict[str, Any]]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``crowdsec_hub_status`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``{}`` when input is empty or unmatched.
    """

    SEAM = "crowdsec_hub_status"
    COMMAND = "cscli hub list -o json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        data = _json(output)
        if not isinstance(data, dict):
            return {}
        return {str(key): _rows(value) for key, value in data.items()}


class CrowdSecAcquisConfigFile(_CrowdSecFact):
    """Raw acquisition configuration text, distinguishing absent from empty.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the acquisition configuration file to read. | `'/etc/crowdsec/acquis.yaml'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
        sh -c 'test -e <path> && { printf '"'"'#reemote-crowdsec-acquis-config
    '"'"'; cat -- <path>; }'
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses privileged result transport with explicit exit-127 handling. On
          ``SimulatedHost`` it reads the ``crowdsec_acquis_config_files`` state store, deep-copying simulated values before
          returning. ``parse`` works by returning ``None`` when input is empty or
          unmatched.
    """

    SEAM = "crowdsec_acquis_config_files"
    COMMAND = ""

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        text = "\n".join(output)
        marker = f"{_MARKER}\n"
        if text == _MARKER:
            return ""
        if not text.startswith(marker):
            return None
        return text[len(marker):]

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str = "/etc/crowdsec/acquis.yaml",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        state = getattr(host, "remote_files", None)
        if state is not None:
            content = state.get(path)
            if content is None:
                return None
            if isinstance(content, bytes):
                return content.decode()
            return str(content)
        quoted = shlex.quote(path)
        inner = f"test -e {quoted} && {{ printf '{_MARKER}\\n'; cat -- {quoted}; }}"
        command = f"sh -c {shlex.quote(inner)}"
        if sudo or su or doas:
            result = await host.run_shell_privileged_result(
                command, sudo=sudo, su=su, doas=doas
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, command, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(command)
        return cls.parse([stdout])


# --- Operations ---------------------------------------------------------------


@dataclass(frozen=True)
class CrowdSecDecisionCommand(Command):
    """Command descriptor for [`decision`][reemote.modules.crowdsec.crowdsec.decision].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``scope``, ``value``, ``duration``, ``reason``, ``decision_type``.
    """
    action: str
    scope: str
    value: str
    duration: str = "4h"
    reason: str = ""
    decision_type: str = "ban"

    def shell(self) -> str:
        parts = ["cscli", "decisions", "add" if self.action == "add" else "delete"]
        parts.extend((f"--{self.scope}", shlex.quote(self.value)))
        if self.action == "add":
            parts.extend(("--duration", shlex.quote(self.duration)))
            if self.reason:
                parts.extend(("--reason", shlex.quote(self.reason)))
        parts.extend(("--type", shlex.quote(self.decision_type)))
        return " ".join(parts)


@dataclass(frozen=True)
class CrowdSecBouncerCommand(Command):
    """Command descriptor for [`bouncer`][reemote.modules.crowdsec.crowdsec.bouncer].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``bouncer_name``, ``api_key_path``.
    """
    action: str
    bouncer_name: str
    api_key_path: str | None = None

    def shell(self) -> str:
        name = shlex.quote(self.bouncer_name)
        if self.action == "delete":
            return f"cscli bouncers delete {name}"
        if self.api_key_path is None:
            raise ValueError("api_key_path is required when adding a bouncer")
        spool_dir = shlex.quote(str(PurePosixPath(self.api_key_path).parent))
        inner = (
            f"cscli bouncers add {name} --key \"$(cat {shlex.quote(self.api_key_path)})\" "
            f"-o raw >/dev/null; rc=$?; rm -rf -- {spool_dir}; exit $rc"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class CrowdSecMachinePasswordCommand(TransferCommand):
    """Command descriptor for [`machine`][reemote.modules.crowdsec.crowdsec.machine].

    Dataclass fields: ``password``, ``dest``.
    """
    password: str = field(repr=False)
    dest: str

    def __str__(self) -> str:
        return f"scp machine password -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        quoted_dest = shlex.quote(self.dest)
        await host.run_shell(
            f"mkdir -p {parent} && chmod 0700 {parent} && "
            f"touch {quoted_dest} && chmod 0600 {quoted_dest}"
        )
        await host.upload_file(io.BytesIO(self.password.encode()), self.dest)
        await host.run_shell(f"chmod 0600 {quoted_dest}")


@dataclass(frozen=True)
class CrowdSecMachineAddCommand(Command):
    """Command descriptor for [`machine`][reemote.modules.crowdsec.crowdsec.machine].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``machine_name``, ``password_path``, ``credentials_path``, ``api_url``.
    """
    machine_name: str
    password_path: str
    credentials_path: str
    api_url: str | None = None

    def shell(self) -> str:
        parts = [
            "cscli", "machines", "add", shlex.quote(self.machine_name),
            "--password", f'"$(cat {shlex.quote(self.password_path)})"',
            "-f", shlex.quote(self.credentials_path),
        ]
        if self.api_url:
            parts.extend(("--url", shlex.quote(self.api_url)))
        spool_dir = shlex.quote(str(PurePosixPath(self.password_path).parent))
        inner = (
            f"{' '.join(parts)} >/dev/null; "
            f"rc=$?; rm -rf -- {spool_dir}; exit $rc"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class CrowdSecMachineCommand(Command):
    """Command descriptor for [`machine`][reemote.modules.crowdsec.crowdsec.machine].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``machine_name``.
    """
    machine_name: str

    def shell(self) -> str:
        return f"cscli machines delete {shlex.quote(self.machine_name)}"


@dataclass(frozen=True)
class CrowdSecCollectionCommand(Command):
    """Command descriptor for [`collections`][reemote.modules.crowdsec.crowdsec.collections], [`collection`][reemote.modules.crowdsec.crowdsec.collection].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``collection_name``.
    """
    action: str
    collection_name: str

    def shell(self) -> str:
        verb = "install" if self.action == "install" else "remove"
        return f"cscli collections {verb} {shlex.quote(self.collection_name)}"


@dataclass(frozen=True)
class CrowdSecHubCommand(Command):
    """Command descriptor for [`collections`][reemote.modules.crowdsec.crowdsec.collections], [`collection`][reemote.modules.crowdsec.crowdsec.collection], [`hub_upgrade`][reemote.modules.crowdsec.crowdsec.hub_upgrade].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``.
    """
    action: str

    def shell(self) -> str:
        return f"cscli hub {self.action}"


@dataclass(frozen=True)
class CrowdSecAcquisUploadCommand(TransferCommand):
    """Command descriptor for [`acquis_config`][reemote.modules.crowdsec.crowdsec.acquis_config].

    Dataclass fields: ``content``, ``dest``.
    """
    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp acquisition config -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class CrowdSecAcquisInstallCommand(Command):
    """Command descriptor for [`acquis_config`][reemote.modules.crowdsec.crowdsec.acquis_config].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``path``, ``mode``, ``reload``.
    """
    spool: str
    path: str
    mode: str = "0644"
    reload: bool = True

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.path)
        parent = shlex.quote(str(PurePosixPath(self.path).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = f"mkdir -p {parent} && cp {spool} {dest} && chmod {self.mode} {dest}"
        inner += f" && rm -rf {spool_dir}"
        if self.reload:
            inner += " && systemctl reload crowdsec"
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class _KeyUploadCommand(TransferCommand):
    """Command descriptor for [`bouncer`][reemote.modules.crowdsec.crowdsec.bouncer].

    Dataclass fields: ``content``, ``dest``.
    """
    content: str = field(repr=False)
    dest: str

    def __str__(self) -> str:
        return f"scp bouncer API key -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        quoted_dest = shlex.quote(self.dest)
        await host.run_shell(
            f"mkdir -p {parent} && chmod 0700 {parent} && "
            f"touch {quoted_dest} && chmod 0600 {quoted_dest}"
        )
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)
        await host.run_shell(f"chmod 0600 {quoted_dest}")


def _content(source: IO[Any]) -> str:
    """Run the ``crowdsec._content`` helper.

    Args:
        source (IO[Any]): The ``source`` parameter.

    Raises:
        TypeError: When an argument has an unsupported type.
    """
    if not hasattr(source, "read") or not hasattr(source, "seek"):
        raise TypeError("content must be a seekable IO-like object, not a path")
    source.seek(0)
    value = source.read()
    source.seek(0)
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if not isinstance(value, str):
        raise TypeError("content must decode to text")
    return value


async def decision(
    ctx: OpContext,
    ip: str | None = None,
    range: str | None = None,
    duration: str = "4h",
    reason: str | None = None,
    decision_type: str = "ban",
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a CrowdSec decision for one IP address or CIDR range.

    Args:
        ctx (OpContext): Execution context for the operation.
        ip (str | None, optional): IP address to manage. Defaults to None.
        range (str | None, optional): CIDR range to manage. Defaults to None.
        duration (str, optional): Duration when adding. Defaults to '4h'.
        reason (str | None, optional): Scenario/reason label. Defaults to None.
        decision_type (str, optional): Decision type, such as ban. Defaults to
            'ban'.
        present (bool, optional): Whether the decision should exist. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated decision command, only when presence differs.

    Descriptor types yielded on changes: ``CrowdSecDecisionCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecDecisions`][reemote.modules.crowdsec.crowdsec.CrowdSecDecisions].
        Early-return gates skip yielding when ``exists == present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``CrowdSecDecisionCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's flat decision parser is corrected to upstream's nested alert
    # shape. Exactly one target is required; user values are always shell-quoted.
    if bool(ip) == bool(range):
        raise ValueError("exactly one of ip or range must be provided")
    scope = "ip" if ip else "range"
    value = _require_text(ip or range or "", "decision target")
    _require_text(duration, "duration")
    _require_text(decision_type, "decision_type")
    if reason is not None:
        _require_text(reason, "reason")
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    decisions = await ctx.facts.get(CrowdSecDecisions, **flags)
    exists = any(
        row.get("value") == value
        and str(row.get("scope", "")).lower() == scope
        and str(row.get("type", "ban")).lower() == decision_type.lower()
        for row in decisions
    )
    if exists == present:
        ctx.reason = f"decision for {scope}:{value} already {'present' if present else 'absent'}"
        return
    ctx.changed = True
    action = "add" if present else "delete"
    ctx.reason = f"{action} decision for {scope}:{value}"
    yield CrowdSecDecisionCommand(action, scope, value, duration, reason or "", decision_type)


async def bouncer(
    ctx: OpContext,
    bouncer_name: str,
    present: bool = True,
    api_key: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a CrowdSec bouncer registration exists or is removed.

    Args:
        ctx (OpContext): Execution context for the operation.
        bouncer_name (str): Bouncer registration name.
        present (bool, optional): Whether the bouncer should exist. Defaults to
            True.
        api_key (str | None, optional): Existing API key to register; required for
            creation. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated bouncer command, or a private key spool and command.

    Descriptor types yielded on changes: ``_KeyUploadCommand``, ``CrowdSecBouncerCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecBouncers`][reemote.modules.crowdsec.crowdsec.CrowdSecBouncers].
        Early-return gates skip yielding when ``exists == present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``_KeyUploadCommand`` then ``CrowdSecBouncerCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # ``name`` is deliberately spelled ``bouncer_name`` because op() reserves
    # ``name=``. Creation requires a caller-supplied key: cscli's generated key is
    # printed only once, and reemote's apply path does not expose command stdout.
    _require_text(bouncer_name, "bouncer_name")
    if api_key is not None:
        _require_text(api_key, "api_key")
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    bouncers = await ctx.facts.get(CrowdSecBouncers, **flags)
    exists = bouncer_name in bouncers
    if exists == present:
        ctx.reason = f"bouncer {bouncer_name} already {'present' if present else 'absent'}"
        return
    if present and api_key is None:
        raise ValueError("api_key is required when creating a bouncer")
    ctx.changed = True
    action = "add" if present else "delete"
    ctx.reason = f"{action} bouncer {bouncer_name}"
    key_path = _spool_path("bouncer-key", bouncer_name)
    if present:
        yield _KeyUploadCommand(api_key or "", key_path)
        yield CrowdSecBouncerCommand("add", bouncer_name, key_path)
    else:
        yield CrowdSecBouncerCommand(action, bouncer_name)


async def machine(
    ctx: OpContext,
    machine_name: str,
    password: str | None = None,
    present: bool = True,
    credentials_path: str = "/etc/crowdsec/local_api_credentials.yaml",
    api_url: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a machine is enrolled with the CrowdSec Local API.

    Args:
        ctx (OpContext): Execution context for the operation.
        machine_name (str): Machine ID to register.
        password (str | None, optional): Password for a new registration. Defaults
            to None.
        present (bool, optional): Whether the machine should exist. Defaults to
            True.
        credentials_path (str, optional): Generated credentials file. Defaults to
            '/etc/crowdsec/local_api_credentials.yaml'.
        api_url (str | None, optional): LAPI URL written to credentials. Defaults to
            None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated deletion command, or a private password spool and registration command.

    Descriptor types yielded on changes: ``CrowdSecMachinePasswordCommand``, ``CrowdSecMachineAddCommand``, ``CrowdSecMachineCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecMachines`][reemote.modules.crowdsec.crowdsec.CrowdSecMachines].
        Early-return gates skip yielding when ``exists == present`` or ``not present`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``CrowdSecMachinePasswordCommand`` then ``CrowdSecMachineAddCommand`` then ``CrowdSecMachineCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # The proposal's --password <secret> would put the secret in plan text and logs.
    # It is uploaded to a private spool and read only at command execution. The
    # generated credentials are never printed by the operation.
    _require_text(machine_name, "machine_name")
    _require_text(credentials_path, "credentials_path")
    if api_url is not None:
        _require_text(api_url, "api_url")
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    machines = await ctx.facts.get(CrowdSecMachines, **flags)
    exists = machine_name in machines
    if exists == present:
        ctx.reason = f"machine {machine_name} already {'present' if present else 'absent'}"
        return
    ctx.changed = True
    if not present:
        ctx.reason = f"delete machine {machine_name}"
        yield CrowdSecMachineCommand(machine_name)
        return
    _require_text(password or "", "password")
    spool = _spool_path("machine-password", f"{machine_name}\0{credentials_path}")
    ctx.reason = f"register machine {machine_name}"
    yield CrowdSecMachinePasswordCommand(password or "", spool)
    yield CrowdSecMachineAddCommand(machine_name, spool, credentials_path, api_url)


async def collections(
    ctx: OpContext,
    names: str | tuple[str, ...] = (),
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reconcile the complete set of installed CrowdSec collections.

    Args:
        ctx (OpContext): Execution context for the operation.
        names (str | tuple[str, ...], optional): Desired collection names. Defaults
            to ().
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A Hub update followed by missing installs and extra removals.

    Descriptor types yielded on changes: ``CrowdSecHubCommand``, ``CrowdSecCollectionCommand``.

    Raises:
        TypeError: When an argument has an unsupported type.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecCollections`][reemote.modules.crowdsec.crowdsec.CrowdSecCollections].
        Early-return gates skip yielding when ``not missing and (not extra)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``collection set already matches desired state``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``CrowdSecHubCommand`` then ``CrowdSecCollectionCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # An exact-set reconciliation extends the proposal's plural collections API.
    # Hub refresh is emitted only when at least one collection delta exists.
    desired = (names,) if isinstance(names, str) else tuple(names)
    if any(not isinstance(name, str) for name in desired):
        raise TypeError("names must contain strings")
    for name in desired:
        _require_text(name, "collection name")
    desired_set = set(desired)
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    installed = await ctx.facts.get(CrowdSecCollections, **flags)
    missing = sorted(desired_set - set(installed))
    extra = sorted(set(installed) - desired_set)
    if not missing and not extra:
        ctx.reason = "collection set already matches desired state"
        return
    ctx.changed = True
    ctx.reason = "; ".join(
        [f"install {name}" for name in missing]
        + [f"remove {name}" for name in extra]
    )
    yield CrowdSecHubCommand("update")
    for name in missing:
        yield CrowdSecCollectionCommand("install", name)
    for name in extra:
        yield CrowdSecCollectionCommand("remove", name)


async def collection(
    ctx: OpContext,
    collection_name: str,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure one CrowdSec collection is installed or removed.

    Args:
        ctx (OpContext): Execution context for the operation.
        collection_name (str): Fully qualified collection name.
        present (bool, optional): Whether the collection should exist. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Hub update and collection command when needed.

    Descriptor types yielded on changes: ``CrowdSecHubCommand``, ``CrowdSecCollectionCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecCollections`][reemote.modules.crowdsec.crowdsec.CrowdSecCollections].
        Early-return gates skip yielding when ``(collection_name in installed) == present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``CrowdSecHubCommand`` then ``CrowdSecCollectionCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Singular companion to collections(); unlike exact-set reconciliation this
    # direction leaves every unrelated collection untouched.
    _require_text(collection_name, "collection_name")
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    installed = await ctx.facts.get(CrowdSecCollections, **flags)
    if (collection_name in installed) == present:
        ctx.reason = f"collection {collection_name} already {'present' if present else 'absent'}"
        return
    ctx.changed = True
    action = "install" if present else "remove"
    ctx.reason = f"{action} collection {collection_name}"
    yield CrowdSecHubCommand("update")
    yield CrowdSecCollectionCommand(action, collection_name)


async def hub_upgrade(ctx: OpContext, **kwargs: Any) -> AsyncGenerator[Command]:
    """Refresh the Hub and upgrade installed items when updates are available.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A Hub refresh followed by an upgrade when an item is outdated.

    Descriptor types yielded on changes: ``CrowdSecHubCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecHubStatus`][reemote.modules.crowdsec.crowdsec.CrowdSecHubStatus].
        Early-return gates skip yielding when ``not outdated`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``refresh Hub index; all installed Hub items are current``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``CrowdSecHubCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The Hub index must be refreshed before upgrades can discover newly published
    # items. The refresh always runs; the pre-refresh fact keeps the upgrade itself
    # gated and avoids an unnecessary second mutation when everything is current.
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    status = await ctx.facts.get(CrowdSecHubStatus, **flags)
    outdated = [
        row.get("name", "")
        for rows in status.values()
        for row in rows
        if str(row.get("status", "")).lower() == "outdated"
    ]
    ctx.changed = True
    yield CrowdSecHubCommand("update")
    if not outdated:
        ctx.reason = "refresh Hub index; all installed Hub items are current"
        return
    ctx.reason = f"refresh Hub index and upgrade outdated Hub items: {', '.join(sorted(outdated))}"
    yield CrowdSecHubCommand("upgrade")


async def acquis_config(
    ctx: OpContext,
    content: IO[Any],
    path: str = "/etc/crowdsec/acquis.yaml",
    mode: str = "0644",
    reload: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install acquisition YAML from a control-side IO stream and optionally reload
      CrowdSec.

    Args:
        ctx (OpContext): Execution context for the operation.
        content (IO[Any]): Seekable text or binary stream containing the complete
            YAML.
        path (str, optional): Destination path. Defaults to
            '/etc/crowdsec/acquis.yaml'.
        mode (str, optional): Octal destination mode. Defaults to '0644'.
        reload (bool, optional): Reload crowdsec after a change. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    An unprivileged spool upload followed by an elevated install and optional reload.

    Descriptor types yielded on changes: ``CrowdSecAcquisUploadCommand``, ``CrowdSecAcquisInstallCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CrowdSecAcquisConfigFile`][reemote.modules.crowdsec.crowdsec.CrowdSecAcquisConfigFile].
        Early-return gates skip yielding when ``current == rendered`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``CrowdSecAcquisUploadCommand`` then ``CrowdSecAcquisInstallCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # files.template was removed from reemote: callers pre-render any Jinja/YAML
    # control-side and pass the resulting IO stream. This operation owns only the
    # content write and reload, using the house spool-and-install family.
    _require_text(path, "path")
    if not re.fullmatch(r"0?[0-7]{3}", mode):
        raise ValueError("mode must be a three- or four-digit octal string")
    rendered = _content(content)
    flags = _flags(ctx.sudo, ctx.su, ctx.doas)
    current = await ctx.facts.get(CrowdSecAcquisConfigFile, path, **flags)
    if current == rendered:
        ctx.reason = f"{path} already matches desired content"
        return
    ctx.changed = True
    ctx.reason = f"install acquisition config at {path}"
    spool = _spool_path("acquis-config", path)
    yield CrowdSecAcquisUploadCommand(rendered, spool)
    yield CrowdSecAcquisInstallCommand(spool, path, mode, reload)


__all__ = [
    "CrowdSecAcquisConfigFile",
    "CrowdSecAcquisInstallCommand",
    "CrowdSecAcquisUploadCommand",
    "CrowdSecBouncerCommand",
    "CrowdSecBouncers",
    "CrowdSecCollectionCommand",
    "CrowdSecCollections",
    "CrowdSecDecisionCommand",
    "CrowdSecDecisions",
    "CrowdSecHubCommand",
    "CrowdSecHubStatus",
    "CrowdSecMachineAddCommand",
    "CrowdSecMachineCommand",
    "CrowdSecMachinePasswordCommand",
    "CrowdSecMachines",
    "CrowdSecVersion",
    "acquis_config",
    "bouncer",
    "collection",
    "collections",
    "decision",
    "hub_upgrade",
    "machine",
]
