# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# WireGuard facts and operations.
#
# Facts expose live interfaces, public keys, peers and wg-quick service state,
# plus the root-owned configuration text used for idempotent writes. Operations
# install tools, preserve/generate keys, install configuration, sync peer-only
# changes without restarting the tunnel, and manage the systemd unit.
# Configuration and private keys are never included in plans or logs.
#
# Like every namespace, this module imports nothing from its siblings. Package
# installation and sysctl are expressed by descriptors; configuration reads use
# the shared ``remote_files`` SimulatedHost seam.

import hashlib
import io
import ipaddress
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import Host
from ...trace import load_fact

_INTERFACE_RE = re.compile(r"[a-zA-Z0-9_.-]{1,15}\Z")
_PRIVATE_KEY_PLACEHOLDER = "PrivateKey = @REEMOTE_PRIVATE_KEY@"
_PRIVATE_KEY_MISMATCH = "PrivateKey = @REEMOTE_PRIVATE_KEY_MISMATCH@"


def _validate_interface(interface: str) -> None:
    """Run the ``wireguard._validate_interface`` helper.

    Args:
        interface (str): The ``interface`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not _INTERFACE_RE.fullmatch(interface):
        raise ValueError("interface must be a Linux interface name of at most 15 characters")


def _config_path(interface: str, key_dir: str) -> str:
    """Run the ``wireguard._config_path`` helper.

    Args:
        interface (str): The ``interface`` parameter.
        key_dir (str): The ``key_dir`` parameter.
    """
    _validate_interface(interface)
    return f"{key_dir.rstrip('/')}/{interface}.conf"


def _key_path(interface: str, key_dir: str) -> str:
    """Run the ``wireguard._key_path`` helper.

    Args:
        interface (str): The ``interface`` parameter.
        key_dir (str): The ``key_dir`` parameter.
    """
    _validate_interface(interface)
    return f"{key_dir.rstrip('/')}/{interface}.key"


def _spool_path(dest: str) -> str:
    """Run the ``wireguard._spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-wireguard-{digest}/interface.conf"


def _unit(interface: str) -> str:
    """Run the ``wireguard._unit`` helper.

    Args:
        interface (str): The ``interface`` parameter.
    """
    _validate_interface(interface)
    return f"wg-quick@{interface}.service"


class WireguardPeerInfo(TypedDict):
    """``WireguardPeerInfo`` response fields.

    Returned by [`WireguardPeers`][reemote.modules.wireguard.wireguard.WireguardPeers].

    Attributes:
        allowed_ips (list[str]): The peer's allowed IP networks, in dump order;
            empty when the peer has none.
        endpoint (str | None): The peer's ``host:port`` endpoint, or None for ``(none)``.
        persistent_keepalive (int): The keepalive interval in seconds; 0 when
            disabled.
        latest_handshake (int | None): The latest handshake as a Unix timestamp, or
            None when no handshake has completed.
        transfer_rx (int): Bytes received from the peer; 0 when unavailable.
        transfer_tx (int): Bytes sent to the peer; 0 when unavailable.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    allowed_ips: list[str]
    endpoint: str | None
    persistent_keepalive: int
    latest_handshake: int | None
    transfer_rx: int
    transfer_tx: int


@dataclass(frozen=True)
class WireguardPeerConfig:
    """One desired peer, using hashable fields suitable for an operation request.

    """

    public_key: str
    allowed_ips: tuple[str, ...] = ()
    endpoint: str | None = None
    persistent_keepalive: int | None = None


# --- Facts -------------------------------------------------------------------

# Elevated fact commands wrap their complete shell expression in ``sh -c``:
# sudo/doas exec directly, so conditionals, redirects and fallbacks must stay
# inside that shell, while authentication failures must remain outside them.


class WireguardInterfaces:
    """The active WireGuard interface names.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    wg show interfaces 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        No interface means empty output and therefore []. Missing ``wg`` is guarded
          so an uninstalled host reads [].

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # A reemote original based on the WireGuard proposal: ``wg show interfaces``
    # prints one whitespace-separated line. No interface means empty output and
    # therefore []. Missing ``wg`` is guarded so an uninstalled host reads [].
    COMMAND = "sh -c 'wg show interfaces 2>/dev/null || true'"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse the interface listing. Pure and testable.

        """
        return " ".join(output).split()

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[str]:
        interfaces = getattr(host, "wireguard_interfaces", None)
        if interfaces is not None:
            return list(interfaces)
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class WireguardPublicKey:
    """The local public key for an interface, or None when unavailable.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | `'wg0'` |
    | `key_dir` | `str` | Directory holding the interface's private key and configuration files. | `'/etc/wireguard'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    if [ -r <key> ]; then wg pubkey < <key>; else wg show <interface> public-key 2>/dev/null || true; fi
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Deriving with ``wg pubkey`` never changes an existing keypair. The live interface
          fallback covers an interface whose private key is not at the conventional
          path. No private key is returned or logged.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # Deriving with ``wg pubkey`` never changes an existing keypair. The live
    # interface fallback covers an interface whose private key is not at the
    # conventional path. No private key is returned or logged.
    @classmethod
    def command(cls, interface: str = "wg0", key_dir: str = "/etc/wireguard") -> str:
        _validate_interface(interface)
        key = shlex.quote(_key_path(interface, key_dir))
        iface = shlex.quote(interface)
        inner = (
            f"if [ -r {key} ]; then wg pubkey < {key}; "
            f"else wg show {iface} public-key 2>/dev/null || true; fi"
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Return the first non-empty public-key line. Pure and testable.

        """
        return next((line.strip() for line in output if line.strip()), None)

    @classmethod
    async def process(
        cls,
        host: Host,
        interface: str = "wg0",
        key_dir: str = "/etc/wireguard",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        _validate_interface(interface)
        keys = getattr(host, "wireguard_public_keys", None)
        if keys is not None:
            return keys.get(interface)
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(interface, key_dir), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(interface, key_dir))
        return cls.parse(stdout.splitlines())


class WireguardPeers:
    """The live peers of an interface, keyed by public key.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | `'wg0'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    wg show <interface> dump 2>/dev/null || true
    ```

    **Returns:**

    ``dict[str, WireguardPeerInfo]``

    ::: reemote.modules.wireguard.wireguard.WireguardPeerInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The first dump row describes the interface; subsequent eight-column rows
          describe peers, in wireguard-tools' column order: public key, preshared key,
          endpoint, allowed ips, latest handshake, transfer rx, transfer tx, persistent
          keepalive. The redacted preshared-key column is deliberately ignored; no
          malformed/short row raises. ``(none)`` endpoints and zero handshakes are
          normalized to None; empty allowed-ips becomes [].

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # The first dump row describes the interface; subsequent eight-column rows
    # describe peers, in wireguard-tools' column order: public key, preshared
    # key, endpoint, allowed ips, latest handshake, transfer rx, transfer tx,
    # persistent keepalive. The redacted preshared-key column is deliberately
    # ignored; no malformed/short row raises. ``(none)`` endpoints and zero
    # handshakes are normalized to None; empty allowed-ips becomes [].
    @classmethod
    def command(cls, interface: str = "wg0") -> str:
        _validate_interface(interface)
        inner = f"wg show {shlex.quote(interface)} dump 2>/dev/null || true"
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, WireguardPeerInfo]:
        """Parse ``wg show dump`` rows, skipping the interface row. Pure.

        """
        peers: dict[str, WireguardPeerInfo] = {}
        for index, line in enumerate(output):
            fields = line.split("\t")
            if index == 0 or len(fields) < 5:
                continue
            public_key, _preshared_key, endpoint, allowed_ips, handshake = fields[:5]
            rx = fields[5] if len(fields) > 5 else "0"
            tx = fields[6] if len(fields) > 6 else "0"
            keepalive = fields[7] if len(fields) > 7 else "0"
            try:
                handshake_value = int(handshake) or None
                rx_value, tx_value = int(rx), int(tx)
                keepalive_value = int(keepalive)
            except ValueError:
                continue
            peers[public_key] = WireguardPeerInfo(
                allowed_ips=allowed_ips.split(",") if allowed_ips else [],
                endpoint=None if endpoint in {"(none)", ""} else endpoint,
                persistent_keepalive=keepalive_value,
                latest_handshake=handshake_value,
                transfer_rx=rx_value,
                transfer_tx=tx_value,
            )
        return peers

    @classmethod
    async def process(
        cls,
        host: Host,
        interface: str = "wg0",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, WireguardPeerInfo]:
        _validate_interface(interface)
        peers = getattr(host, "wireguard_peers", None)
        if peers is not None:
            return {
                key: WireguardPeerInfo(
                    allowed_ips=list(value.get("allowed_ips", [])),
                    endpoint=value.get("endpoint"),
                    persistent_keepalive=value.get("persistent_keepalive", 0),
                    latest_handshake=value.get("latest_handshake"),
                    transfer_rx=value.get("transfer_rx", 0),
                    transfer_tx=value.get("transfer_tx", 0),
                )
                for key, value in peers.get(interface, {}).items()
            }
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(interface), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(interface))
        return cls.parse(stdout.splitlines())


class WireguardServiceState:
    """The runtime and boot state of ``wg-quick@<interface>.service``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | `'wg0'` |

    **Commands:**

    ```bash
    systemctl is-active wg-quick@<interface>.service 2>/dev/null || true
    systemctl is-enabled wg-quick@<interface>.service 2>/dev/null || true
    ```

    **Returns:**

    ``dict[str, bool | str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport.
    """

    active: bool
    enabled: bool
    enablement: str

    @classmethod
    def command(cls, interface: str = "wg0") -> str:
        unit = shlex.quote(_unit(interface))
        return (
            f"systemctl is-active {unit} 2>/dev/null || true; "
            f"systemctl is-enabled {unit} 2>/dev/null || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, bool | str]:
        """Parse active/enabled rows. Pure and testable.

        """
        lines = [line.strip() for line in output]
        enablement = lines[1] if len(lines) > 1 else ""
        return {
            "active": bool(lines and lines[0] == "active"),
            "enabled": enablement == "enabled",
            "enablement": enablement,
        }

    @classmethod
    async def process(
        cls, host: Host, interface: str = "wg0"
    ) -> dict[str, bool | str]:
        _validate_interface(interface)
        states = getattr(host, "wireguard_service_states", None)
        if states is not None:
            state = states.get(interface)
            if state is None:
                return {"active": False, "enabled": False, "enablement": "disabled"}
            enablement = state.get(
                "enablement", "enabled" if state["enabled"] else "disabled"
            )
            return {
                "active": state["active"],
                "enabled": enablement == "enabled",
                "enablement": enablement,
            }
        stdout = await host.run_shell(cls.command(interface))
        return cls.parse(stdout.splitlines())


class WireguardConfig:
    """The raw WireGuard interface configuration, or None when absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | `'wg0'` |
    | `key_dir` | `str` | Directory holding the interface's private key and configuration files. | `'/etc/wireguard'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    The returned text includes the private key. Treat it as a secret: do not print it,
      serialize it into reports, or write it to an unprotected file.

    **Commands:**

    ```bash
    if [ -e <path> ]; then printf '#reemote-wireguard-config\\n'; cat -- <path>; fi
    sudo sh -c <command>    # flagged sudo/su/doas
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
        The marker distinguishes an existing empty file from a missing one. The read
          follows the request's privilege because the managed file is 0600.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # The marker distinguishes an existing empty file from a missing one. The
    # read follows the request's privilege because the managed file is 0600.
    MARKER = "#reemote-wireguard-config"

    @classmethod
    def command(cls, interface: str = "wg0", key_dir: str = "/etc/wireguard") -> str:
        path = shlex.quote(_config_path(interface, key_dir))
        inner = f"if [ -e {path} ]; then printf '{cls.MARKER}\\n'; cat -- {path}; fi"
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: str) -> str | None:
        """Remove the existence marker. Pure and testable.

        """
        prefix = f"{cls.MARKER}\n"
        return output[len(prefix) :] if output.startswith(prefix) else None

    @classmethod
    async def process(
        cls,
        host: Host,
        interface: str = "wg0",
        key_dir: str = "/etc/wireguard",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        _validate_interface(interface)
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(_config_path(interface, key_dir))
            return data.decode("utf-8") if data is not None else None
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(interface, key_dir), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(interface, key_dir), check=True)
        return cls.parse(stdout)


class _WireguardConfigTemplate(WireguardConfig):
    """Read config with the private key masked, checking it against the key file.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | `'wg0'` |
    | `key_dir` | `str` | Directory holding the interface's private key and configuration files. | `'/etc/wireguard'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Only a matching key becomes the template placeholder. Missing or changed keys
      produce a different marker so configuration reconciliation sees drift. The real
      transport performs this comparison on the target, not the controller.

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, interface: str = "wg0", key_dir: str = "/etc/wireguard") -> str:
        path = shlex.quote(_config_path(interface, key_dir))
        key = shlex.quote(_key_path(interface, key_dir))
        script = (
            'BEGIN { getline key < ENVIRON["REEMOTE_WG_KEY"] } '
            '/^[[:space:]]*PrivateKey[[:space:]]*=/ { '
            'value = $0; sub(/^[^=]*=[[:space:]]*/, "", value); '
            'sub(/[[:space:]]*$/, "", value); '
            'if (key != "" && value == key) '
            f'print "{_PRIVATE_KEY_PLACEHOLDER}"; '
            f'else print "{_PRIVATE_KEY_MISMATCH}"; next }} '
            '{ print }'
        )
        inner = (
            f"if [ -e {path} ]; then printf '{cls.MARKER}\\n'; "
            f"REEMOTE_WG_KEY={key} awk {shlex.quote(script)} {path}; fi"
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(
        cls,
        host: Host,
        interface: str = "wg0",
        key_dir: str = "/etc/wireguard",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        _validate_interface(interface)
        remote = getattr(host, "remote_files", None)
        if remote is None:
            return await super().process(
                host, interface, key_dir, sudo=sudo, su=su, doas=doas
            )
        data = remote.get(_config_path(interface, key_dir))
        if data is None:
            return None
        key = remote.get(_key_path(interface, key_dir), b"").decode().rstrip("\n")
        lines = []
        for line in data.decode().splitlines():
            if re.match(r"\s*PrivateKey\s*=", line):
                matches = bool(key) and line.split("=", 1)[1].strip() == key
                line = _PRIVATE_KEY_PLACEHOLDER if matches else _PRIVATE_KEY_MISMATCH
            lines.append(line)
        return "".join(f"{line}\n" for line in lines)


def _has_numeric_endpoint(endpoint: str | None) -> bool:
    """Run the ``wireguard._has_numeric_endpoint`` helper.

    Args:
        endpoint (str | None): The ``endpoint`` parameter.
    """
    if endpoint is None:
        return True
    host = endpoint.rsplit(":", 1)[0].strip("[]")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _metadata_matches(metadata: dict[str, Any]) -> bool:
    """Run the ``wireguard._metadata_matches`` helper.

    Args:
        metadata (dict[str, Any]): The ``metadata`` parameter.
    """
    return (
        metadata.get("owner") == 0
        and metadata.get("group") == 0
        and metadata.get("mode") == 0o600
    )


class _WireguardInstalled:
    """Whether both WireGuard userspace tools are available.

    **Commands:**

    ```bash
    command -v wg >/dev/null 2>&1 && command -v wg-quick >/dev/null 2>&1 && printf yes || true
    ```

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """

    COMMAND = "command -v wg >/dev/null 2>&1 && command -v wg-quick >/dev/null 2>&1 && printf yes || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        return any(line.strip() == "yes" for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        installed = getattr(host, "wireguard_installed", None)
        if installed is not None:
            return installed
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _WireguardForwarding:
    """Whether IPv4 forwarding is enabled in the running kernel.

    **Commands:**

    ```bash
    sysctl -n net.ipv4.ip_forward 2>/dev/null || true
    ```

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
    """

    COMMAND = "sysctl -n net.ipv4.ip_forward 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        return any(line.strip() == "1" for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        forwarding = getattr(host, "wireguard_ip_forward", None)
        if forwarding is not None:
            return forwarding
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _WireguardFileMetadata:
    """Existence, numeric ownership and mode of one managed file.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the managed file whose existence, ownership and mode are probed. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``dict[str, Any]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        inner = (
            f"if [ -e {quoted} ]; then printf 'present\n'; "
            f"stat -c '%u %g %a' {quoted} 2>/dev/null || true; "
            "else printf 'absent\n'; fi"
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any]:
        lines = list(output)
        result: dict[str, Any] = {"exists": bool(lines and lines[0].strip() == "present")}
        if result["exists"] and len(lines) > 1:
            fields = lines[1].split()
            if len(fields) == 3:
                result.update(owner=int(fields[0]), group=int(fields[1]), mode=int(fields[2], 8))
        return result

    @classmethod
    async def process(
        cls, host: Host, path: str,
        sudo: bool = False, su: bool = False, doas: bool = False,
    ) -> dict[str, Any]:
        existing = getattr(host, "existing_files", None)
        stats = getattr(host, "file_stats", None)
        remote = getattr(host, "remote_files", None)
        if existing is not None and stats is not None and remote is not None:
            exists = path in existing or path in remote
            result: dict[str, Any] = {"exists": exists}
            if exists and isinstance(stats.get(path), dict):
                stat = stats[path]
                result.update(
                    owner=0 if stat.get("user") in {"root", 0} else stat.get("user"),
                    group=0 if stat.get("group") in {"root", 0} else stat.get("group"),
                    mode=int(stat["mode"], 8) if isinstance(stat.get("mode"), str) else stat.get("mode"),
                )
            return result
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(path), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(path), check=True)
        return cls.parse(stdout.splitlines())


class _WireguardKeyFile:
    """Whether a private key file exists, is valid and has secure metadata.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | <em>required</em> |
    | `key_dir` | `str` | Directory holding the interface's private key and configuration files. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | <em>required</em> |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | <em>required</em> |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | <em>required</em> |

    **Returns:**

    ``dict[str, Any]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, interface: str, key_dir: str) -> str:
        key = shlex.quote(_key_path(interface, key_dir))
        inner = (
            f"if [ -e {key} ]; then printf 'present\\n'; "
            f"stat -c '%u %g %a' {key} 2>/dev/null || true; "
            f"if public=$(wg pubkey < {key} 2>/dev/null) && [ -n \"$public\" ]; "
            "then printf 'valid\\n'; else printf 'invalid\\n'; fi; "
            "else printf 'absent\\n'; fi"
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any]:
        lines = list(output)
        result = _WireguardFileMetadata.parse(lines)
        result["valid"] = bool(result["exists"] and lines and lines[-1].strip() == "valid")
        return result

    @classmethod
    async def process(
        cls,
        host: Host,
        interface: str,
        key_dir: str,
        sudo: bool,
        su: bool,
        doas: bool,
    ) -> dict[str, Any]:
        existing = getattr(host, "existing_files", None)
        remote = getattr(host, "remote_files", None)
        if existing is not None and remote is not None:
            result = await load_fact(
                _WireguardFileMetadata, host, _key_path(interface, key_dir)
            )
            data = remote.get(_key_path(interface, key_dir))
            result["valid"] = bool(result["exists"] and data)
            if result["valid"]:
                keys = getattr(host, "wireguard_public_keys", None)
                if keys is not None:
                    keys.setdefault(interface, hashlib.sha256(data).hexdigest())
            return result
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(interface, key_dir), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(interface, key_dir), check=True)
        return cls.parse(stdout.splitlines())


class _WireguardPeerConfigChecksum:
    """Checksum recorded after successfully applying hostname-bearing peers.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `interface` | `str` | WireGuard interface name, validated as a Linux interface name of at most 15 characters. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | <em>required</em> |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | <em>required</em> |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | <em>required</em> |

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, interface: str) -> str:
        _validate_interface(interface)
        path = shlex.quote(f"/var/lib/reemote/wireguard/{interface}.peer-sha256")
        inner = f"if [ -e {path} ]; then cat -- {path}; fi"
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(
        cls, host: Host, interface: str, sudo: bool, su: bool, doas: bool
    ) -> str | None:
        checksums = getattr(host, "wireguard_peer_config_checksums", None)
        if checksums is not None:
            return checksums.get(interface)
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(interface), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(interface), check=True)
        return stdout.strip() or None


def _parse_config_peers(text: str | None) -> dict[str, WireguardPeerConfig]:
    """Parse the configurable peer fields from wg-quick configuration text.

    Args:
        text (str | None): The ``text`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    peers: dict[str, WireguardPeerConfig] = {}
    fields: dict[str, str] = {}

    def finish() -> None:
        public_key = fields.get("publickey", "")
        if not public_key:
            return
        if "presharedkey" in fields:
            raise ValueError(
                "WireGuard preshared keys are not supported: wg dump redacts them, "
                "so peer synchronization cannot verify their state safely"
            )
        peers[public_key] = WireguardPeerConfig(
            public_key=public_key,
            allowed_ips=tuple(
                value.strip() for value in fields.get("allowedips", "").split(",") if value.strip()
            ),
            endpoint=fields.get("endpoint") or None,
            persistent_keepalive=(
                int(fields["persistentkeepalive"])
                if fields.get("persistentkeepalive", "").isdigit()
                else None
            ),
        )

    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if line.startswith("[") and line.endswith("]"):
            finish()
            fields = {}
        elif "=" in line and not line.startswith(("#", ";")):
            key, value = line.split("=", 1)
            fields[key.strip().lower()] = value.strip()
    finish()
    return peers


def _render_config(
    interface: str,
    address: str | tuple[str, ...] | None,
    listen_port: int | None,
    mtu: int | None,
    peers: tuple[WireguardPeerConfig, ...],
    key_dir: str,
) -> str:
    """Run the ``wireguard._render_config`` helper.

    Args:
        interface (str): The ``interface`` parameter.
        address (str | tuple[str, ...] | None): The ``address`` parameter.
        listen_port (int | None): The ``listen_port`` parameter.
        mtu (int | None): The ``mtu`` parameter.
        peers (tuple[WireguardPeerConfig, ...]): The ``peers`` parameter.
        key_dir (str): The ``key_dir`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    addresses = (address,) if isinstance(address, str) else tuple(address or ())
    values = [*addresses, *(peer.public_key for peer in peers)]
    values.extend(
        value
        for peer in peers
        for value in (*peer.allowed_ips, peer.endpoint or "")
    )
    if any("\n" in value or "\r" in value for value in values):
        raise ValueError("WireGuard configuration values must be single-line")
    if listen_port is not None and not 1 <= listen_port <= 65535:
        raise ValueError("listen_port must be between 1 and 65535")
    if mtu is not None and not 68 <= mtu <= 65535:
        raise ValueError("mtu must be between 68 and 65535")
    lines = ["[Interface]"]
    lines.extend(f"Address = {value}" for value in addresses)
    _validate_interface(interface)
    lines.append(_PRIVATE_KEY_PLACEHOLDER)
    if listen_port is not None:
        lines.append(f"ListenPort = {listen_port}")
    if mtu is not None:
        lines.append(f"MTU = {mtu}")
    for peer in peers:
        lines.extend(["", "[Peer]", f"PublicKey = {peer.public_key}"])
        if peer.allowed_ips:
            lines.append(f"AllowedIPs = {', '.join(peer.allowed_ips)}")
        if peer.endpoint is not None:
            lines.append(f"Endpoint = {peer.endpoint}")
        if peer.persistent_keepalive is not None:
            lines.append(f"PersistentKeepalive = {peer.persistent_keepalive}")
    return "\n".join(lines) + "\n"


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class WireguardInstallCommand(Command):
    """Install WireGuard tools with apt-get, dnf, or apk.

    Yielded by [`install_wireguard`][reemote.modules.wireguard.wireguard.install_wireguard] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        return (
            "sh -c 'if command -v apt-get >/dev/null 2>&1; then "
            "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y "
            "wireguard wireguard-tools; elif command -v dnf >/dev/null 2>&1; then "
            "dnf install -y wireguard-tools; elif command -v apk >/dev/null 2>&1; "
            "then apk add --no-cache wireguard-tools; else exit 127; fi'"
        )


@dataclass(frozen=True)
class WireguardForwardingCommand(Command):
    """Enable IPv4 forwarding in the running kernel.

    Yielded by [`install_wireguard`][reemote.modules.wireguard.wireguard.install_wireguard] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        return "sysctl -w net.ipv4.ip_forward=1"


@dataclass(frozen=True)
class WireguardKeypairCommand(Command):
    """Generate an absent private key without replacing an existing keypair.

    Yielded by [`ensure_keypair`][reemote.modules.wireguard.wireguard.ensure_keypair] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``interface``, ``key_dir``.
    """

    interface: str
    key_dir: str = "/etc/wireguard"

    def shell(self) -> str:
        key_path = _key_path(self.interface, self.key_dir)
        path = shlex.quote(key_path)
        raw_parent = str(PurePosixPath(key_path).parent)
        parent = shlex.quote(raw_parent)
        template = shlex.quote(f"{raw_parent}/.{self.interface}.key.XXXXXX")
        # A same-directory hard link publishes the complete file atomically and
        # fails rather than replacing a concurrently installed key. BusyBox and
        # GNU ln share this no-replace behaviour.
        inner = (
            f"mkdir -p {parent} && umask 077 && "
            f"tmp=$(mktemp {template}) || exit 1; "
            "trap 'rm -f -- \"$tmp\"' EXIT HUP INT TERM; "
            "wg genkey > \"$tmp\" && chown 0:0 \"$tmp\" && chmod 0600 \"$tmp\" || exit 1; "
            f"if ln -- \"$tmp\" {path}; then :; "
            f"elif [ -e {path} ] || [ -L {path} ]; then :; else exit 1; fi"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class WireguardMetadataCommand(Command):
    """Reconcile root ownership and mode without changing file contents.

    Yielded by [`ensure_keypair`][reemote.modules.wireguard.wireguard.ensure_keypair] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        path = shlex.quote(self.path)
        return f"sh -c {shlex.quote(f'chown root:root {path} && chmod 0600 {path}')}"


@dataclass(frozen=True)
class WireguardConfigUploadCommand(TransferCommand):
    """Spool a WireGuard configuration template containing no private key.

    Yielded by [`configure_interface`][reemote.modules.wireguard.wireguard.configure_interface] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <wireguard config> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        dest = shlex.quote(self.dest)
        prepare = (
            f"if [ -e {parent} ] || [ -L {parent} ]; then "
            f"test -d {parent} && test ! -L {parent} && "
            f"test \"$(stat -c %u {parent})\" = \"$(id -u)\" && "
            f"test \"$(stat -c %a {parent})\" = 700; "
            f"else umask 077 && mkdir -m 0700 {parent}; fi && test ! -L {dest}"
        )
        await host.run_shell(prepare, check=True)
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class WireguardConfigInstallCommand(Command):
    """Insert the target's private key and atomically install mode ``0600``.

    The spool contains only a placeholder. The secret is read and validated on the
      target, then written into a private temporary file beside the destination. A
      failed read, validation or install leaves the previous configuration intact.

    Yielded by [`configure_interface`][reemote.modules.wireguard.wireguard.configure_interface] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str
    dest: str

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        path = PurePosixPath(self.dest)
        parent = shlex.quote(str(path.parent))
        key = shlex.quote(str(path.with_suffix(".key")))
        template = shlex.quote(str(path.parent / f".{path.name}.XXXXXX"))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        placeholder = shlex.quote(_PRIVATE_KEY_PLACEHOLDER)
        inner = (
            f"umask 077; key=$(cat -- {key}) || exit 1; "
            "printf '%s\\n' \"$key\" | wg pubkey >/dev/null 2>&1 || "
            "{ printf 'Invalid WireGuard private key\\n' >&2; exit 1; }; "
            f"mkdir -p {parent} && tmp=$(mktemp {template}) || exit 1; "
            "trap 'rm -f -- \"$tmp\"' EXIT; trap 'exit 1' HUP INT TERM; "
            "count=0; while IFS= read -r line; do "
            f"if [ \"$line\" = {placeholder} ]; then "
            "count=$((count + 1)); printf 'PrivateKey = %s\\n' \"$key\" || exit 1; "
            "else printf '%s\\n' \"$line\" || exit 1; fi; "
            f"done < {spool} > \"$tmp\" || exit 1; "
            "[ \"$count\" -eq 1 ] || exit 1; "
            "chown root:root \"$tmp\" && chmod 0600 \"$tmp\" && "
            f"mv -f -- \"$tmp\" {dest} && rm -rf -- {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class WireguardConfigRemoveCommand(Command):
    """Remove an interface configuration, preserving its private key.

    Yielded by [`configure_interface`][reemote.modules.wireguard.wireguard.configure_interface] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f -- {shlex.quote(self.path)}"


@dataclass(frozen=True)
class WireguardSyncPeersCommand(Command):
    """Apply peer changes with ``wg syncconf`` without restarting the tunnel.

    Yielded by [`sync_peers`][reemote.modules.wireguard.wireguard.sync_peers] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``interface``, ``key_dir``.
    """

    interface: str
    key_dir: str = "/etc/wireguard"

    def shell(self) -> str:
        interface = shlex.quote(self.interface)
        raw_config = _config_path(self.interface, self.key_dir)
        config = shlex.quote(raw_config)
        # Process substitution is not POSIX sh. mktemp plus explicit cleanup
        # works under sudo sh -c and preserves wg-quick strip's exit status.
        # The template is anchored beside the configuration instead of using a
        # bare mktemp and $TMPDIR: Ubuntu ships an AppArmor profile confining
        # the wg binary itself, and that profile denies wg the world temp
        # directories -- even at fsuid 0, so sudo cannot answer it and the only
        # symptom is a bare "fopen: Permission denied". Anchoring matches
        # WireguardKeypairCommand and WireguardConfigInstallCommand, and the
        # hidden name carries no .conf suffix so wg-quick's glob, which is what
        # picks up interface configurations, never reads the strip output.
        template = shlex.quote(
            f"{PurePosixPath(raw_config).parent}/.{self.interface}.sync.XXXXXX"
        )
        marker_dir = "/var/lib/reemote/wireguard"
        marker = shlex.quote(f"{marker_dir}/{self.interface}.peer-sha256")
        inner = (
            f"tmp=$(mktemp {template}) && {{ wg-quick strip {config} > \"$tmp\" && "
            f"wg syncconf {interface} \"$tmp\" && "
            f"mkdir -p {shlex.quote(marker_dir)} && "
            f"sha256sum {config} | cut -d ' ' -f 1 > {marker}.tmp && "
            f"chown 0:0 {marker}.tmp && chmod 0600 {marker}.tmp && "
            f"mv -- {marker}.tmp {marker}; }}; "
            "status=$?; rm -f \"$tmp\"; exit $status"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class WireguardServiceCommand(Command):
    """One systemd action for a wg-quick interface unit.

    Yielded by [`manage_service`][reemote.modules.wireguard.wireguard.manage_service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``interface``, ``action``.
    """

    interface: str
    action: str

    def shell(self) -> str:
        if self.action not in {"enable", "disable", "start", "stop", "restart"}:
            raise ValueError(f"unsupported WireGuard service action: {self.action}")
        return f"systemctl {self.action} {shlex.quote(_unit(self.interface))}"


async def install_wireguard(
    ctx: OpContext,
    ip_forward: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install WireGuard userspace tools and optionally enable IP forwarding.

    Args:
        ctx (OpContext): Execution context for the operation.
        ip_forward (bool, optional): Enable IPv4 forwarding for routing or hub use.
            Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    sysctl -w net.ipv4.ip_forward=1
    ```

    Package installation and forwarding commands when needed.

    Descriptor types yielded on changes: ``WireguardInstallCommand``, ``WireguardForwardingCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_WireguardInstalled``, ``_WireguardForwarding``.
        Descriptors are constructed in code order (``WireguardInstallCommand`` then ``WireguardForwardingCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # A reemote original: package managers are selected on the target because
    # namespaces cannot call sibling operations. Only missing tools or disabled
    # forwarding produce commands. Flag the request sudo=True.
    reasons: list[str] = []
    if not await ctx.facts.get(_WireguardInstalled):
        ctx.changed = True
        reasons.append("WireGuard tools not installed, will install")
        yield WireguardInstallCommand()
    else:
        reasons.append("WireGuard tools already installed")
    if ip_forward:
        if not await ctx.facts.get(_WireguardForwarding):
            ctx.changed = True
            reasons.append("IPv4 forwarding disabled, will enable")
            yield WireguardForwardingCommand()
        else:
            reasons.append("IPv4 forwarding already enabled")
    ctx.reason = "; ".join(reasons)


async def ensure_keypair(
    ctx: OpContext,
    interface: str = "wg0",
    key_dir: str = "/etc/wireguard",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create an interface private key only when its key file is absent.

    Args:
        ctx (OpContext): Execution context for the operation.
        interface (str, optional): WireGuard interface name. Defaults to 'wg0'.
        key_dir (str, optional): Directory holding interface keys and config.
            Defaults to '/etc/wireguard'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A root-owned key-generation command when the key is absent.

    Descriptor types yielded on changes: ``WireguardKeypairCommand``, ``WireguardMetadataCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_WireguardKeyFile``, [`WireguardPublicKey`][reemote.modules.wireguard.wireguard.WireguardPublicKey].
        Early-return gates skip yielding when ``key['exists']`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``WireguardKeypairCommand`` then ``WireguardMetadataCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # The private-key file is authoritative: a live public key can exist while
    # that file is missing, in which case generating a different key is unsafe.
    # Flag the request sudo=True.
    _validate_interface(interface)
    path = _key_path(interface, key_dir)
    key = await ctx.facts.get(
        _WireguardKeyFile,
        interface,
        key_dir,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    if key["exists"]:
        if not key["valid"]:
            raise ValueError(f"{path} exists but is not a valid WireGuard private key")
        if not _metadata_matches(key):
            ctx.changed = True
            ctx.reason = f"{path} metadata differs, will enforce root:root 0600"
            yield WireguardMetadataCommand(path)
        else:
            ctx.reason = f"{path} keypair already exists with secure metadata"
        return
    public_key = await ctx.facts.get(
        WireguardPublicKey,
        interface,
        key_dir,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    if public_key is not None:
        raise ValueError(
            f"{interface} has a live public key but {path} is absent; "
            "refusing to generate a different private key"
        )
    ctx.changed = True
    ctx.reason = f"{path} absent, will generate"
    yield WireguardKeypairCommand(interface=interface, key_dir=key_dir)


async def configure_interface(
    ctx: OpContext,
    interface: str = "wg0",
    address: str | tuple[str, ...] | None = None,
    listen_port: int | None = None,
    mtu: int | None = None,
    peers: tuple[WireguardPeerConfig, ...] = (),
    key_dir: str = "/etc/wireguard",
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage one WireGuard interface's root-owned wg-quick configuration.

    Run ``ensure_keypair`` first. ``PrivateKey`` in a wg-quick configuration requires the base64 key
      itself, not its filename. Only a secret-free template is uploaded; the elevated
      installer reads ``<key_dir>/<interface>.key`` on the target, validates it with ``wg pubkey``, and atomically
      publishes the complete configuration as ``root:root`` mode ``0600``. Failures preserve
      the previous configuration. Reconciliation masks the key on the target while
      checking it against the authoritative key file, so key drift is repaired without
      returning private material to the controller. Existing filename-based
      configurations are repaired automatically. Plans and logs contain no key.

    Args:
        ctx (OpContext): Execution context for the operation.
        interface (str, optional): WireGuard interface name. Defaults to 'wg0'.
        address (str | tuple[str, ...] | None, optional): Interface address or
            addresses. Defaults to None.
        listen_port (int | None, optional): UDP listen port. Defaults to None.
        mtu (int | None, optional): Interface MTU. Defaults to None.
        peers (tuple[WireguardPeerConfig, ...], optional): Desired peers. Defaults
            to ().
        key_dir (str, optional): Directory holding keys and configuration. Defaults
            to '/etc/wireguard'.
        present (bool, optional): Install the configuration or remove it. Defaults
            to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    wg pubkey
    ```

    An unprivileged spool upload followed by an elevated install, or a removal command
      when absent.

    Descriptor types yielded on changes: ``WireguardConfigUploadCommand``, ``WireguardConfigInstallCommand``, ``WireguardConfigRemoveCommand``, ``WireguardMetadataCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_WireguardConfigTemplate``, ``_WireguardFileMetadata``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``WireguardConfigUploadCommand`` then ``WireguardConfigInstallCommand`` then ``WireguardConfigRemoveCommand``
          then ``WireguardMetadataCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # Reemote original: deterministic rendering and byte comparison make this
    # idempotent. Addresses and peers are immutable tuples so requests stay
    # hashable across phases. Flag sudo=True.
    _validate_interface(interface)
    path = _config_path(interface, key_dir)
    current = await ctx.facts.get(
        _WireguardConfigTemplate,
        interface,
        key_dir,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    if not present:
        if current is None:
            ctx.reason = f"{path} already absent"
        else:
            ctx.changed = True
            ctx.reason = f"{path} present, will remove"
            yield WireguardConfigRemoveCommand(path=path)
        return
    content = _render_config(interface, address, listen_port, mtu, peers, key_dir)
    metadata = await ctx.facts.get(
        _WireguardFileMetadata, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if current == content:
        if current is not None and not _metadata_matches(metadata):
            ctx.changed = True
            ctx.reason = f"{path} metadata differs, will enforce root:root 0600"
            yield WireguardMetadataCommand(path)
        else:
            ctx.reason = f"{path} already up to date"
        return
    ctx.changed = True
    ctx.reason = f"{path} absent or differs, will install"
    spool = _spool_path(path)
    yield WireguardConfigUploadCommand(content=content, dest=spool)
    yield WireguardConfigInstallCommand(spool=spool, dest=path)


async def sync_peers(
    ctx: OpContext,
    interface: str = "wg0",
    key_dir: str = "/etc/wireguard",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply configurable peer drift to an active interface without a restart.

    Args:
        ctx (OpContext): Execution context for the operation.
        interface (str, optional): Active WireGuard interface. Defaults to 'wg0'.
        key_dir (str, optional): Directory holding interface configuration. Defaults
            to '/etc/wireguard'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    One live peer synchronization command when peer state differs.

    Descriptor types yielded on changes: ``WireguardSyncPeersCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`WireguardInterfaces`][reemote.modules.wireguard.wireguard.WireguardInterfaces], [`WireguardConfig`][reemote.modules.wireguard.wireguard.WireguardConfig], [`WireguardPeers`][reemote.modules.wireguard.wireguard.WireguardPeers], ``_WireguardPeerConfigChecksum``.
        Early-return gates skip yielding when ``interface not in interfaces`` or ``text is None`` or ``live_state == desired`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``WireguardSyncPeersCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Interface-level changes (address, MTU, listen port) still require a
    # wg-quick restart; this operation deliberately compares peer fields only.
    # Flag sudo=True. The config read may raise CommandError on a real host if
    # its 0600 file cannot be read by the resolved identity.
    _validate_interface(interface)
    interfaces = await ctx.facts.get(
        WireguardInterfaces, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if interface not in interfaces:
        ctx.reason = f"{interface} inactive, no peers to sync"
        return
    text = await ctx.facts.get(
        WireguardConfig,
        interface,
        key_dir,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    if text is None:
        ctx.reason = f"{interface} configuration absent, no peers to sync"
        return
    live = await ctx.facts.get(
        WireguardPeers, interface, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    desired = {
        key: WireguardPeerConfig(
            public_key=key,
            allowed_ips=tuple(sorted(value.allowed_ips)),
            endpoint=value.endpoint,
            persistent_keepalive=value.persistent_keepalive or 0,
        )
        for key, value in _parse_config_peers(text).items()
    }
    live_state = _peer_state(live)
    # wg dump reports resolved numeric endpoints. A checksum written after a
    # successful sync proves which hostname-bearing config was applied; without
    # it, comparing a hostname to an IP would force a sync on every deploy.
    if any(not _has_numeric_endpoint(peer.endpoint) for peer in desired.values()):
        checksum = await ctx.facts.get(
            _WireguardPeerConfigChecksum, interface,
            sudo=ctx.sudo, su=ctx.su, doas=ctx.doas,
        )
        if checksum == hashlib.sha256(text.encode()).hexdigest():
            for key, peer in desired.items():
                if key in live_state and not _has_numeric_endpoint(peer.endpoint):
                    desired[key] = WireguardPeerConfig(
                        public_key=key,
                        allowed_ips=peer.allowed_ips,
                        endpoint=live_state[key].endpoint,
                        persistent_keepalive=peer.persistent_keepalive,
                    )
    if live_state == desired:
        ctx.reason = f"{interface} peers already up to date"
        return
    ctx.changed = True
    ctx.reason = f"{interface} peers differ, will sync without restarting"
    yield WireguardSyncPeersCommand(interface=interface, key_dir=key_dir)


def _peer_state(
    live: dict[str, WireguardPeerInfo],
) -> dict[str, WireguardPeerConfig]:
    """Run the ``wireguard._peer_state`` helper.

    Args:
        live (dict[str, WireguardPeerInfo]): The ``live`` parameter.
    """
    return {
        key: WireguardPeerConfig(
            public_key=key,
            allowed_ips=tuple(sorted(value["allowed_ips"])),
            endpoint=value["endpoint"],
            persistent_keepalive=value["persistent_keepalive"] or 0,
        )
        for key, value in live.items()
    }


async def manage_service(
    ctx: OpContext,
    interface: str = "wg0",
    enabled: bool = True,
    running: bool = True,
    restarted: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the systemd service for a WireGuard interface.

    Args:
        ctx (OpContext): Execution context for the operation.
        interface (str, optional): WireGuard interface name. Defaults to 'wg0'.
        enabled (bool, optional): Enable the unit at boot. Defaults to True.
        running (bool, optional): Start or stop the interface. Defaults to True.
        restarted (bool, optional): Restart an already running interface. Defaults
            to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Only the start/stop, enable/disable, or restart commands required to reach the
      requested state.

    Descriptor types yielded on changes: ``WireguardServiceCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`WireguardServiceState`][reemote.modules.wireguard.wireguard.WireguardServiceState].
        Descriptors are constructed in code order (``WireguardServiceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Start precedes enable, matching systemd.service's established ordering.
    # Restart is deliberately non-idempotent and only applies while running.
    # Flag sudo=True.
    _validate_interface(interface)
    if restarted and not running:
        raise ValueError("restarted requires running=True")
    state = await ctx.facts.get(WireguardServiceState, interface)
    reasons: list[str] = []
    if restarted:
        if state["active"]:
            ctx.changed = True
            reasons.append(f"{interface} active, will restart")
            yield WireguardServiceCommand(interface=interface, action="restart")
        else:
            reasons.append(f"{interface} inactive, will start instead of restart")
            yield WireguardServiceCommand(interface=interface, action="start")
            ctx.changed = True
    elif running and not state["active"]:
        ctx.changed = True
        reasons.append(f"{interface} inactive, will start")
        yield WireguardServiceCommand(interface=interface, action="start")
    elif not running and state["active"]:
        ctx.changed = True
        reasons.append(f"{interface} active, will stop")
        yield WireguardServiceCommand(interface=interface, action="stop")
    else:
        reasons.append(f"{interface} already {'active' if running else 'inactive'}")
    if state["enabled"] != enabled:
        ctx.changed = True
        reasons.append(f"{interface} boot state differs, will {'enable' if enabled else 'disable'}")
        yield WireguardServiceCommand(
            interface=interface, action="enable" if enabled else "disable"
        )
    else:
        reasons.append(f"{interface} already {'enabled' if enabled else 'disabled'}")
    ctx.reason = "; ".join(reasons)


__all__ = [
    "WireguardConfig",
    "WireguardConfigInstallCommand",
    "WireguardConfigRemoveCommand",
    "WireguardConfigUploadCommand",
    "WireguardForwardingCommand",
    "WireguardInstallCommand",
    "WireguardInterfaces",
    "WireguardKeypairCommand",
    "WireguardMetadataCommand",
    "WireguardPeerConfig",
    "WireguardPeerInfo",
    "WireguardPeers",
    "WireguardPublicKey",
    "WireguardServiceCommand",
    "WireguardServiceState",
    "WireguardSyncPeersCommand",
    "configure_interface",
    "ensure_keypair",
    "install_wireguard",
    "manage_service",
    "sync_peers",
]
