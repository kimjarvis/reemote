# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Classic LXC management through the liblxc command-line tools. The four facts and five
# operations use reemote's async-generator/descriptor model and hashable request
# arguments.

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandError, CommandNotFoundError, Host

_CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_CONFIG_KEY = re.compile(r"^lxc\.[A-Za-z0-9_.-]+$")
_RAISES = "CommandNotFoundError, HostConnectionError, PrivilegeError"


def _validate_container_name(container_name: str) -> None:
    """Run the ``lxc._validate_container_name`` helper.

    Args:
        container_name (str): The ``container_name`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not _CONTAINER_NAME.fullmatch(container_name):
        raise ValueError(f"invalid LXC container name {container_name!r}")


def _config_pairs(config: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Run the ``lxc._config_pairs`` helper.

    Args:
        config (tuple[str, ...]): The ``config`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    pairs = []
    for entry in config:
        key, separator, value = entry.partition("=")
        if not separator or not _CONFIG_KEY.fullmatch(key):
            raise ValueError(f"invalid LXC config entry {entry!r}: expected lxc.<key>=<value>")
        pairs.append((key, value))
    return tuple(pairs)


def _parse_config(content: str | None) -> dict[str, str]:
    """Run the ``lxc._parse_config`` helper.

    Args:
        content (str | None): The ``content`` parameter.
    """
    options: dict[str, str] = {}
    for line in (content or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        if separator and key.strip():
            options[key.strip()] = value.strip()
    return options


def _transform_config(
    content: str | None, pairs: tuple[tuple[str, str], ...], present: bool
) -> str:
    """Reconcile whole ``key = value`` lines, preserving every other line.

    Args:
        content (str | None): The ``content`` parameter.
        pairs (tuple[tuple[str, str], ...]): The ``pairs`` parameter.
        present (bool): The ``present`` parameter.
    """
    requested = dict(pairs)
    managed = set(requested)
    output: list[str] = []
    seen: set[str] = set()
    for line in (content or "").splitlines():
        stripped = line.strip()
        key, separator, _ = stripped.partition("=")
        key = key.strip()
        if separator and key in managed:
            if key in seen:
                continue
            seen.add(key)
            if present:
                output.append(f"{key} = {requested[key]}")
        else:
            output.append(line)
    if present:
        for key, value in requested.items():
            if key not in seen:
                output.append(f"{key} = {value}")
    if not output:
        return ""
    text = "\n".join(output)
    if not content or content.endswith("\n"):
        text += "\n"
    return text


def _config_spool_path(dest: str) -> str:
    """Run the ``lxc._config_spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-lxc-config-{digest}/config"


# Merge spool (first file: requested ``key = value`` lines) into dest (second
# file) with the same key-reconciliation rules as ``_transform_config``: replace
# the first managed key in place, drop later duplicates, preserve every other
# line, and append missing keys at the end. Runs on the host *after* ``lxc-create``
# has written its template config, because operation generators materialize
# every command before ``send_command`` executes the first one.
_CONFIG_MERGE_AWK = r"""FILENAME == ARGV[1] {
    line = $0
    sub(/^[[:space:]]*/, "", line)
    eq = index(line, "=")
    if (eq) {
        key = substr(line, 1, eq - 1)
        sub(/[[:space:]]*$/, "", key)
        if (!(key in wanted)) { order[++count] = key }
        wanted[key] = $0
    }
    next
}
{
    line = $0
    sub(/^[[:space:]]*/, "", line)
    eq = index(line, "=")
    if (eq) {
        key = substr(line, 1, eq - 1)
        sub(/[[:space:]]*$/, "", key)
        if (key in wanted) {
            if (!(key in seen)) { print wanted[key]; seen[key] = 1 }
            next
        }
    }
    print
}
END {
    for (i = 1; i <= count; i++) {
        key = order[i]
        if (!(key in seen)) { print wanted[key]; seen[key] = 1 }
    }
}"""


async def _fact_shell(
    cls: type,
    host: Host,
    shell: str,
    sudo: bool,
    su: bool,
    doas: bool,
) -> str:
    """Run the ``lxc._fact_shell`` helper.

    Args:
        host (Host): The ``host`` parameter.
        shell (str): The ``shell`` parameter.
        sudo (bool): The ``sudo`` parameter.
        su (bool): The ``su`` parameter.
        doas (bool): The ``doas`` parameter.
    """
    if sudo or su or doas:
        return await host.run_shell_privileged(shell, sudo=sudo, su=su, doas=doas)
    return await host.run_shell(shell)


def _fact_seam(host: Host, name: str, sudo: bool, su: bool, doas: bool) -> Any:
    """Run the ``lxc._fact_seam`` helper.

    Args:
        host (Host): The ``host`` parameter.
        name (str): The ``name`` parameter.
        sudo (bool): The ``sudo`` parameter.
        su (bool): The ``su`` parameter.
        doas (bool): The ``doas`` parameter.
    """
    seam = f"elevated_{name}" if sudo or su or doas else name
    return getattr(host, seam, None)


def _tools_missing_at_plan_time(ctx: OpContext, exc: CommandError) -> bool:
    """True when a planning read failed only because the LXC tools are absent.

    A deploy that installs LXC before calling [`lxc.container`][reemote.modules.lxc.lxc.container] has not run its install yet
      during a ``dry=True`` preview, so ``lxc-ls`` or ``lxc-config`` is not on the host yet. A bare
      missing binary exits 127 (``CommandNotFoundError``); ``sudo`` exits 1 with ``command not found`` on stderr. Any
      other failure is unrelated to a pending install and re-raises.

    Args:
        ctx (OpContext): Execution context for the operation.
        exc (CommandError): The ``exc`` parameter.
    """
    if not ctx.planning:
        return False
    if isinstance(exc, CommandNotFoundError):
        return True
    return "command not found" in exc.stderr.lower()


# --- Facts -------------------------------------------------------------------


class LxcContainer(TypedDict):
    """One row from the classic LXC container listing.

    Returned by [`LxcContainers`][reemote.modules.lxc.lxc.LxcContainers].

    Attributes:
        state (str): The container state, such as ``RUNNING`` or ``STOPPED``.
        ipv4 (str): The IPv4 address, or ``-`` when none is assigned.
        autostart (str): The autostart flag, ``0`` or ``1``.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    state: str
    ipv4: str
    autostart: str


class LxcContainers:
    """All defined classic LXC containers.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    lxc-ls -f -F NAME,STATE,IPV4,AUTOSTART -1
    ```

    **Returns:**

    ``dict[str, LxcContainer]``

    ::: reemote.modules.lxc.lxc.LxcContainer
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        ``--line-break`` is not a supported liblxc option; ``-1`` is the
          verified one-column-per-line spelling on LXC 6.0.4.

        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``deepcopy`` results so callers never mutate simulated state.
    """

    # The proposal's ``--line-break`` is not a supported liblxc option; ``-1``
    # is the verified one-column-per-line spelling on LXC 6.0.4.
    COMMAND = "lxc-ls -f -F NAME,STATE,IPV4,AUTOSTART -1"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, LxcContainer]:
        containers: dict[str, LxcContainer] = {}
        for line in output:
            fields = line.split()
            if len(fields) < 4 or fields[0] == "NAME":
                continue
            name, state, ipv4, autostart = fields[:4]
            containers[name] = {
                "state": state,
                "ipv4": ipv4,
                "autostart": autostart,
            }
        return containers

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, LxcContainer]:
        state = _fact_seam(host, "lxc_containers", sudo, su, doas)
        if state is not None:
            return deepcopy(state)
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout.splitlines())


class LxcContainerInfo:
    """Detailed runtime and network information about one classic LXC container.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `container_name` | `str` | Name of the classic LXC container to query. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    lxc-info -n <container_name>
    ```

    **Returns:**

    `dict[str, ```str```]` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``deepcopy`` results so callers never mutate simulated state.
    """

    @classmethod
    def command(cls, container_name: str) -> str:
        _validate_container_name(container_name)
        return f"lxc-info -n {shlex.quote(container_name)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str] | None:
        info: dict[str, str] = {}
        for line in output:
            key, separator, value = line.partition(":")
            if separator and key.strip():
                info[key.strip().lower().replace(" ", "_")] = value.strip()
        return info or None

    @classmethod
    async def process(
        cls,
        host: Host,
        container_name: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, str] | None:
        state = _fact_seam(host, "lxc_container_info", sudo, su, doas)
        if state is not None:
            return deepcopy(state.get(container_name))
        stdout = await _fact_shell(
            cls, host, cls.command(container_name), sudo, su, doas
        )
        return cls.parse(stdout.splitlines())


class LxcTemplates:
    """Locally installed classic LXC creation templates.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    ls -1 /usr/share/lxc/templates 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by sorting
          results.
    """

    COMMAND = "ls -1 /usr/share/lxc/templates 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        return sorted({line.strip() for line in output if line.strip()})

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[str]:
        state = _fact_seam(host, "lxc_templates", sudo, su, doas)
        if state is not None:
            return list(state)
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout.splitlines())


class LxcConfigPath:
    """The host's configured classic LXC container directory.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    lxc-config lxc.lxcpath
    ```

    **Returns:**

    ``str``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    COMMAND = "lxc-config lxc.lxcpath"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        lines = [line.strip() for line in output if line.strip()]
        return lines[-1] if lines else "/var/lib/lxc"

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str:
        state = _fact_seam(host, "lxc_config_path", sudo, su, doas)
        if state is not None:
            return str(state)
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout.splitlines())


def _config_file_command(container_name: str, lxc_path: str) -> str:
    """Run the ``lxc._config_file_command`` helper.

    Args:
        container_name (str): The ``container_name`` parameter.
        lxc_path (str): The ``lxc_path`` parameter.
    """
    _validate_container_name(container_name)
    base = lxc_path or "/var/lib/lxc"
    dest = shlex.quote(str(PurePosixPath(base) / container_name / "config"))
    # The read-back is carried by an explicit ``sh -c`` composite (the
    # FileContents idiom). ``sudo`` and ``doas`` exec their command directly
    # rather than through a shell, so a bare ``test -e ... && { ...; }`` would
    # elevate only the leading ``test`` and run the ``cat`` -- the entire point
    # of reading a ``0770`` root-owned container directory -- as the login user.
    # The trailing ``|| true`` keeps the compound exit-zero, so the elevated
    # tier reports a missing config as absence instead of raising
    # ``CommandError``, and the ``printf`` format is double-quoted to keep the
    # wrapped composite free of nested single-quote escaping.
    inner = (
        f'test -e {dest} && {{ printf "#reemote-lxc-config\\n"; '
        f'cat -- {dest}; }} || true'
    )
    return f"sh -c {shlex.quote(inner)}"


class LxcConfig:
    """The ``lxc.*`` configuration options of one classic LXC container.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `container_name` | `str` | Name of the classic LXC container to query. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'p=$(lxc-config lxc.lxcpath 2>/dev/null) || p=; p=${p:-/var/lib/lxc}; f="$p/<container_name>/config"; if test -f "$f"; then cat -- "$f" || true; fi'
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        ``lxc-info -c`` accepts only literal key names (liblxc get_config_item has no glob
          expansion), so ``-c 'lxc.*'`` exited 0 with empty stdout and an ``lxc.* invalid`` stderr
          warning on both liblxc 5.0.3 and 6.0.6. Read the container's config file
          instead, resolving lxc.lxcpath dynamically so a custom lxc.lxcpath is
          honoured, and self-wrap in ``sh -c`` so sudo/doas elevate the ``cat`` rather
          than only the leading ``lxc-config``.

        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``deepcopy`` results so callers never mutate simulated state.
    """

    # ``lxc-info -c`` accepts only literal key names (liblxc get_config_item has
    # no glob expansion), so ``-c 'lxc.*'`` exited 0 with empty stdout and an
    # ``lxc.* invalid`` stderr warning on both liblxc 5.0.3 and 6.0.6. Read the
    # container's config file instead, resolving lxc.lxcpath dynamically so a
    # custom lxc.lxcpath is honoured, and self-wrap in ``sh -c`` so sudo/doas
    # elevate the ``cat`` rather than only the leading ``lxc-config``.
    @classmethod
    def command(cls, container_name: str) -> str:
        _validate_container_name(container_name)
        inner = (
            "p=$(lxc-config lxc.lxcpath 2>/dev/null) || p=; "
            "p=${p:-/var/lib/lxc}; "
            f'f="$p/{container_name}/config"; '
            'if test -f "$f"; then cat -- "$f" || true; fi'
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        return _parse_config("\n".join(output))

    @classmethod
    async def process(
        cls,
        host: Host,
        container_name: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, str]:
        state = _fact_seam(host, "lxc_configs", sudo, su, doas)
        if state is not None:
            return deepcopy(state.get(container_name, {}))
        stdout = await _fact_shell(
            cls, host, cls.command(container_name), sudo, su, doas
        )
        return cls.parse(stdout.splitlines())


class LxcConfigFile:
    """The raw text of one classic LXC container's config file, or ``None``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `container_name` | `str` | Name of the classic LXC container to query. | <em>required</em> |
    | `lxc_path` | `str` | Base directory containing the container directories; an empty string uses `/var/lib/lxc`. | `''` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
        sh -c 'test -e <lxc_path>/<container_name>/config && { printf "#reemote-lxc-config
    "; cat -- <lxc_path>/<container_name>/config; } || true'
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    def command(cls, container_name: str, lxc_path: str = "") -> str:
        return _config_file_command(container_name, lxc_path)

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        text = "".join(output)
        marker = "#reemote-lxc-config\n"
        return text[len(marker):] if text.startswith(marker) else None

    @classmethod
    async def process(
        cls,
        host: Host,
        container_name: str,
        lxc_path: str = "",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        state = _fact_seam(host, "lxc_config_files", sudo, su, doas)
        if state is not None:
            return state.get(container_name)
        stdout = await _fact_shell(
            cls, host, cls.command(container_name, lxc_path), sudo, su, doas
        )
        return cls.parse([stdout])


class LxcSnapshots:
    """The snapshots of one classic LXC container.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `container_name` | `str` | Name of the classic LXC container to query. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    lxc-snapshot -n <container_name> -L
    ```

    **Returns:**

    ``list[str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    def command(cls, container_name: str) -> str:
        _validate_container_name(container_name)
        return f"lxc-snapshot -n {shlex.quote(container_name)} -L"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        names = []
        for line in output:
            stripped = line.strip()
            # ``-L`` prints "No snapshots" rather than an empty stdout; taking its
            # first word as a snapshot name would hand back a snapshot that no
            # container can have, and a caller looping over the result would try to
            # destroy it and fail.
            if not stripped or stripped == "No snapshots":
                continue
            name = stripped.split()[0]
            if name.upper() not in {"NAME", "SNAP", "SNAPSHOTS"}:
                names.append(name)
        return names

    @classmethod
    async def process(
        cls,
        host: Host,
        container_name: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[str]:
        state = _fact_seam(host, "lxc_snapshots", sudo, su, doas)
        if state is not None:
            return list(state.get(container_name, []))
        stdout = await _fact_shell(
            cls, host, cls.command(container_name), sudo, su, doas
        )
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class LxcCommand(Command):
    """One liblxc lifecycle, attach or snapshot command.

    Yielded by [`container`][reemote.modules.lxc.lxc.container] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``container_name``, ``template``, ``template_args``, ``command``, ``as_user``, ``snapshot_name``,
      ``present``.
    """

    action: Literal["create", "start", "stop", "destroy", "restart", "attach", "snapshot"]
    container_name: str
    template: str = "download"
    template_args: tuple[str, ...] = ()
    command: str = ""
    as_user: str | None = None
    snapshot_name: str | None = None
    present: bool = True

    def shell(self) -> str:
        name = shlex.quote(self.container_name)
        if self.action == "create":
            parts = ["lxc-create", "-n", name, "-t", shlex.quote(self.template)]
            if self.template_args:
                parts.append("--")
                parts.extend(shlex.quote(arg) for arg in self.template_args)
            return " ".join(parts)
        if self.action == "attach":
            parts = ["lxc-attach", "-n", name]
            if self.as_user:
                if not self.as_user.isdigit() or not self.as_user.isascii():
                    raise ValueError("as_user must be a numeric UID inside the container")
                parts.extend(["-u", self.as_user])
            parts.extend(["--", self.command])
            return " ".join(parts)
        if self.action == "snapshot":
            if not self.present and self.snapshot_name:
                return f"lxc-snapshot -n {name} -d {shlex.quote(self.snapshot_name)}"
            return f"lxc-snapshot -n {name}"
        return f"lxc-{self.action} -n {name}"


@dataclass(frozen=True)
class LxcConfigUploadCommand(TransferCommand):
    """Upload transformed config text to the deterministic spool path.

    Yielded by [`container`][reemote.modules.lxc.lxc.container] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp LXC config -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class LxcConfigInstallCommand(Command):
    """Install the spooled config file and remove its private directory.

    With ``merge=True``, merge the spool's ``key = value`` lines into ``dest`` on the host instead of
      replacing the file, so lines written by the LXC creation template are preserved.

    Yielded by [`container`][reemote.modules.lxc.lxc.container] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``merge``.
    """

    spool: str
    dest: str
    merge: bool = False

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        if self.merge:
            tmp = shlex.quote(f"{self.dest}.reemote-tmp")
            awk = shlex.quote(_CONFIG_MERGE_AWK)
            inner = (
                f"test -f {dest} && awk {awk} {spool} {dest} > {tmp} "
                f"&& mv -f {tmp} {dest} && chmod 0644 {dest} && rm -rf {spool_dir}"
            )
            return f"sh -c {shlex.quote(inner)}"
        inner = f"mkdir -p {parent} && cp {spool} {dest} && chmod 0644 {dest} && rm -rf {spool_dir}"
        return f"sh -c {shlex.quote(inner)}"


async def container(
    ctx: OpContext,
    container_name: str,
    present: bool = True,
    template: str = "download",
    template_args: tuple[str, ...] = (),
    config: tuple[str, ...] = (),
    running: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, configure, start, stop or destroy a classic LXC container.

    Args:
        ctx (OpContext): Execution context for the operation.
        container_name (str): Name of the container.
        present (bool, optional): Ensure the container exists. Defaults to True.
        template (str, optional): Creation template. Defaults to 'download'.
        template_args (tuple[str, ...], optional): Template arguments. Defaults to
            ().
        config (tuple[str, ...], optional): ``lxc.key=value`` entries. On a newly created
            container they are merged into the template's config file, preserving
            template settings such as ``lxc.rootfs.path``. Defaults to ().
        running (bool, optional): Ensure the container is running when present.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated LXC lifecycle and configuration commands.

    Descriptor types yielded on changes: ``LxcCommand``, ``LxcConfigUploadCommand``, ``LxcConfigInstallCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`LxcContainers`][reemote.modules.lxc.lxc.LxcContainers], [`LxcConfigPath`][reemote.modules.lxc.lxc.LxcConfigPath], [`LxcConfigFile`][reemote.modules.lxc.lxc.LxcConfigFile].
        Descriptors are constructed in code order (``LxcCommand`` then ``LxcConfigUploadCommand`` then ``LxcConfigInstallCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # Reemote-original adaptation of the proposal. ``name`` becomes
    # ``container_name`` because op() reserves it for the request label; mutable
    # lists/dicts become tuples. Configuration uses spool-and-install, not an
    # in-place root-owned file edit. Reads use the request's escalation.
    # In planning mode (a dry preview before an earlier package install in the
    # same deploy has run) absent liblxc tools mean no containers exist yet;
    # plan the create/start rather than failing on ``lxc-ls`` not being found.
    _validate_container_name(container_name)
    pairs = _config_pairs(config)
    reasons: list[str] = []
    try:
        containers = await ctx.facts.get(LxcContainers, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    except CommandError as exc:
        if not _tools_missing_at_plan_time(ctx, exc):
            raise
        containers = {}
        reasons.append("LXC tools not installed yet at plan time; container assumed absent")
    exists = container_name in containers
    if not present:
        if exists:
            ctx.changed = True
            reasons.append(f"{container_name} will be destroyed")
            if containers[container_name]["state"] == "RUNNING":
                yield LxcCommand("stop", container_name)
            yield LxcCommand("destroy", container_name)
        else:
            reasons.append(f"{container_name} already absent")
    elif not exists:
        ctx.changed = True
        reasons.append(f"{container_name} will be created")
        yield LxcCommand("create", container_name, template, tuple(template_args))
    else:
        reasons.append(f"{container_name} already exists")

    if present and pairs:
        try:
            base = await ctx.facts.get(LxcConfigPath, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
        except CommandError as exc:
            if not _tools_missing_at_plan_time(ctx, exc):
                raise
            base = "/var/lib/lxc"
        dest = str(PurePosixPath(base) / container_name / "config")
        spool = _config_spool_path(dest)
        if not exists:
            # All commands of an operation are materialized before the first
            # one runs, so ``lxc-create`` has not executed yet at this point and
            # there is no post-create file to read from the controller. Upload
            # only the requested entries and merge them into the config file
            # on the host after ``lxc-create`` runs, preserving the template's
            # ``lxc.rootfs.path``/``lxc.include`` lines.
            reasons.append(f"configuration will be written for {container_name}")
            yield LxcConfigUploadCommand(_transform_config(None, pairs, True), spool)
            yield LxcConfigInstallCommand(spool, dest, merge=True)
        else:
            current = await ctx.facts.get(
                LxcConfigFile, container_name, base,
                sudo=ctx.sudo, su=ctx.su, doas=ctx.doas,
            )
            transformed = _transform_config(current, pairs, True)
            if transformed != current:
                ctx.changed = True
                reasons.append(f"configuration will be written for {container_name}")
                yield LxcConfigUploadCommand(transformed, spool)
                yield LxcConfigInstallCommand(spool, dest)
            else:
                reasons.append(f"{container_name} configuration already matches")

    if present:
        state = "STOPPED" if not exists else containers[container_name]["state"]
        if running and state != "RUNNING":
            ctx.changed = True
            reasons.append(f"{container_name} will be started")
            yield LxcCommand("start", container_name)
        elif not running and state == "RUNNING":
            ctx.changed = True
            reasons.append(f"{container_name} will be stopped")
            yield LxcCommand("stop", container_name)
        else:
            reasons.append(f"{container_name} already {'running' if running else 'stopped'}")
    ctx.reason = "; ".join(reasons)


async def state(
    ctx: OpContext,
    container_name: str,
    running: bool = True,
    restart: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a classic LXC container is running or stopped.

    Args:
        ctx (OpContext): Execution context for the operation.
        container_name (str): Name of the container.
        running (bool, optional): Desired running state. Defaults to True.
        restart (bool, optional): Stop and start a running container, or start a
            stopped one. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated LXC start/stop commands.

    Descriptor types yielded on changes: ``LxcCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`LxcContainers`][reemote.modules.lxc.lxc.LxcContainers].
        Descriptors are constructed in code order (``LxcCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's imperative ``lxc.restart`` is expressed as stop then start;
    # no container is created implicitly.
    _validate_container_name(container_name)
    containers = await ctx.facts.get(LxcContainers, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    current = containers.get(container_name)
    if current is None:
        raise ValueError(f"LXC container {container_name!r} does not exist")
    if restart and current["state"] == "RUNNING":
        ctx.changed = True
        ctx.reason = f"{container_name} will be restarted"
        yield LxcCommand("stop", container_name)
        yield LxcCommand("start", container_name)
    elif (running and current["state"] != "RUNNING") or (not running and current["state"] == "RUNNING"):
        ctx.changed = True
        ctx.reason = f"{container_name} will be {'started' if running else 'stopped'}"
        yield LxcCommand("start" if running else "stop", container_name)
    else:
        ctx.reason = f"{container_name} already {'running' if running else 'stopped'}"


async def config(
    ctx: OpContext,
    container_name: str,
    options: tuple[str, ...],
    present: bool = True,
    restart: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reconcile ``lxc.*`` options in a classic LXC container's config file.

    Args:
        ctx (OpContext): Execution context for the operation.
        container_name (str): Name of the container.
        options (tuple[str, ...]): ``lxc.key=value`` entries to set or remove.
        present (bool, optional): Add/update entries rather than remove them.
            Defaults to True.
        restart (bool, optional): Restart afterward when the container is running.
            Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated config upload/install and optional restart commands.

    Descriptor types yielded on changes: ``LxcConfigUploadCommand``, ``LxcConfigInstallCommand``, ``LxcCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`LxcConfigPath`][reemote.modules.lxc.lxc.LxcConfigPath], [`LxcConfigFile`][reemote.modules.lxc.lxc.LxcConfigFile], [`LxcContainers`][reemote.modules.lxc.lxc.LxcContainers].
        Descriptors are constructed in code order (``LxcConfigUploadCommand`` then ``LxcConfigInstallCommand`` then ``LxcCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # Reemote-original adaptation. Raw content is preserved through a pure
    # transform; unprivileged scp uploads to a dest-derived sha1 spool, then an
    # elevated sh -c installs it and removes the spool directory.
    _validate_container_name(container_name)
    pairs = _config_pairs(options)
    base = await ctx.facts.get(LxcConfigPath, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    current = await ctx.facts.get(
        LxcConfigFile, container_name, base,
        sudo=ctx.sudo, su=ctx.su, doas=ctx.doas,
    )
    if current is None:
        raise ValueError(f"LXC container {container_name!r} does not exist")
    transformed = _transform_config(current, pairs, present)
    changed = transformed != current
    ctx.changed = changed
    if changed:
        dest = str(PurePosixPath(base) / container_name / "config")
        spool = _config_spool_path(dest)
        yield LxcConfigUploadCommand(transformed, spool)
        yield LxcConfigInstallCommand(spool, dest)
    containers = await ctx.facts.get(LxcContainers, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    running_now = containers.get(container_name, {}).get("state") == "RUNNING"
    if restart and running_now:
        if changed:
            ctx.reason = f"{container_name} configuration updated; will be restarted"
        else:
            ctx.reason = f"{container_name} configuration already matches; will be restarted"
        ctx.changed = True
        yield LxcCommand("stop", container_name)
        yield LxcCommand("start", container_name)
    else:
        ctx.reason = (
            f"{container_name} configuration {'updated' if changed else 'already matches'}"
        )


async def attach(
    ctx: OpContext,
    container_name: str,
    command: str,
    as_user: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Run a shell command inside a running classic LXC container.

    Args:
        ctx (OpContext): Execution context for the operation.
        container_name (str): Name of the container.
        command (str): Command passed to the container's shell.
        as_user (str | None, optional): Numeric UID inside the container. Defaults
            to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The attach command, always (the operation is stateless).

    Descriptor types yielded on changes: ``LxcCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Note: Implementation details
        Descriptors are constructed in code order (``LxcCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's ``as_user`` is explicitly a container UID, not reemote's
    # host-side privilege meta-parameter. lxc-attach accepts numeric UIDs only.
    _validate_container_name(container_name)
    if not command:
        raise ValueError("command must not be empty")
    if as_user is not None and (not as_user.isdigit() or not as_user.isascii()):
        raise ValueError("as_user must be a numeric UID inside the container")
    ctx.changed = True
    ctx.reason = f"will run {command!r} inside {container_name}"
    yield LxcCommand("attach", container_name, command=command, as_user=as_user)


async def snapshot(
    ctx: OpContext,
    container_name: str,
    snapshot_name: str | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create or destroy a classic LXC container snapshot.

    Args:
        ctx (OpContext): Execution context for the operation.
        container_name (str): Name of the container.
        snapshot_name (str | None, optional): Snapshot to remove, or a name for the
            create command's identity. Defaults to None.
        present (bool, optional): Create rather than destroy. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated snapshot command.

    Descriptor types yielded on changes: ``LxcCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`LxcSnapshots`][reemote.modules.lxc.lxc.LxcSnapshots].
        Early-return gates skip yielding when ``present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``LxcCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # lxc-snapshot has no explicit-name create option. With snapshot_name set,
    # creation is still stateless; deletion is idempotent against LxcSnapshots.
    _validate_container_name(container_name)
    if snapshot_name and (
        snapshot_name.startswith("-") or any(char.isspace() for char in snapshot_name)
    ):
        raise ValueError(f"invalid LXC snapshot name {snapshot_name!r}")
    if not present and snapshot_name is None:
        raise ValueError("snapshot_name is required when present=False")
    if present:
        ctx.changed = True
        ctx.reason = f"will snapshot {container_name}"
        yield LxcCommand("snapshot", container_name, snapshot_name=snapshot_name)
        return
    snapshots = await ctx.facts.get(
        LxcSnapshots, container_name, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if snapshot_name in snapshots:
        ctx.changed = True
        ctx.reason = f"snapshot {snapshot_name} will be removed from {container_name}"
        yield LxcCommand(
            "snapshot", container_name, snapshot_name=snapshot_name, present=False
        )
    else:
        ctx.reason = f"snapshot {snapshot_name} already absent from {container_name}"


__all__ = [
    "LxcCommand",
    "LxcConfig",
    "LxcConfigFile",
    "LxcConfigInstallCommand",
    "LxcConfigPath",
    "LxcConfigUploadCommand",
    "LxcContainer",
    "LxcContainerInfo",
    "LxcContainers",
    "LxcSnapshots",
    "LxcTemplates",
    "attach",
    "config",
    "container",
    "snapshot",
    "state",
]
