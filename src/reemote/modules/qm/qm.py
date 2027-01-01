# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Proxmox VE virtual machine management through the node's own command-line tools:
# ``qm`` (from the ``qemu-server`` package) for guests and ``pvesh`` for the cluster
# REST API.
#
# The seven facts read the cluster's guest inventory and the node this host is, then one
# guest's runtime status, its effective configuration, the lock that configuration
# reports, its snapshot list and the cluster's next free VMID. The inventory is the
# cluster resource listing rather than ``qm list``, which answers for the local node
# alone: a VMID that lives on another node has to be seen, because ``qm create`` would
# refuse it, and refused, because every ``qm`` command below acts on the node it runs
# on. ``qm`` and ``pvesh`` both talk to the local PGD socket as the invoking user, so a
# non-root login needs ``sudo=True`` (or the inventory's ``su``/``doas`` equivalent) for
# every fact and operation here.
#
# Because every operation reconciles from a fact read, a request that manages a
# guest has to see it: ``run()`` materializes the whole deploy against the facts
# as they were *before* it, so ``qm.config`` following ``qm.vm`` in one deploy
# reads an absent guest. Such a flow spans two runs -- and a ``dry=True``
# preview, which reports the missing input as a plan line instead of raising.
#
# The module deliberately stops at what ``qm`` itself does: it does not install
# Proxmox, does not manage storage, SDN or pools, and does not talk to the REST
# API over HTTPS (``ProxmoxAPI``-style token auth is a different connector, not
# a namespace module).

import json
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import Host

# ``pve-vmid``: ^[1-9][0-9]{2,8}$ with a 100..999999999 range.
_VMID = re.compile(r"^[1-9][0-9]{2,8}$")
# ``pve-snapshot-name`` is ``pve-configid`` (^[a-z][a-z0-9_-]+$) capped at 40.
_SNAPSHOT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
# A guest config key as ``qm config`` prints it (``onboot``, ``net0``, ``hostpci0``).
_OPTION_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
# ``valid_drive_names()`` plus the ``unusedN`` aliases accepted by ``qm disk unlink``.
_DRIVE_NAME = re.compile(r"^(?:ide|sata|scsi|virtio)[0-9]+$|^(?:efidisk0|tpmstate0|unused[0-9]+)$")
# ``qm disk resize``'s size pattern: ^\+?\d+(\.\d+)?[KMGT]?$
_SIZE = re.compile(r"^\+?\d+(\.\d+)?[KMGT]?$")
_STATUS_LINE = re.compile(r"^status:\s*(?P<status>\S+)")
# ``qm status`` prints the QMP status, which is ``stopped`` only once the guest is
# fully down; everything else (``running``, ``paused``, ``suspended``,
# ``prelaunch``, ``migrating``, ...) still has a qemu process on the node, and
# ``stoprequest`` is the in-flight graceful shutdown ``qm`` reports as its own
# status. The reconciliation below asks only "is the guest definitely down?", so
# the down side is enumerated and the up side is whatever is left.
_DOWN_STATES = frozenset({"stopped", "stoprequest", "unknown"})
# ``qm snapshot``/``qm delsnapshot`` refuse these two names: they are the tree's
# pseudo entries, not things a user may create.
_RESERVED_SNAPSHOTS = frozenset({"current", "pending"})
# ``qm create``-only arguments. Proxmox's create API takes these before a guest
# exists and no configuration file records them afterwards -- pool membership
# lives in ``/etc/pve/pools.cfg``, so ``qm config`` never prints it -- which
# means they can never drift and ``qm set`` does not accept them at all.
# Re-emitting one on the reconcile path would fail the whole deploy.
_CREATE_ONLY = frozenset({"pool"})
_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
_RAISES = "CommandNotFoundError, HostConnectionError, PrivilegeError"


def _validate_vmid(vmid: Any) -> int:
    """Return ``vmid`` as an int, rejecting anything ``pve-vmid`` would refuse.

    Args:
        vmid (Any): The ``vmid`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    if isinstance(vmid, bool) or not isinstance(vmid, (int, str)):
        raise TypeError(f"VMID must be an int or str, got {vmid!r}")
    text = str(vmid)
    if not _VMID.fullmatch(text) or not 100 <= int(text) <= 999_999_999:
        raise ValueError(f"invalid Proxmox VMID {vmid!r} (expected 100..999999999)")
    return int(text)


def _validate_snapshot_name(snapshot_name: str) -> str:
    """Run the ``qm._validate_snapshot_name`` helper.

    Args:
        snapshot_name (str): The ``snapshot_name`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not _SNAPSHOT_NAME.fullmatch(snapshot_name):
        raise ValueError(f"invalid snapshot name {snapshot_name!r} (expected [A-Za-z][A-Za-z0-9_-]{{0,39}})")
    if snapshot_name.lower() in _RESERVED_SNAPSHOTS:
        raise ValueError(f"snapshot name {snapshot_name!r} is reserved by qm")
    return snapshot_name


def _validate_drive(drive: str) -> str:
    """Run the ``qm._validate_drive`` helper.

    Args:
        drive (str): The ``drive`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not _DRIVE_NAME.fullmatch(drive):
        raise ValueError(f"invalid drive name {drive!r}")
    return drive


def _validate_key(key: str) -> str:
    """Run the ``qm._validate_key`` helper.

    Args:
        key (str): The ``key`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not _OPTION_KEY.fullmatch(key):
        raise ValueError(f"invalid guest config key {key!r}")
    return key


def _option_pairs(options: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """Turn ``key=value`` argument entries into hashable, validated pairs.

    Args:
        options (Iterable[str]): The ``options`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    pairs = []
    for entry in options:
        key, separator, value = entry.partition("=")
        if not separator or not _OPTION_KEY.fullmatch(key):
            raise ValueError(f"invalid qm option {entry!r}: expected key=value")
        if not value:
            raise ValueError(f"invalid qm option {entry!r}: empty value")
        pairs.append((key, value))
    return tuple(pairs)


def _parse_size(text: str) -> int:
    """Bytes for a Proxmox size string (``8G``, ``512M``, a bare byte count).

    Args:
        text (str): The ``text`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    raw = text.lstrip("+")
    if not _SIZE.fullmatch(raw):
        raise ValueError(f"invalid disk size {text!r} (expected digits with a KMGT suffix)")
    suffix = raw[-1] if raw[-1] in _UNITS else ""
    value = float(raw[: len(raw) - len(suffix)] or 0) * _UNITS.get(suffix, 1)
    if value != int(value):
        raise ValueError(f"disk size {text!r} is not a whole number of bytes")
    return int(value)


def _format_size(size: int) -> str:
    """Render ``size`` bytes the way ``qm config`` prints a drive's ``size=``.

    Args:
        size (int): The ``size`` parameter.
    """
    for suffix in ("T", "G", "M", "K"):
        step = _UNITS[suffix]
        if size and size % step == 0:
            return f"{size // step}{suffix}"
    return str(size)


def _drive_size(value: str) -> int | None:
    """The ``size=`` property of a drive property string, in bytes.

    Args:
        value (str): The ``value`` parameter.
    """
    for part in value.split(","):
        key, separator, size = part.partition("=")
        if separator and key == "size":
            try:
                return _parse_size(size)
            except ValueError:
                return None
    return None


def _drive_size_set(value: str, size: int) -> str:
    """Replace (or append) the ``size=`` property of a drive property string.

    Args:
        value (str): The ``value`` parameter.
        size (int): The ``size`` parameter.
    """
    rendered = _format_size(size)
    parts = value.split(",")
    seen = False
    for index, part in enumerate(parts):
        if part.startswith("size="):
            parts[index] = f"size={rendered}"
            seen = True
    if not seen:
        parts.append(f"size={rendered}")
    return ",".join(part for part in parts if part)


def _bool(value: bool) -> str:
    """Proxmox CLI booleans are ``1``/``0`` values of the option.

    Args:
        value (bool): The ``value`` parameter.
    """
    return "1" if value else "0"


def _json_list(output: Iterable[str], what: str) -> list[Any]:
    """Decode a ``pvesh`` JSON array, refusing an empty or non-array answer.

    ``pvesh`` prints ``[]`` for an empty result -- whether that is a cluster with no
      guest or a node with no peer -- so blank output is a failed call, not an empty
      answer, and decoding it as one would let a broken read look like an empty cluster.

    Args:
        output (Iterable[str]): The ``output`` parameter.
        what (str): The ``what`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    text = "\n".join(output).strip()
    if not text:
        raise ValueError(f"pvesh returned no {what}")
    decoded = json.loads(text)
    if not isinstance(decoded, list):
        # A wrong-shaped answer is a bad *value* from the tool, not a bad type
        # handed in by the caller, so it stays a ValueError like every other
        # unreadable answer here; TRY004 assumes an isinstance guard should
        # raise TypeError instead.
        raise ValueError(  # noqa: TRY004
            f"pvesh returned no {what}: expected a JSON array"
        )
    return decoded


async def _fact_shell(
    cls: type,
    host: Host,
    shell: str,
    sudo: bool,
    su: bool,
    doas: bool,
) -> str:
    """Run the ``qm._fact_shell`` helper.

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
    """Run the ``qm._fact_seam`` helper.

    Args:
        host (Host): The ``host`` parameter.
        name (str): The ``name`` parameter.
        sudo (bool): The ``sudo`` parameter.
        su (bool): The ``su`` parameter.
        doas (bool): The ``doas`` parameter.
    """
    seam = f"elevated_{name}" if sudo or su or doas else name
    return getattr(host, seam, None)


# --- Facts -------------------------------------------------------------------


class QemuVm(TypedDict):
    """One guest of the cluster inventory.

    Returned by [`QemuVms`][reemote.modules.qm.qm.QemuVms].

    Attributes:
        node (str): The cluster node that runs the guest.
        name (str): The guest name, or Proxmox's ``VM <vmid>`` default when unset.
        status (str): The coarse ``running``/``stopped`` the cluster reports.
        mem_mib (float): The allocated memory in MiB (the listing's ``maxmem``).
        bootdisk_gib (float): The boot disk size in GiB (the listing's ``maxdisk``).

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    node: str
    name: str
    status: str
    mem_mib: float
    bootdisk_gib: float


class QemuVms:
    """Every virtual machine in the cluster this node belongs to.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    pvesh get /cluster/resources --type vm --output-format json
    ```

    **Returns:**

    ``dict[int, QemuVm]``

    ::: reemote.modules.qm.qm.QemuVm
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
        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``deepcopy`` results so callers never mutate simulated state.
    """

    COMMAND = "pvesh get /cluster/resources --type vm --output-format json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[int, QemuVm]:
        entries = _json_list(output, "no cluster inventory")
        vms: dict[int, QemuVm] = {}
        for entry in entries:
            if entry.get("type") != "qemu":
                continue
            vmid = entry.get("vmid")
            if not isinstance(vmid, int) or isinstance(vmid, bool):
                continue
            vms[vmid] = {
                "node": str(entry.get("node") or ""),
                "name": str(entry.get("name") or f"VM {vmid}"),
                "status": str(entry.get("status") or "unknown"),
                "mem_mib": float(entry.get("maxmem") or 0) / 1024**2,
                "bootdisk_gib": float(entry.get("maxdisk") or 0) / 1024**3,
            }
        return vms

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[int, QemuVm]:
        state = _fact_seam(host, "qemu_vms", sudo, su, doas)
        if state is not None:
            return {vmid: deepcopy(entry) for vmid, entry in state.items()}
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout.splitlines())


class QemuLocalNode:
    """The cluster node this host is, as ``pvesh get /cluster/status`` reports it.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    pvesh get /cluster/status --output-format json
    ```

    **Returns:**

    ``str``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
        ValueError: When an argument value or host response fails validation.

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    COMMAND = "pvesh get /cluster/status --output-format json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        entries = _json_list(output, "no cluster status")
        for entry in entries:
            if entry.get("type") == "node" and entry.get("local"):
                name = entry.get("name")
                if isinstance(name, str) and name:
                    return name
        raise ValueError("pvesh reported no local cluster node")

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str:
        state = _fact_seam(host, "qemu_local_node", sudo, su, doas)
        if state is not None:
            return str(state)
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout.splitlines())


class QemuVmStatus:
    """The runtime status of one virtual machine, as ``qm status`` reports it.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `vmid` | `int` | Proxmox VMID of the virtual machine, validated as an integer in 100..999999999. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    qm status <vmid>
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
        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    @classmethod
    def command(cls, vmid: int) -> str:
        return f"qm status {_validate_vmid(vmid)}"

    @classmethod
    def parse(cls, output: str) -> str | None:
        for line in output.splitlines():
            match = _STATUS_LINE.match(line.strip())
            if match is not None:
                return match["status"]
        return None

    @classmethod
    async def process(
        cls,
        host: Host,
        vmid: int,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        key = _validate_vmid(vmid)
        state = _fact_seam(host, "qemu_vm_status", sudo, su, doas)
        if state is not None:
            return state.get(key)
        stdout = await _fact_shell(cls, host, cls.command(key), sudo, su, doas)
        return cls.parse(stdout)


class QemuVmConfig:
    """The effective configuration of one virtual machine, as ``qm config`` prints it.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `vmid` | `int` | Proxmox VMID of the virtual machine, validated as an integer in 100..999999999. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    qm config <vmid>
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
          ``None`` when input is empty or unmatched.
    """

    @classmethod
    def command(cls, vmid: int) -> str:
        return f"qm config {_validate_vmid(vmid)}"

    @classmethod
    def parse(cls, output: str) -> dict[str, str] | None:
        if not output.strip():
            return None
        config: dict[str, str] = {}
        for line in output.splitlines():
            key, separator, value = line.strip().partition(":")
            if not separator or not key:
                continue
            config[key] = value.strip()
        return config

    @classmethod
    async def process(
        cls,
        host: Host,
        vmid: int,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, str] | None:
        key = _validate_vmid(vmid)
        state = _fact_seam(host, "qemu_vm_config", sudo, su, doas)
        if state is not None:
            current = state.get(key)
            return dict(current) if current is not None else None
        stdout = await _fact_shell(cls, host, cls.command(key), sudo, su, doas)
        return cls.parse(stdout)


class QemuVmLock:
    """The lock one virtual machine holds, as ``qm config`` prints it.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `vmid` | `int` | Proxmox VMID of the virtual machine, validated as an integer in 100..999999999. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    qm config <vmid>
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
        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``None`` when input is empty or unmatched.
    """

    @classmethod
    def command(cls, vmid: int) -> str:
        return f"qm config {_validate_vmid(vmid)}"

    @classmethod
    def parse(cls, output: str) -> str | None:
        for line in output.splitlines():
            key, separator, value = line.strip().partition(":")
            if separator and key == "lock":
                return value.strip() or None
        return None

    @classmethod
    async def process(
        cls,
        host: Host,
        vmid: int,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        key = _validate_vmid(vmid)
        state = _fact_seam(host, "qemu_vm_lock", sudo, su, doas)
        if state is not None:
            return state.get(key)
        stdout = await _fact_shell(cls, host, cls.command(key), sudo, su, doas)
        return cls.parse(stdout)


class QemuVmSnapshots:
    """The snapshot names of one virtual machine, as ``qm listsnapshot`` prints them.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `vmid` | `int` | Proxmox VMID of the virtual machine, validated as an integer in 100..999999999. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    qm listsnapshot <vmid>
    ```

    **Returns:**

    ``list[str]`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by returning
          ``None`` when input is empty or unmatched.
    """

    @classmethod
    def command(cls, vmid: int) -> str:
        return f"qm listsnapshot {_validate_vmid(vmid)}"

    @classmethod
    def parse(cls, output: str) -> list[str] | None:
        if not output.strip():
            return None
        names: list[str] = []
        for line in output.splitlines():
            text = line.strip()
            if text.startswith("`->"):
                text = text[3:].strip()
            if not text:
                continue
            name = text.split()[0]
            if name != "current" and name not in names:
                names.append(name)
        return names

    @classmethod
    async def process(
        cls,
        host: Host,
        vmid: int,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[str] | None:
        key = _validate_vmid(vmid)
        state = _fact_seam(host, "qemu_vm_snapshots", sudo, su, doas)
        if state is not None:
            names = state.get(key)
            return list(names) if names is not None else None
        stdout = await _fact_shell(cls, host, cls.command(key), sudo, su, doas)
        return cls.parse(stdout)


class QemuNextVmId:
    """The next free VMID the cluster would hand out.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    pvesh get /cluster/nextid
    ```

    **Returns:**

    ``int``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
        ValueError: When an argument value or host response fails validation.

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    COMMAND = "pvesh get /cluster/nextid"

    @classmethod
    def parse(cls, output: str) -> int:
        for line in reversed(output.splitlines()):
            text = line.strip().strip('"')
            if text:
                return _validate_vmid(text)
        raise ValueError("pvesh returned no next VMID")

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> int:
        state = _fact_seam(host, "qemu_next_vm_id", sudo, su, doas)
        if state is not None:
            return int(state)
        stdout = await _fact_shell(cls, host, cls.COMMAND, sudo, su, doas)
        return cls.parse(stdout)


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class QemuCommand(Command):
    """One ``qm`` invocation against one guest.

    The positional arguments of the real CLI stay separate (``vmid``, the clone
      destination ``new_id``, the ``drive`` a disk operation names, the ``size`` a resize
      passes third, the ``snapshot_name`` the three snapshot verbs take second) and everything
      else rides in ``options`` as an ordered pair list, so a boolean is ``("purge", "1")`` here
      exactly as it is on the command line. ``delete_keys`` is the one option that takes a
      comma-separated list, and ``shell()`` quotes every user-controlled token.

    Yielded by [`vm`][reemote.modules.qm.qm.vm] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``vmid``, ``new_id``, ``drive``, ``size``, ``snapshot_name``, ``options``,
      ``delete_keys``.
    """

    action: Literal[
        "clone",
        "cloudinit_update",
        "create",
        "delsnapshot",
        "destroy",
        "disk_resize",
        "disk_unlink",
        "reboot",
        "resume",
        "rollback",
        "set",
        "shutdown",
        "snapshot",
        "start",
        "stop",
        "suspend",
        "template",
        "unlock",
        "wait",
    ]
    vmid: int
    new_id: int | None = None
    drive: str | None = None
    size: str | None = None
    snapshot_name: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    delete_keys: tuple[str, ...] = ()

    def _arguments(self) -> list[str]:
        parts: list[str] = []
        for key, value in self.options:
            parts.extend([f"--{_validate_key(key)}", shlex.quote(value)])
        if self.delete_keys:
            joined = ",".join(_validate_key(key) for key in self.delete_keys)
            parts.extend(["--delete", shlex.quote(joined)])
        return parts

    def shell(self) -> str:
        vmid = _validate_vmid(self.vmid)
        if self.action == "create":
            return " ".join(["qm", "create", str(vmid), *self._arguments()])
        if self.action == "clone":
            if self.new_id is None:
                raise ValueError("qm clone requires a new_id")
            return " ".join(
                ["qm", "clone", str(vmid), str(_validate_vmid(self.new_id)), *self._arguments()]
            )
        if self.action == "destroy":
            return " ".join(["qm", "destroy", str(vmid), *self._arguments()])
        if self.action in {"suspend", "wait"}:
            # ``qm suspend --todisk/--statestorage`` and ``qm wait --timeout``
            # are the two lifecycle verbs that carry options of their own.
            return " ".join(["qm", self.action, str(vmid), *self._arguments()])
        if self.action in {
            "start",
            "stop",
            "shutdown",
            "reboot",
            "resume",
            "template",
            "unlock",
        }:
            return f"qm {self.action} {vmid}"
        if self.action == "cloudinit_update":
            # The one two-word verb: ``qm cloudinit update <vmid>`` regenerates
            # the attached seed from the guest's current configuration.
            return f"qm cloudinit update {vmid}"
        if self.action == "set":
            return " ".join(["qm", "set", str(vmid), *self._arguments()])
        if self.action == "disk_resize":
            if not self.drive or not self.size:
                raise ValueError("qm disk resize requires a drive and a size")
            _parse_size(self.size)  # rejects anything ``qm`` would not take
            return " ".join(
                [
                    "qm",
                    "disk",
                    "resize",
                    str(vmid),
                    shlex.quote(_validate_drive(self.drive)),
                    shlex.quote(self.size),
                ]
            )
        if self.action == "disk_unlink":
            if not self.drive:
                raise ValueError("qm disk unlink requires a drive")
            # ``--force 1`` is what makes the unlink delete the volume: without
            # it ``qm`` only drops the drive key and parks the volume in an
            # ``unusedN`` entry, which frees nothing.
            return " ".join(
                [
                    "qm",
                    "disk",
                    "unlink",
                    str(vmid),
                    "--idlist",
                    shlex.quote(_validate_drive(self.drive)),
                    *self._arguments(),
                ]
            )
        if self.action in {"snapshot", "delsnapshot", "rollback"}:
            if not self.snapshot_name:
                raise ValueError(f"qm {self.action} requires a snapshot_name")
            return " ".join(
                [
                    "qm",
                    self.action,
                    str(vmid),
                    shlex.quote(_validate_snapshot_name(self.snapshot_name)),
                    *self._arguments(),
                ]
            )
        raise ValueError(f"unsupported qm action {self.action!r}")


def _reconcile(
    pairs: tuple[tuple[str, str], ...], config: dict[str, str]
) -> tuple[tuple[str, str], ...]:
    """The requested pairs whose printed value differs from the guest's.

    Args:
        pairs (tuple[tuple[str, str], ...]): The ``pairs`` parameter.
        config (dict[str, str]): The ``config`` parameter.
    """
    return tuple(
        (key, value) for key, value in pairs if config.get(key) != value
    )


def _plan_only(ctx: OpContext, subject: str, action: str) -> None:
    """Mark a request a dry preview cannot resolve yet as a planned change.

    The prepare phase reads pre-deployment facts, so a request that follows [``qm.vm``][reemote.modules.qm.qm.vm] in
      the same deploy sees no guest (or no snapshot) at all. Only a *preview* may trade
      the ``ValueError`` for a plan line naming the input it could not see; a
      materialization that is really applied stays strict, so a create-then-configure
      flow still spans two runs -- each of which re-reads the facts the previous one
      changed.

    Args:
        ctx (OpContext): Execution context for the operation.
        subject (str): The ``subject`` parameter.
        action (str): The ``action`` parameter.
    """
    ctx.changed = True
    ctx.reason = f"{subject} absent at plan time; {action} once it exists"


def _template_vmid(vms: dict[int, QemuVm], template: int | str) -> int:
    """Resolve a template reference -- a VMID, or a unique guest name.

    Args:
        vms (dict[int, QemuVm]): The ``vms`` parameter.
        template (int | str): The ``template`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    if isinstance(template, int) and not isinstance(template, bool):
        return _validate_vmid(template)
    if not isinstance(template, str):
        raise TypeError(f"template must be an int VMID or a str name, got {template!r}")
    key = _validate_vmid(template) if _VMID.fullmatch(template) else None
    if key is not None:
        return key
    matches = sorted(vmid for vmid, entry in vms.items() if entry["name"] == template)
    if not matches:
        raise ValueError(f"no VM in this cluster is named {template!r}")
    if len(matches) > 1:
        raise ValueError(
            f"VM name {template!r} is ambiguous (VMIDs {', '.join(map(str, matches))}); "
            "clone by VMID"
        )
    return matches[0]


async def _local_vm(ctx: OpContext, key: int) -> QemuVm | None:
    """The inventory row of ``key`` when this node owns it, else ``None``.

    A guest that belongs to another node is refused here: every ``qm`` command in
      this module talks to this host's own PGD socket, so it could only ever reach the
      local node's guests. Reporting a misplaced one as absent would invite the two
      mistakes this guards against -- a ``qm create`` over a cluster-unique VMID that already
      exists, and a destroy that reports the guest gone when it is merely somewhere
      else.

    Args:
        ctx (OpContext): Execution context for the operation.
        key (int): The ``key`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    vms = await ctx.facts.get(QemuVms, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    entry = vms.get(key)
    if entry is None:
        return None
    node = await ctx.facts.get(QemuLocalNode, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    if entry["node"] != node:
        raise ValueError(
            f"VM {key} lives on cluster node {entry['node']!r}; qm manages the "
            "node it runs on"
        )
    return entry


async def _reject_remote(ctx: OpContext, key: int) -> None:
    """Refuse ``key`` when another node owns it; tolerate an absent guest.

    The per-node reads behind the operations (``qm status``, ``qm config``, ``qm listsnapshot``) answer
      nothing both for a guest that does not exist and for one that lives on another
      node, so they cannot tell the two apart. This is the call that can, and an absent
      guest stays the caller's own "does not exist" to report.

    Args:
        ctx (OpContext): Execution context for the operation.
        key (int): The ``key`` parameter.
    """
    await _local_vm(ctx, key)


async def vm(
    ctx: OpContext,
    vmid: int,
    present: bool = True,
    options: tuple[str, ...] = (),
    purge: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create a virtual machine with ``qm create``, or destroy it with ``qm destroy``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        present (bool, optional): Ensure the guest exists. Defaults to True.
        options (tuple[str, ...], optional): ``key=value`` ``qm create``/``qm set`` arguments
            (``name=web-01``, ``memory=2048``, ``net0=virtio,bridge=vmbr0``). A create-only argument (``pool=web``) is honoured on
            creation and ignored by the reconcile, since no configuration key records
            it. Defaults to ().
        purge (bool, optional): Pass ``--purge`` when destroying, which also drops the
            guest's backups and templates. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm create
    qm destroy
    qm set
    ```

    The create, set or stop/destroy commands, only when a fact says one is needed.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig].
        Early-return gates skip yielding when ``not present`` or ``known is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Reemote-original adaptation of the proposal's ensure_vm_present/absent.
    # ``vmid`` is an int (pve-vmid) rather than a name, matching the tool's own
    # identity for a guest; ``options`` is a pair list so the request stays
    # hashable and no per-property keyword set has to track PVE's releases.
    key = _validate_vmid(vmid)
    pairs = _option_pairs(options)
    known = await _local_vm(ctx, key)
    reasons: list[str] = []
    if not present:
        if known is None:
            ctx.reason = f"VM {key} already absent"
            return
        ctx.changed = True
        reasons.append(f"VM {key} will be destroyed")
        if known["status"] not in _DOWN_STATES:
            reasons.append("it will be stopped first")
            yield QemuCommand("stop", key)
        yield QemuCommand("destroy", key, options=(("purge", _bool(purge)),))
        ctx.reason = "; ".join(reasons)
        return
    if known is None:
        ctx.changed = True
        reasons.append(f"VM {key} will be created")
        yield QemuCommand("create", key, options=pairs)
        ctx.reason = "; ".join(reasons)
        return
    config = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config is None:
        raise ValueError(f"VM {key} is listed but has no configuration on this node")
    drift = _reconcile(
        tuple(pair for pair in pairs if pair[0] not in _CREATE_ONLY), config
    )
    if drift:
        ctx.changed = True
        reasons.append(
            f"VM {key} options will be set: {', '.join(key for key, _ in drift)}"
        )
        yield QemuCommand("set", key, options=drift)
    else:
        reasons.append(f"VM {key} already exists")
    ctx.reason = "; ".join(reasons)


async def clone(
    ctx: OpContext,
    vmid: int,
    template: int | str,
    full: bool = True,
    vm_name: str | None = None,
    storage: str | None = None,
    options: tuple[str, ...] = (),
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Clone a guest or template to a new VMID with ``qm clone``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): VMID the clone should get.
        template (int | str): Source guest, by VMID or by unique name.
        full (bool, optional): Pass ``--full`` to copy every disk. Defaults to True;
            ``False`` leaves a linked clone, which only a template supports. Defaults to
            True.
        vm_name (str | None, optional): ``--name`` for the clone (a DNS name). Called
            ``vm_name`` because ``name`` is an ``op()`` meta-parameter. Defaults to None.
        storage (str | None, optional): ``--storage`` target for a full clone. Defaults to
            None.
        options (tuple[str, ...], optional): Further ``key=value`` ``qm clone`` arguments
            (``format=qcow2``, ``snapshot=base``, ``pool=web``). Defaults to ().
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm clone
    ```

    The clone command, only when the target VMID is unclaimed.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVms`][reemote.modules.qm.qm.QemuVms].
        Early-return gates skip yielding when ``key in vms`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's ensure_vm_from_template becomes a plain reconciliation: the
    # clone is issued only when QemuVms has no entry for the target VMID, so the
    # MAC/resize/start steps of the sketch are separate operations that each
    # converge on their own.
    key = _validate_vmid(vmid)
    vms = await ctx.facts.get(QemuVms, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    # The source is resolved first so a request to clone a guest onto its own
    # VMID is refused even when that VMID is already taken, which the repeat-run
    # tolerance below would otherwise report as "no change".
    source = _template_vmid(vms, template)
    if source == key:
        raise ValueError(f"VM {key} cannot be cloned onto itself")
    if key in vms:
        ctx.reason = f"VM {key} already exists"
        return
    await _reject_remote(ctx, source)
    if source not in vms:
        if ctx.planning:
            _plan_only(ctx, f"template VM {source}", "the clone is described")
            return
        raise ValueError(f"template VM {source} does not exist in this cluster")
    if vm_name is not None:
        clashes = sorted(vmid for vmid, entry in vms.items() if entry["name"] == vm_name)
        if clashes:
            raise ValueError(
                f"name {vm_name!r} already belongs to VMID {clashes[0]}; "
                "qemu-server refuses a duplicate name"
            )
    pairs = [
        ("full", _bool(full)),
        *([("name", vm_name)] if vm_name else []),
        *([("storage", storage)] if storage else []),
        *_option_pairs(options),
    ]
    ctx.changed = True
    ctx.reason = f"VM {key} will be cloned from VM {source}"
    yield QemuCommand("clone", source, new_id=key, options=tuple(pairs))


async def state(
    ctx: OpContext,
    vmid: int,
    running: bool = True,
    force: bool = False,
    restart: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Start, stop or reboot a virtual machine.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        running (bool, optional): Desired power state. Defaults to True.
        force (bool, optional): Cut power with ``qm stop`` instead of asking the guest
            to shut down. Defaults to False.
        restart (bool, optional): Cycle a running guest with ``qm reboot`` rather than
            reconciling towards ``running``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm stop
    qm reboot
    qm start
    qm shutdown
    ```

    The start, shutdown, stop, reboot or resume command, only when the reported status
      says one is needed.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmStatus`][reemote.modules.qm.qm.QemuVmStatus].
        Early-return gates skip yielding when ``restart`` or ``running`` or ``status in _DOWN_STATES`` or ``ctx.planning``
          holds, leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``qm shutdown`` is the graceful path and ``qm stop`` the forced one, which
    # is the proposal's stop-then-stop fallback expressed as one flag.
    key = _validate_vmid(vmid)
    status = await ctx.facts.get(
        QemuVmStatus, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if status is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "power state is reconciled")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if restart:
        ctx.changed = True
        if status in _DOWN_STATES:
            ctx.reason = f"VM {key} is {status}; will be started"
            yield QemuCommand("start", key)
        elif status == "suspended":
            ctx.reason = f"VM {key} is suspended; will be resumed instead of rebooted"
            yield QemuCommand("resume", key)
        else:
            ctx.reason = f"VM {key} will be rebooted"
            yield QemuCommand("reboot", key)
        return
    if running:
        if status == "suspended":
            ctx.changed = True
            ctx.reason = f"VM {key} is suspended; will be resumed"
            yield QemuCommand("resume", key)
        elif status in _DOWN_STATES:
            ctx.changed = True
            ctx.reason = f"VM {key} is {status}; will be started"
            yield QemuCommand("start", key)
        else:
            ctx.reason = f"VM {key} already running ({status})"
        return
    if status in _DOWN_STATES:
        ctx.reason = f"VM {key} already stopped"
        return
    if force or status != "running":
        ctx.changed = True
        why = "force is set" if force else f"status is {status}"
        ctx.reason = f"VM {key} will be stopped ({why})"
        yield QemuCommand("stop", key)
    else:
        ctx.changed = True
        ctx.reason = f"VM {key} will be shut down"
        yield QemuCommand("shutdown", key)


async def suspend(
    ctx: OpContext,
    vmid: int,
    todisk: bool = False,
    state_storage: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Suspend a running virtual machine with ``qm suspend``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        todisk (bool, optional): Pass ``--todisk`` to write the guest's RAM to storage
            instead of holding it on the node; the guest then stops and ``qm start`` resumes
            it. Defaults to False.
        state_storage (str | None, optional): ``--statestorage`` volume for a to-disk suspend.
            Requires ``todisk=True``. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm suspend
    qm start
    ```

    The suspend command, only when the guest is not already suspended.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmStatus`][reemote.modules.qm.qm.QemuVmStatus].
        Early-return gates skip yielding when ``status == 'suspended'`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    if state_storage is not None and not todisk:
        raise ValueError("state_storage requires todisk=True")
    status = await ctx.facts.get(
        QemuVmStatus, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if status is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the guest is suspended")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if status == "suspended":
        ctx.reason = f"VM {key} is already suspended"
        return
    if status in _DOWN_STATES:
        raise ValueError(
            f"VM {key} is {status}; only a running guest can be suspended"
        )
    pairs: list[tuple[str, str]] = [("todisk", "1")] if todisk else []
    if state_storage is not None:
        pairs.append(("statestorage", state_storage))
    ctx.changed = True
    ctx.reason = (
        f"VM {key} will be suspended to disk"
        if todisk
        else f"VM {key} will be suspended to RAM"
    )
    yield QemuCommand("suspend", key, options=tuple(pairs))


async def wait(
    ctx: OpContext,
    vmid: int,
    timeout: int | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Wait until a virtual machine is stopped, with ``qm wait``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        timeout (int | None, optional): ``--timeout`` seconds before ``qm`` gives up;
            omitted waits forever, the tool's own default. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm wait
    ```

    The wait command, only while the guest still has a process.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmStatus`][reemote.modules.qm.qm.QemuVmStatus].
        Early-return gates skip yielding when ``status in _DOWN_STATES`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    if timeout is not None and timeout < 1:
        raise ValueError(f"timeout must be at least 1 second, got {timeout}")
    status = await ctx.facts.get(
        QemuVmStatus, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if status is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the stop is awaited")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if status in _DOWN_STATES:
        ctx.reason = f"VM {key} is already stopped"
        return
    ctx.changed = True
    ctx.reason = f"VM {key} will be waited on until it stops"
    options = (("timeout", str(timeout)),) if timeout is not None else ()
    yield QemuCommand("wait", key, options=options)


async def unlock(
    ctx: OpContext,
    vmid: int,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Clear a stale lock from a virtual machine with ``qm unlock``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm unlock
    qm set
    ```

    The unlock command, only when the guest actually holds a lock.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmLock`][reemote.modules.qm.qm.QemuVmLock].
        Early-return gates skip yielding when ``lock is None`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    if await _local_vm(ctx, key) is None:
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the lock is cleared")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    lock = await ctx.facts.get(
        QemuVmLock, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if lock is None:
        ctx.reason = f"VM {key} is not locked"
        return
    ctx.changed = True
    ctx.reason = f"VM {key} lock {lock!r} will be cleared"
    yield QemuCommand("unlock", key)


async def config(
    ctx: OpContext,
    vmid: int,
    options: tuple[str, ...] = (),
    delete_keys: tuple[str, ...] = (),
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Set and unset guest configuration keys with ``qm set``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        options (tuple[str, ...], optional): ``key=value`` entries to set. Defaults to ().
        delete_keys (tuple[str, ...], optional): Config keys to drop, rendered as
            one comma-separated ``--delete`` list. Defaults to ().
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm set
    qm config
    ```

    The ``qm set`` command, only when a key actually drifts.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig].
        Early-return gates skip yielding when ``not drift and (not removals)`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    pairs = _option_pairs(options)
    wanted = tuple(_validate_key(entry) for entry in delete_keys)
    config_now = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config_now is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the configuration is applied")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    drift = _reconcile(pairs, config_now)
    removals = tuple(entry for entry in wanted if entry in config_now)
    if not drift and not removals:
        ctx.reason = f"VM {key} configuration already matches"
        return
    ctx.changed = True
    reasons = []
    if drift:
        reasons.append(f"set {', '.join(name for name, _ in drift)}")
    if removals:
        reasons.append(f"delete {', '.join(removals)}")
    ctx.reason = f"VM {key} configuration will be updated: " + "; ".join(reasons)
    yield QemuCommand("set", key, options=drift, delete_keys=removals)


async def disk(
    ctx: OpContext,
    vmid: int,
    drive: str,
    present: bool = True,
    volume: str | None = None,
    size: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Attach, grow or unlink one disk of a virtual machine.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        drive (str): Drive name, such as ``scsi0`` or ``virtio1``.
        present (bool, optional): Ensure the drive exists. Defaults to True.
        volume (str | None, optional): Drive property string for an absent drive,
            e.g. ``local-lvm:32G`` or ``local:iso/ubuntu.iso,media=cdrom``. Defaults to None.
        size (str | None, optional): Absolute size to grow the existing drive to,
            such as ``64G``. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm set
    qm disk resize
    qm disk unlink
    qm disk resize <vmid> <drive> +<delta>
    qm resize
    ```

    The ``qm set``, ``qm disk resize`` or ``qm disk unlink`` command, only when the drive drifts.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig].
        Early-return gates skip yielding when ``not present`` or ``current is None`` or ``size is None`` or ``target == existing``
          or ``ctx.planning`` holds, leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    name = _validate_drive(drive)
    config_now = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config_now is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", f"drive {name} is reconciled")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    current = config_now.get(name)
    reasons: list[str] = []
    if not present:
        if current is None:
            ctx.reason = f"drive {name} already absent from VM {key}"
            return
        ctx.changed = True
        ctx.reason = f"drive {name} will be unlinked from VM {key}"
        # ``--force 1`` is part of the intent, not an option: an unforced unlink
        # leaves the volume behind under ``unusedN``.
        yield QemuCommand("disk_unlink", key, drive=name, options=(("force", "1"),))
        return
    if current is None:
        if volume is None:
            raise ValueError(
                f"drive {name} is not attached to VM {key}; volume is required to attach it"
            )
        if size is not None:
            raise ValueError(
                "size grows an attached drive; put the requested size in volume "
                "when attaching a new one"
            )
        ctx.changed = True
        reasons.append(f"drive {name} will be attached to VM {key}")
        ctx.reason = "; ".join(reasons)
        yield QemuCommand("set", key, options=((name, volume),))
        return
    if size is None:
        ctx.reason = f"drive {name} is already attached to VM {key}"
        return
    target = _parse_size(size)
    existing = _drive_size(current)
    if existing is None:
        raise ValueError(f"cannot determine the current size of drive {name} on VM {key}")
    if target < existing:
        raise ValueError(
            f"drive {name} on VM {key} is {existing} bytes; qm resize cannot shrink disks"
        )
    if target == existing:
        ctx.reason = f"drive {name} on VM {key} is already {size}"
        return
    ctx.changed = True
    ctx.reason = f"drive {name} on VM {key} will grow by {_format_size(target - existing)}"
    yield QemuCommand("disk_resize", key, drive=name, size=f"+{_format_size(target - existing)}")


async def snapshot(
    ctx: OpContext,
    vmid: int,
    snapshot_name: str,
    present: bool = True,
    description: str | None = None,
    vmstate: bool = False,
    force: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create or delete a snapshot with ``qm snapshot``/``qm delsnapshot``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        snapshot_name (str): Snapshot identifier (``pve-configid``, at most 40 chars).
        present (bool, optional): Create the snapshot rather than delete it.
            Defaults to True.
        description (str | None, optional): ``--description`` for the snapshot. Defaults to
            None.
        vmstate (bool, optional): ``--vmstate`` to include the RAM contents. Requires a
            running guest. Defaults to False.
        force (bool, optional): ``--force`` on a delete, which drops the config entry
            even when the snapshot's disks cannot be removed. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm snapshot
    qm delsnapshot
    ```

    The snapshot or delete command, only when the name drifts.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmSnapshots`][reemote.modules.qm.qm.QemuVmSnapshots].
        Early-return gates skip yielding when ``present`` or ``name not in names`` or ``ctx.planning`` or ``name in names``
          holds, leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    name = _validate_snapshot_name(snapshot_name)
    names = await ctx.facts.get(
        QemuVmSnapshots, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if names is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", f"snapshot {name} is reconciled")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    pairs: list[tuple[str, str]] = []
    if present:
        if name in names:
            ctx.reason = f"snapshot {name} already exists on VM {key}"
            return
        if description is not None:
            pairs.append(("description", description))
        if vmstate:
            pairs.append(("vmstate", "1"))
        ctx.changed = True
        ctx.reason = f"snapshot {name} will be created on VM {key}"
        yield QemuCommand("snapshot", key, snapshot_name=name, options=tuple(pairs))
        return
    if name not in names:
        ctx.reason = f"snapshot {name} is already absent from VM {key}"
        return
    ctx.changed = True
    ctx.reason = f"snapshot {name} will be deleted from VM {key}"
    yield QemuCommand(
        "delsnapshot",
        key,
        snapshot_name=name,
        options=(("force", "1"),) if force else (),
    )


async def rollback(
    ctx: OpContext,
    vmid: int,
    snapshot_name: str,
    start_after: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Roll a virtual machine back to a snapshot with ``qm rollback``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        snapshot_name (str): Existing snapshot to return to.
        start_after (bool, optional): ``--start`` to bring the guest up once the
            rollback finishes. A snapshot that saved RAM starts anyway. Defaults to
            False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm rollback
    qm config
    qm set
    ```

    The rollback command, only when the guest is not already on that snapshot.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmSnapshots`][reemote.modules.qm.qm.QemuVmSnapshots], [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig].
        Early-return gates skip yielding when ``config_now.get('parent') == name`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    name = _validate_snapshot_name(snapshot_name)
    names = await ctx.facts.get(
        QemuVmSnapshots, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if names is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", f"rollback to {name} is described")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if name not in names:
        if ctx.planning:
            _plan_only(ctx, f"snapshot {name}", f"rollback to {name} is described")
            return
        raise ValueError(f"snapshot {name!r} does not exist on VM {key}")
    config_now = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config_now is None:
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", f"rollback to {name} is described")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if config_now.get("parent") == name:
        ctx.reason = f"VM {key} is already on snapshot {name}"
        return
    ctx.changed = True
    ctx.reason = f"VM {key} will be rolled back to snapshot {name}"
    yield QemuCommand(
        "rollback",
        key,
        snapshot_name=name,
        options=(("start", "1"),) if start_after else (),
    )


async def template(
    ctx: OpContext,
    vmid: int,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Convert a stopped virtual machine into a template with ``qm template``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm template
    qm set --template 1
    qm set
    ```

    The template command, only when the guest is not one yet.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig], [`QemuVmStatus`][reemote.modules.qm.qm.QemuVmStatus].
        Early-return gates skip yielding when ``config_now.get('template') == '1'`` or ``ctx.planning`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    config_now = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config_now is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the template conversion is described")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    if config_now.get("template") == "1":
        ctx.reason = f"VM {key} is already a template"
        return
    status = await ctx.facts.get(
        QemuVmStatus, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    # ``qm template`` runs ``check_running`` and dies on anything but a stopped
    # guest; only a ``stopped`` status is that guarantee, and a status the node
    # would not answer (``None``) is left to the tool's own refusal.
    if status is not None and status != "stopped":
        raise ValueError(
            f"VM {key} is {status}; stop it before converting it to a template"
        )
    ctx.changed = True
    ctx.reason = f"VM {key} will be converted to a template"
    yield QemuCommand("template", key)


async def cloudinit(
    ctx: OpContext,
    vmid: int,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Regenerate a virtual machine's cloud-init seed with ``qm cloudinit update``.

    Args:
        ctx (OpContext): Execution context for the operation.
        vmid (int): Proxmox VMID of the guest.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    qm cloudinit update
    qm config
    ```

    The regeneration command, whenever the guest exists.

    Descriptor types yielded on changes: ``QemuCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QemuVmConfig`][reemote.modules.qm.qm.QemuVmConfig].
        Early-return gates skip yielding when ``ctx.planning`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``QemuCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    key = _validate_vmid(vmid)
    config_now = await ctx.facts.get(
        QemuVmConfig, key, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if config_now is None:
        await _reject_remote(ctx, key)
        if ctx.planning:
            _plan_only(ctx, f"VM {key}", "the cloud-init seed is regenerated")
            return
        raise ValueError(f"VM {key} does not exist in this cluster")
    ctx.changed = True
    ctx.reason = f"VM {key} cloud-init seed will be regenerated"
    yield QemuCommand("cloudinit_update", key)


__all__ = [
    "QemuCommand",
    "QemuLocalNode",
    "QemuNextVmId",
    "QemuVm",
    "QemuVmConfig",
    "QemuVmLock",
    "QemuVmSnapshots",
    "QemuVmStatus",
    "QemuVms",
    "clone",
    "cloudinit",
    "config",
    "disk",
    "rollback",
    "snapshot",
    "state",
    "suspend",
    "template",
    "unlock",
    "vm",
    "wait",
]
