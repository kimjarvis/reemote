# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``tailscale`` module: read-only daemon/node inspection and targeted runtime
# configuration. Status and preferences come from the CLI's JSON output, and every
# mutation compares a fact before yielding.

import hashlib
import io
import json
import posixpath
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host
from ..sysctl.sysctl import Sysctl, SysctlSetCommand


def _json_object(output: Iterable[str]) -> dict[str, Any]:
    """Decode a JSON object, returning no data for empty or malformed output.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    text = "\n".join(output).strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _strings(value: Any) -> list[str]:
    """Project a JSON array as a list containing only strings.

    Args:
        value (Any): The ``value`` parameter.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _flag(value: Any) -> bool:
    """Project a JSON boolean without accepting strings such as ``"false"``.

    Args:
        value (Any): The ``value`` parameter.
    """
    return value if isinstance(value, bool) else False


_EXIT_NODE_ROUTES = ("0.0.0.0/0", "::/0")


#: Diagnostics naming the *escalation tool* itself as uninstalled. A host that
#: ships no sudo must stay a privilege problem, so those lines are removed before
#: asking whether the wrapped CLI is what is missing.
_WRAPPER_ABSENT_MARKERS: tuple[str, ...] = (
    "sudo: command not found",
    "sudo: not found",
    "doas: command not found",
    "doas: not found",
    "su: command not found",
    "su: not found",
)


def _missing_command(result: Any) -> bool:
    """Whether an elevated read failed because the Tailscale CLI is not installed.

    ``Host.run_shell`` turns the shell's exit 127 into ``CommandNotFoundError`` on every path, and an unprivileged
      ``tailscale status --json`` on a host where the package was removed does report 127. The elevated tier
      does not: ``sudo`` resolves the command itself and exits **1** with ``sudo: 'tailscale' command not found``, so a
      status-only test lets an uninstalled CLI arrive as an empty document -- which
      parses to ``backend_state == "Unknown"`` and makes ``ensure_authenticated`` ask the operator for an auth key on a host
      with nothing to authenticate with. Same shape as ``netplan``/``nftables``.

    Args:
        result (Any): The ``result`` parameter.
    """
    if result.exit_status == 127:
        return True
    combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    target = "\n".join(
        line
        for line in combined.splitlines()
        if not any(marker in line for marker in _WRAPPER_ABSENT_MARKERS)
    )
    return "command not found" in target or ": not found" in target


class TailscaleStatusInfo(TypedDict):
    """``TailscaleStatusInfo`` response fields.

    Returned by [`TailscaleStatus`][reemote.modules.tailscale.tailscale.TailscaleStatus].

    Attributes:
        backend_state (str): Daemon state, such as Running, Stopped or NeedsLogin;
            ``Unknown`` when the field is absent.
        self_dns_name (str): This node's MagicDNS name; empty when absent.
        tailscale_ips (list[str]): This node's IPv4 and IPv6 Tailscale addresses.
        current_tailnet (str): The current tailnet's name; empty when absent.
        online (bool): Whether this node is online according to the daemon.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    backend_state: str
    self_dns_name: str
    tailscale_ips: list[str]
    current_tailnet: str
    online: bool


class TailscalePrefsInfo(TypedDict):
    """``TailscalePrefsInfo`` response fields.

    Returned by [`TailscalePrefs`][reemote.modules.tailscale.tailscale.TailscalePrefs].

    Attributes:
        advertise_routes (list[str]): Subnet routes this node advertises.
        advertise_exit_node (bool): Whether this node offers itself as an exit node.
        accept_routes (bool): Whether this node accepts routes advertised by peers.
        accept_dns (bool): Whether this node accepts tailnet DNS configuration.
        shields_up (bool): Whether incoming tailnet connections are blocked.
        ssh_enabled (bool): Whether the node runs the Tailscale SSH server.
        want_running (bool): Whether the daemon is configured to connect to the
            tailnet.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    advertise_routes: list[str]
    advertise_exit_node: bool
    accept_routes: bool
    accept_dns: bool
    shields_up: bool
    ssh_enabled: bool
    want_running: bool


class _TailscaleFact:
    """Shared seam-first JSON transport with matching request elevation.

    """

    SEAM: str
    COMMAND: str

    @classmethod
    async def _read(cls, host: Host, sudo: bool, su: bool, doas: bool) -> Any:
        elevated = sudo or su or doas
        state = getattr(host, f"elevated_{cls.SEAM}" if elevated else cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: callers receive a copy, never mutable state.
            return deepcopy(state)
        if elevated:
            # The tolerant raw-result tier: the CLI exits non-zero when the
            # daemon is unreachable (older releases also exited non-zero for a
            # node that is not Running, after printing the JSON), so an
            # elevated read hands the parser whatever stdout there is instead
            # of raising, as the unprivileged tier does. PrivilegeError still
            # propagates for a rejected escalation.
            result = await host.run_shell_privileged_result(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
            if _missing_command(result):
                raise CommandNotFoundError(
                    host.name, cls.COMMAND, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(cls.COMMAND)
        # The command emits one JSON document. Passing it as a single item
        # avoids ``splitlines`` dropping the U+0085/U+2028/U+2029 characters
        # that are legal inside JSON string values.
        return cls.parse([stdout])


# --- Facts -------------------------------------------------------------------


class TailscaleStatus(_TailscaleFact):
    """The normalized Tailscale daemon and current-node status.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    tailscale status --json
    sudo tailscale status --json    # flagged sudo/su/doas
    ```

    **Returns:**

    ::: reemote.modules.tailscale.tailscale.TailscaleStatusInfo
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
        Maps the CLI's BackendState, Self.DNSName, Self.TailscaleIPs, Self.Online and
          CurrentTailnet.Name fields to the public API.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``tailscale_status`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state.
    """

    # Maps the CLI's BackendState, Self.DNSName, Self.TailscaleIPs,
    # Self.Online and CurrentTailnet.Name fields to the proposed API. Empty or
    # malformed JSON reads as the empty dict; pyinfra's requires_command gate is
    # deliberately dropped so a missing binary raises CommandNotFoundError --
    # including behind ``sudo``/``doas``, whose own lookup failure exits 1 rather
    # than 127 and is recognised by ``_missing_command``.
    SEAM = "tailscale_status"
    COMMAND = "tailscale status --json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> TailscaleStatusInfo:
        """Normalize ``tailscale status --json`` into the public record.

        """
        data = _json_object(output)
        self_info = data.get("Self") if isinstance(data.get("Self"), dict) else {}
        tailnet = (
            data.get("CurrentTailnet")
            if isinstance(data.get("CurrentTailnet"), dict)
            else {}
        )
        backend_state = data.get("BackendState")
        dns_name = self_info.get("DNSName")
        tailnet_name = tailnet.get("Name")
        return {
            "backend_state": backend_state
            if isinstance(backend_state, str)
            else "Unknown",
            "self_dns_name": dns_name if isinstance(dns_name, str) else "",
            "tailscale_ips": _strings(self_info.get("TailscaleIPs")),
            "current_tailnet": tailnet_name if isinstance(tailnet_name, str) else "",
            "online": _flag(self_info.get("Online")),
        }

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> TailscaleStatusInfo:
        return deepcopy(await cls._read(host, sudo, su, doas))


class TailscaleIPs(_TailscaleFact):
    """The IPv4 and IPv6 Tailscale addresses assigned to this node.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    tailscale status --json
    sudo tailscale status --json    # flagged sudo/su/doas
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
        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``tailscale_ips`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state.
    """

    SEAM = "tailscale_ips"
    COMMAND = TailscaleStatus.COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Extract ``Self.TailscaleIPs`` from the status JSON.

        """
        self_info = _json_object(output).get("Self")
        return (
            _strings(self_info.get("TailscaleIPs"))
            if isinstance(self_info, dict)
            else []
        )

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> list[str]:
        return deepcopy(await cls._read(host, sudo, su, doas))


class TailscalePrefs(_TailscaleFact):
    """The node's advertised routes and runtime preference flags.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    tailscale debug prefs
    sudo tailscale debug prefs    # flagged sudo/su/doas
    ```

    **Returns:**

    ::: reemote.modules.tailscale.tailscale.TailscalePrefsInfo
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
        ``tailscale debug prefs`` prints the persisted ipn.Prefs JSON by default; current CLIs
          (1.104/1.106) reject a ``--json`` flag with exit 2. Accepting routes and DNS are
          RouteAll/CorpDNS in the JSON, and advertising an exit node is encoded as the
          two default routes inside AdvertiseRoutes rather than a separate boolean.
          Routes are deduplicated and sorted for order-independent comparison; booleans
          reject JSON strings rather than treating "false" as true. The SSH preference
          is RunSSH in the CLI and ssh_enabled publicly.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``tailscale_prefs`` state store, deep-copying simulated values before returning. ``parse``
          works by returning ``deepcopy`` results so callers never mutate simulated state,
          sorting results, deduplicating entries.
    """

    # ``tailscale debug prefs`` prints the persisted ipn.Prefs JSON by default;
    # current CLIs (1.104/1.106) reject a ``--json`` flag with exit 2. Accepting
    # routes and DNS are RouteAll/CorpDNS in the JSON, and advertising an exit
    # node is encoded as the two default routes inside AdvertiseRoutes rather
    # than a separate boolean. Routes are deduplicated and sorted for
    # order-independent comparison; booleans reject JSON strings rather than
    # treating "false" as true. The SSH preference is RunSSH in the CLI and
    # ssh_enabled publicly.
    SEAM = "tailscale_prefs"
    COMMAND = "tailscale debug prefs"

    @classmethod
    def parse(cls, output: Iterable[str]) -> TailscalePrefsInfo:
        """Normalize the preference fields used by ``configure_node``.

        """
        data = _json_object(output)
        routes = sorted(set(_strings(data.get("AdvertiseRoutes"))))
        return {
            "advertise_routes": routes,
            "advertise_exit_node": all(
                route in routes for route in _EXIT_NODE_ROUTES
            ),
            "accept_routes": _flag(data.get("RouteAll")),
            "accept_dns": _flag(data.get("CorpDNS")),
            "shields_up": _flag(data.get("ShieldsUp")),
            "ssh_enabled": _flag(data.get("RunSSH")),
            "want_running": _flag(data.get("WantRunning")),
        }

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> TailscalePrefsInfo:
        return deepcopy(await cls._read(host, sudo, su, doas))


class TailscalePeerCount(_TailscaleFact):
    """The number of peers reported by the Tailscale daemon.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    tailscale status --json
    sudo tailscale status --json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``int``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Counts entries in the status Peer object, whether online or offline: this is
          the size of the peer inventory, not a liveness assertion.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``tailscale_peer_count`` state store, deep-copying simulated values before returning.
    """

    # Counts entries in the status Peer object, whether online or offline: this
    # is the size of the peer inventory, not a liveness assertion.
    SEAM = "tailscale_peer_count"
    COMMAND = TailscaleStatus.COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> int:
        """Count the peer records in ``tailscale status --json``.

        """
        peers = _json_object(output).get("Peer")
        return len(peers) if isinstance(peers, dict) else 0

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> int:
        return await cls._read(host, sudo, su, doas)


# --- Operations --------------------------------------------------------------


def _auth_spool(auth_key: str) -> str:
    """Return the deterministic private spool path for an auth-key transfer.

    Args:
        auth_key (str): The ``auth_key`` parameter.
    """
    digest = hashlib.sha256(auth_key.encode()).hexdigest()[:16]
    return f"/tmp/reemote-tailscale-auth-{digest}/authkey"


@dataclass(frozen=True)
class TailscaleAuthUploadCommand(TransferCommand):
    """Spool an auth key through scp without exposing it in a command string.

    Yielded by [`ensure_authenticated`][reemote.modules.tailscale.tailscale.ensure_authenticated] when a change is planned.

    Dataclass fields: ``auth_key``, ``dest``.
    """

    auth_key: str
    dest: str

    def __str__(self) -> str:
        return f"scp <tailscale auth key> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # Transfers are unprivileged. Create a private directory before scp so
        # the key is never briefly world-readable, even under a permissive umask.
        parent = shlex.quote(posixpath.dirname(self.dest))
        await host.run_shell(f"umask 077; mkdir -p {parent}; chmod 700 {parent}")
        await host.upload_file(io.BytesIO(self.auth_key.encode()), self.dest)
        await host.run_shell(f"chmod 600 {shlex.quote(self.dest)}")


@dataclass(frozen=True)
class TailscaleAuthenticateCommand(Command):
    """Authenticate from the private key spool and remove it on every exit.

    Yielded by [`ensure_authenticated`][reemote.modules.tailscale.tailscale.ensure_authenticated] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``hostname``, ``login_server``, ``advertise_tags``.
    """

    spool: str
    hostname: str | None = None
    login_server: str | None = None
    advertise_tags: tuple[str, ...] = ()

    def shell(self) -> str:
        args = ["tailscale", "up", f"--authkey=file:{self.spool}"]
        if self.hostname is not None:
            args.append(f"--hostname={self.hostname}")
        if self.login_server is not None:
            args.append(f"--login-server={self.login_server}")
        if self.advertise_tags:
            args.append(f"--advertise-tags={','.join(self.advertise_tags)}")
        parent = posixpath.dirname(self.spool)
        inner = (
            f"{' '.join(shlex.quote(arg) for arg in args)}; "
            f"rc=$?; rm -rf -- {shlex.quote(parent)}; exit $rc"
        )
        # Elevate the entire authenticate-and-cleanup chain, not just tailscale.
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class TailscaleConnectionCommand(Command):
    """Connect or disconnect the node with ``tailscale up``/``down``.

    Yielded by [`ensure_connection_state`][reemote.modules.tailscale.tailscale.ensure_connection_state] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``.
    """

    action: Literal["up", "down"]

    def shell(self) -> str:
        return f"tailscale {self.action}"


@dataclass(frozen=True)
class TailscaleSetCommand(Command):
    """Apply one or more targeted runtime preferences with ``tailscale set``.

    Yielded by [`configure_node`][reemote.modules.tailscale.tailscale.configure_node] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``flags``.
    """

    flags: tuple[str, ...]

    def shell(self) -> str:
        return " ".join(
            ("tailscale", "set", *(shlex.quote(flag) for flag in self.flags))
        )


async def ensure_authenticated(
    ctx: OpContext,
    auth_key: str | None = None,
    hostname: str | None = None,
    login_server: str | None = None,
    advertise_tags: tuple[str, ...] = (),
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Authenticate and connect a node that is not already running.

    Args:
        ctx (OpContext): Execution context for the operation.
        auth_key (str | None, optional): Tailscale auth key. It is uploaded to a
            private temporary file and removed on every exit of the authenticate
            command; the key never appears in a rendered command or log. Defaults to
            None.
        hostname (str | None, optional): MagicDNS hostname to request during initial
            authentication. Defaults to None.
        login_server (str | None, optional): Coordination server URL to request
            during initial authentication. Defaults to None.
        advertise_tags (tuple[str, ...], optional): Tags to request during initial
            authentication. Defaults to ().
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A private auth-key transfer followed by elevated authenticate and cleanup commands
      when the node is not running.

    Descriptor types yielded on changes: ``TailscaleAuthUploadCommand``, ``TailscaleAuthenticateCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`TailscaleStatus`][reemote.modules.tailscale.tailscale.TailscaleStatus].
        Early-return gates skip yielding when ``state == 'Running'`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``Tailscale is already authenticated and running``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``TailscaleAuthUploadCommand`` then ``TailscaleAuthenticateCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # The proposal's CLI auth key is deliberately replaced by spool-and-install:
    # secrets must not reach argv, plans or logs. hostname/login_server/tags are
    # initial ``up`` options only; once Running this operation is a no-op even if
    # those options differ. Use configure_node for ongoing preference drift.
    # Flag the request sudo=True (or su/doas) for authentication and fact reads.
    status = await ctx.facts.get(
        TailscaleStatus, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    state = status.get("backend_state", "Unknown")
    if state == "Running":
        ctx.reason = "Tailscale is already authenticated and running"
        return
    if not auth_key:
        raise OperationError(
            f"Tailscale state is {state!r}; provide auth_key for non-interactive setup."
        )
    spool = _auth_spool(auth_key)
    ctx.changed = True
    ctx.reason = f"Tailscale state is {state}, will authenticate with the supplied key"
    yield TailscaleAuthUploadCommand(auth_key=auth_key, dest=spool)
    yield TailscaleAuthenticateCommand(
        spool=spool,
        hostname=hostname,
        login_server=login_server,
        advertise_tags=tuple(advertise_tags),
    )


async def configure_node(
    ctx: OpContext,
    advertise_routes: tuple[str, ...] | None = None,
    advertise_exit_node: bool | None = None,
    accept_routes: bool | None = None,
    accept_dns: bool | None = None,
    shields_up: bool | None = None,
    ssh: bool | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reconcile targeted preferences on an authenticated Tailscale node.

    Args:
        ctx (OpContext): Execution context for the operation.
        advertise_routes (tuple[str, ...] | None, optional): Exact subnet routes to
            advertise; an empty tuple clears them apart from the implicit exit-node
            default routes kept while ``advertise_exit_node`` is enabled. None leaves them unchanged.
            Defaults to None.
        advertise_exit_node (bool | None, optional): Whether to advertise an exit
            node. None leaves the preference unchanged. Defaults to None.
        accept_routes (bool | None, optional): Whether to accept peer routes. None
            leaves the preference unchanged. Defaults to None.
        accept_dns (bool | None, optional): Whether to accept tailnet DNS. None
            leaves the preference unchanged. Defaults to None.
        shields_up (bool | None, optional): Whether to block incoming tailnet
            connections. None leaves the preference unchanged. Defaults to None.
        ssh (bool | None, optional): Whether to run Tailscale SSH. None leaves the
            preference unchanged. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    tailscale set
    ```

    One ``tailscale set`` command containing only changed flags.

    Descriptor types yielded on changes: ``TailscaleSetCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`TailscaleStatus`][reemote.modules.tailscale.tailscale.TailscaleStatus], [`TailscalePrefs`][reemote.modules.tailscale.tailscale.TailscalePrefs].
        Early-return gates skip yielding when ``not flags`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``Tailscale preferences already match the requested values``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``TailscaleSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Unlike the proposal's always-yielding set, compare every requested option
    # against TailscalePrefs so repeated deploys are no-ops. tailscale set avoids
    # up's complete-desired-settings requirement. Tuples replace the proposed lists
    # because OperationRequest values must be hashable. Needs sudo/su/doas.
    elevation = {"sudo": ctx.sudo, "su": ctx.su, "doas": ctx.doas}
    status = await ctx.facts.get(TailscaleStatus, **elevation)
    if status.get("backend_state") != "Running":
        raise OperationError(
            f"Tailscale state is {status.get('backend_state', 'Unknown')!r}; "
            "authenticate the node before configuring preferences."
        )
    prefs = await ctx.facts.get(TailscalePrefs, **elevation)
    # Enabling an exit node makes tailscale implicitly advertise both default
    # routes, and debug prefs reports them in AdvertiseRoutes. Compare against the
    # effective post-set value or a combined request would drift forever.
    desired_exit_node = (
        prefs.get("advertise_exit_node", False)
        if advertise_exit_node is None
        else advertise_exit_node
    )
    requested: list[tuple[str, str, Any]] = [
        ("advertise_routes", "advertise-routes", advertise_routes),
        ("advertise_exit_node", "advertise-exit-node", advertise_exit_node),
        ("accept_routes", "accept-routes", accept_routes),
        ("accept_dns", "accept-dns", accept_dns),
        ("shields_up", "shields-up", shields_up),
        ("ssh_enabled", "ssh", ssh),
    ]
    flags: list[str] = []
    changed: list[str] = []
    for key, flag, desired in requested:
        if desired is None:
            continue
        current = prefs.get(key)
        if key == "advertise_routes":
            desired = tuple(sorted(set(desired)))
            if desired_exit_node:
                desired = tuple(sorted({*desired, *_EXIT_NODE_ROUTES}))
            current = tuple(sorted(set(current or [])))
        else:
            desired = bool(desired)
            current = bool(current)
        if desired != current:
            changed.append(key)
            if key == "advertise_routes":
                flags.append(f"--{flag}={','.join(desired)}")
            else:
                flags.append(f"--{flag}={str(desired).lower()}")
    if not flags:
        ctx.reason = "Tailscale preferences already match the requested values"
        return
    ctx.changed = True
    ctx.reason = f"Tailscale preferences differ ({', '.join(changed)}), will update"
    yield TailscaleSetCommand(flags=tuple(flags))


async def ensure_connection_state(
    ctx: OpContext,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure the node is connected to or disconnected from its tailnet.

    Args:
        ctx (OpContext): Execution context for the operation.
        present (bool, optional): True connects with ``tailscale up``; False disconnects with
            ``tailscale down``. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    tailscale up
    tailscale down
    ```

    One connection-state command when the backend state differs.

    Descriptor types yielded on changes: ``TailscaleConnectionCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`TailscaleStatus`][reemote.modules.tailscale.tailscale.TailscaleStatus].
        Early-return gates skip yielding when ``present == running`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``TailscaleConnectionCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Stopped is the daemon's disconnected state. Any non-Running state needs
    # up for present=True; NeedsLogin may require an interactive login, so use
    # ensure_authenticated with a key for unattended first-time setup.
    elevation = {"sudo": ctx.sudo, "su": ctx.su, "doas": ctx.doas}
    status = await ctx.facts.get(TailscaleStatus, **elevation)
    state = status.get("backend_state", "Unknown")
    running = state == "Running"
    if present == running:
        ctx.reason = f"Tailscale already {'connected' if running else 'disconnected'}"
        return
    ctx.changed = True
    action = "up" if present else "down"
    ctx.reason = f"Tailscale is {state}, will {action}"
    yield TailscaleConnectionCommand(action=action)


async def configure_ip_forwarding(
    ctx: OpContext,
    advertise_routes: tuple[str, ...] = (),
    advertise_exit_node: bool = False,
    ipv6: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable Linux kernel forwarding for subnet or exit-node routing.

    Args:
        ctx (OpContext): Execution context for the operation.
        advertise_routes (tuple[str, ...], optional): Routes the node advertises; a
            non-empty tuple enables forwarding. Defaults to ().
        advertise_exit_node (bool, optional): Whether the node is an exit node; True
            enables forwarding. Defaults to False.
        ipv6 (bool, optional): Also reconcile IPv6 forwarding. Pass False on hosts
            with IPv6 disabled, where the forwarding key does not exist and setting it
            would fail. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Runtime sysctl commands only for values that are not enabled.

    Descriptor types yielded on changes: ``SysctlSetCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``Sysctl``.
        Early-return gates skip yielding when ``not advertise_routes and (not advertise_exit_node)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``IP forwarding not needed without advertised routes or an exit node``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``SysctlSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Deliberately runtime-only (the selected design): compose sysctl.setting in
    # a deploy when persistence across reboot is required. Reuse its fact and
    # descriptor rather than introducing a second sysctl implementation.
    if not advertise_routes and not advertise_exit_node:
        ctx.reason = (
            "IP forwarding not needed without advertised routes or an exit node"
        )
        return
    live = await ctx.facts.get(Sysctl)
    settings = [("net.ipv4.ip_forward", 1)]
    if ipv6:
        settings.append(("net.ipv6.conf.all.forwarding", 1))
    changed: list[str] = []
    for key, desired in settings:
        if live.get(key) != desired:
            changed.append(key)
            ctx.changed = True
            yield SysctlSetCommand(key=key, value=str(desired))
    ctx.reason = (
        f"IP forwarding disabled ({', '.join(changed)}), will enable"
        if changed
        else "IPv4 and requested IPv6 forwarding already enabled"
    )


__all__ = [
    "TailscaleAuthUploadCommand",
    "TailscaleAuthenticateCommand",
    "TailscaleConnectionCommand",
    "TailscaleIPs",
    "TailscalePeerCount",
    "TailscalePrefs",
    "TailscalePrefsInfo",
    "TailscaleSetCommand",
    "TailscaleStatus",
    "TailscaleStatusInfo",
    "configure_ip_forwarding",
    "configure_node",
    "ensure_authenticated",
    "ensure_connection_state",
]
