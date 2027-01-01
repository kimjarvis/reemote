# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``fail2ban`` module: jail and ban inspection plus targeted runtime changes.
# Configuration files and service state remain the responsibility of the files and
# systemd namespaces.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host


class Fail2banJailStatusInfo(TypedDict):
    """``Fail2banJailStatusInfo`` response fields.

    Returned by [`Fail2banJailStatus`][reemote.modules.fail2ban.fail2ban.Fail2banJailStatus].

    Attributes:
        currently_failed (int): Number of failures currently recorded by the filter;
            zero when the field is absent.
        total_failed (int): Total failures recorded by the filter; zero when absent.
        currently_banned (int): Number of currently banned IP addresses; zero when
            absent.
        total_banned (int): Total bans recorded by the actions; zero when absent.
        banned_ips (list[str]): Currently banned IP addresses in the order reported.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    currently_failed: int
    total_failed: int
    currently_banned: int
    total_banned: int
    banned_ips: list[str]


class _Fail2banFact:
    """Shared seam-first CLI transport with matching request elevation.

    """

    SEAM: str

    @classmethod
    def command(cls, jail: str | None = None) -> str:
        """Build a shell command, quoting a jail name when one is supplied.

        """
        raise NotImplementedError

    @classmethod
    async def _read(
        cls, host: Host, sudo: bool, su: bool, doas: bool, jail: str | None = None
    ) -> Any:
        elevated = sudo or su or doas
        state = getattr(host, f"elevated_{cls.SEAM}" if elevated else cls.SEAM, None)
        command = cls.command(jail)
        if state is not None:
            # SimulatedHost seam: parameterized facts are keyed by jail name.
            # Callers receive a deep copy, never mutable simulated state.
            return deepcopy(state if jail is None else state.get(jail, cls.empty()))
        if elevated:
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
        return cls.parse(stdout.splitlines())

    @classmethod
    def empty(cls) -> Any:
        """Return the fact's default value for an unknown simulated jail.

        """
        raise NotImplementedError


# --- Facts -------------------------------------------------------------------


class Fail2banJails(_Fail2banFact):
    """The active fail2ban jail names.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    fail2ban-client status
    sudo fail2ban-client status    # flagged sudo/su/doas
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
        Parses the ``Jail list:`` row while tolerating fail2ban's ``|-``/````-
          tree prefixes. Empty or missing listings read as [].

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``fail2ban_jails`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state,
          returning ``[]`` when input is empty or unmatched.
    """

    # Parses the proposal's ``Jail list:`` row while tolerating fail2ban's
    # ``|-``/`` ``-`` tree prefixes. Empty or missing listings read as [].
    # pyinfra's requires_command default is deliberately dropped: a missing
    # fail2ban-client raises CommandNotFoundError instead of hiding the problem.
    SEAM = "fail2ban_jails"

    @classmethod
    def command(cls, jail: str | None = None) -> str:
        return "fail2ban-client status"

    @classmethod
    def empty(cls) -> list[str]:
        return []

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Extract the comma-separated active jail names from ``status``.

        """
        for line in output:
            match = re.search(r"Jail list:\s*(.*)$", line)
            if match:
                return [jail.strip() for jail in match.group(1).split(",") if jail.strip()]
        return []

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> list[str]:
        return deepcopy(await cls._read(host, sudo, su, doas))


class Fail2banBannedIps(_Fail2banFact):
    """The IP addresses currently banned in a fail2ban jail.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `jail` | `str` | Name of the fail2ban jail to query. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    fail2ban-client get <jail> banip
    sudo fail2ban-client get <jail> banip    # flagged sudo/su/doas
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
        The CLI prints a space-separated list. Split all output lines so wrapped or
          empty output remains harmless; jail names are quoted as one argument.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``fail2ban_banned_ips`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state.
    """

    # The CLI prints a space-separated list. Split all output lines so wrapped
    # or empty output remains harmless; jail names are quoted as one argument.
    SEAM = "fail2ban_banned_ips"

    @classmethod
    def command(cls, jail: str | None = None) -> str:
        return f"fail2ban-client get {shlex.quote(jail or '')} banip"

    @classmethod
    def empty(cls) -> list[str]:
        return []

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Extract whitespace-separated IP addresses from ``get ... banip``.

        """
        return [ip for line in output for ip in line.split() if ip]

    @classmethod
    async def process(
        cls,
        host: Host,
        jail: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[str]:
        return deepcopy(await cls._read(host, sudo, su, doas, jail))


class Fail2banJailStatus(_Fail2banFact):
    """The status counters and banned IP addresses of a fail2ban jail.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `jail` | `str` | Name of the fail2ban jail to query. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    fail2ban-client status <jail>
    sudo fail2ban-client status <jail>    # flagged sudo/su/doas
    ```

    **Returns:**

    ::: reemote.modules.fail2ban.fail2ban.Fail2banJailStatusInfo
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
        Field labels are searched within each tree-prefixed row rather than by column,
          matching both fail2ban's basic and verbose status renderings. Counters default
          to zero and the banned list defaults to empty.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``fail2ban_jail_status`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state.
    """

    # Field labels are searched within each tree-prefixed row rather than by
    # column, matching both fail2ban's basic and verbose status renderings.
    # Counters default to zero and the banned list defaults to empty.
    SEAM = "fail2ban_jail_status"
    _COUNTERS: ClassVar[dict[str, str]] = {
        "Currently failed": "currently_failed",
        "Total failed": "total_failed",
        "Currently banned": "currently_banned",
        "Total banned": "total_banned",
    }

    @classmethod
    def command(cls, jail: str | None = None) -> str:
        return f"fail2ban-client status {shlex.quote(jail or '')}"

    @classmethod
    def empty(cls) -> Fail2banJailStatusInfo:
        return {
            "currently_failed": 0,
            "total_failed": 0,
            "currently_banned": 0,
            "total_banned": 0,
            "banned_ips": [],
        }

    @classmethod
    def parse(cls, output: Iterable[str]) -> Fail2banJailStatusInfo:
        """Parse ``status <jail>`` counters and the banned IP list.

        """
        data = cls.empty()
        for line in output:
            for label, key in cls._COUNTERS.items():
                match = re.search(rf"{re.escape(label)}:\s*(\d+)", line)
                if match:
                    data[key] = int(match.group(1))
                    break
            else:
                match = re.search(r"Banned IP list:\s*(.*)$", line)
                if match:
                    data["banned_ips"] = match.group(1).split()
        return data

    @classmethod
    async def process(
        cls,
        host: Host,
        jail: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Fail2banJailStatusInfo:
        return deepcopy(await cls._read(host, sudo, su, doas, jail))


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class Fail2banSetCommand(Command):
    """Ban or unban one IP address in a jail with ``fail2ban-client set``.

    Yielded by [`ensure_ip_banned`][reemote.modules.fail2ban.fail2ban.ensure_ip_banned] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``jail``, ``action``, ``ip``.
    """

    jail: str
    action: Literal["banip", "unbanip"]
    ip: str

    def shell(self) -> str:
        return " ".join(
            (
                "fail2ban-client",
                "set",
                shlex.quote(self.jail),
                self.action,
                shlex.quote(self.ip),
            )
        )


@dataclass(frozen=True)
class Fail2banReloadCommand(Command):
    """Reload all fail2ban jails, or one named jail.

    Yielded by [`reload_config`][reemote.modules.fail2ban.fail2ban.reload_config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``jail``.
    """

    jail: str | None = None

    def shell(self) -> str:
        command = "fail2ban-client reload"
        if self.jail is not None:
            command += f" {shlex.quote(self.jail)}"
        return command


async def ensure_ip_banned(
    ctx: OpContext,
    jail: str,
    ip: str,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an IP address is banned in a fail2ban jail.

    Args:
        ctx (OpContext): Execution context for the operation.
        jail (str): Name of the jail that should ban the address.
        ip (str): IP address to ban.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    fail2ban-client set ... banip
    ```

    One ``fail2ban-client set ... banip`` command when the address is not already banned.

    Descriptor types yielded on changes: ``Fail2banSetCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`Fail2banBannedIps`][reemote.modules.fail2ban.fail2ban.Fail2banBannedIps].
        Early-return gates skip yielding when ``ip in banned_ips`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``Fail2banSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``fail2ban.ensure_ip_banned`` parity: compare the current banned
    # list before yielding. ``**kwargs`` absorbs pyinfra globals; ``op()`` strips
    # name/sudo/su/doas. Flag the request sudo=True (or su/doas) for both the
    # fact read and the mutation, which normally require root.
    banned_ips = await ctx.facts.get(
        Fail2banBannedIps, jail, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if ip in banned_ips:
        ctx.reason = f"{ip} is already banned in jail {jail}"
        return
    ctx.changed = True
    ctx.reason = f"{ip} is not banned in jail {jail}, will ban it"
    yield Fail2banSetCommand(jail=jail, action="banip", ip=ip)


async def ensure_ip_unbanned(
    ctx: OpContext,
    jail: str,
    ip: str,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an IP address is not banned in a fail2ban jail.

    Args:
        ctx (OpContext): Execution context for the operation.
        jail (str): Name of the jail that should not ban the address.
        ip (str): IP address to unban.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    fail2ban-client set ... unbanip
    ```

    One ``fail2ban-client set ... unbanip`` command when the address is currently banned.

    Descriptor types yielded on changes: ``Fail2banSetCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`Fail2banBannedIps`][reemote.modules.fail2ban.fail2ban.Fail2banBannedIps].
        Early-return gates skip yielding when ``ip not in banned_ips`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``Fail2banSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``fail2ban.ensure_ip_unbanned`` parity: yield only when the fact
    # contains the address. Elevation is forwarded to the read just as for the
    # mutation, so the plan and apply inspect the same privilege tier.
    banned_ips = await ctx.facts.get(
        Fail2banBannedIps, jail, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if ip not in banned_ips:
        ctx.reason = f"{ip} is already not banned in jail {jail}"
        return
    ctx.changed = True
    ctx.reason = f"{ip} is banned in jail {jail}, will unban it"
    yield Fail2banSetCommand(jail=jail, action="unbanip", ip=ip)


async def reload_config(
    ctx: OpContext,
    jail: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reload fail2ban configuration globally or for one jail.

    Args:
        ctx (OpContext): Execution context for the operation.
        jail (str | None, optional): Jail to reload; None reloads all jails.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The reload command, always (the operation is stateless).

    Descriptor types yielded on changes: ``Fail2banReloadCommand``.

    Note: Implementation details
        Descriptors are constructed in code order (``Fail2banReloadCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``fail2ban.reload_config`` parity: always yield because reload has
    # no fact-defined desired state. Compose this after files operations change
    # jail or filter configuration. Flag the request sudo=True (or su/doas).
    ctx.changed = True
    scope = "all jails" if jail is None else f"jail {jail}"
    ctx.reason = f"Reloading fail2ban configuration for {scope}"
    yield Fail2banReloadCommand(jail=jail)


__all__ = [
    "Fail2banBannedIps",
    "Fail2banJailStatus",
    "Fail2banJailStatusInfo",
    "Fail2banJails",
    "Fail2banReloadCommand",
    "Fail2banSetCommand",
    "ensure_ip_banned",
    "ensure_ip_unbanned",
    "reload_config",
]
