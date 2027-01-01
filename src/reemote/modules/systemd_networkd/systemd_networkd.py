# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``systemd_networkd`` module: persistent ``.network``/``.netdev``/``.link`` unit
# files under ``/etc/systemd/network``, the runtime link state ``networkctl`` reports
# and changes, and the effective manager configuration. The CLI grammar and JSON shape
# were verified against systemd 255 (a live ``networkctl list --json=short`` dump) and
# the upstream ``networkctl.xml``/``systemd.network`` documentation. The JSON document
# is an object with an ``Interfaces`` array rather than a bare list, ``HardwareAddress``
# and each ``Addresses`` row's
# ``Address`` are byte arrays rather than strings, and ``networkctl`` needs no
# ``requires_command`` gate -- a missing binary exits 127, so ``Host.run_shell`` raises
# ``CommandNotFoundError`` by itself.
#
# Operation side: ``network_unit`` owns one unit file end to end. The whole
# content is compared against ``NetworkdUnitFile`` (the ``systemd.dropin`` /
# ``sysctl.conf`` whole-file model, which is why that fact exists alongside the
# ``NetworkdUnits`` listing) and written through the spool-transfer +
# elevated-install pattern, since ``/etc/systemd/network`` is root-owned. A
# changed ``.network``/``.netdev`` write chains ``networkctl reload``: that is
# the command that makes systemd-networkd re-read its unit files and
# reconfigure the matching interfaces, whereas the proposal's ``systemctl
# daemon-reload`` only refreshes *service* unit files and would do nothing
# here. ``link_state`` reconciles the kernel ``IFF_UP`` bit that
# ``networkctl up``/``down`` toggles, so a repeat apply is a no-op;
# ``reconfigure_links`` and ``reload`` are deliberate action steps with no
# comparable observable state.
#
# Two parts of the proposal are intentionally not operations here. ``.link``
# files share the directory but belong to systemd-udevd, so a ``.link`` write
# never claims a networkd reload applies it. Daemon enablement
# (``systemd-networkd.service``/``systemd-networkd-wait-online.service``) is
# already ``systemd.service``'s job and stays there: compose
# ``op(systemd.service, name="systemd-networkd.service", ...)`` rather than
# re-wrapping it through a second name.
#
# Like every namespace this one imports nothing from its siblings: the file
# facts read the same ``remote_files`` SimulatedHost seam ``files.FileContents``
# does, and ``NetworkdLinks`` reads its own ``networkd_links`` store.

import hashlib
import io
import ipaddress
import json
import posixpath
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext, OperationError
from ...hosts import Host

#: The directory systemd-networkd loads its unit files from, the
#: ``systemd.network`` documentation's persistent location (``/run`` and
#: ``/usr/lib`` copies are the volatile and vendor locations and stay out of
#: scope -- these operations manage the admin-owned files).
_NETWORK_DIR = "/etc/systemd/network"

#: The managed unit suffixes, in the order the ``NetworkdUnits`` walk groups
#: them (``.network`` matching files, then ``.netdev`` virtual-device
#: definitions, then ``.link`` device properties).
_UNIT_SUFFIXES = ("network", "netdev", "link")

#: The unit kinds a ``networkctl reload`` actually (re)applies. A ``.link``
#: file is read by systemd-udevd instead, so its write chains nothing.
_RELOAD_KINDS = ("network", "netdev")

#: The manager configuration file and its drop-in directory.
_CONF_FILE = "/etc/systemd/networkd.conf"
_CONF_DIR = "/etc/systemd/networkd.conf.d"

#: ``IFF_UP``, the kernel flag ``networkctl up``/``down`` toggles.
_IFF_UP = 0x1

#: The address families ``networkctl``'s JSON reports (``AF_INET``/``AF_INET6``).
_AF_INET = 2
_AF_INET6 = 10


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


def _unit_kind(filename: str) -> str | None:
    """The managed unit kind a path or filename ends with, else None.

    ``network``/``netdev``/``link`` (the suffix without its dot) for the three
      systemd-networkd file kinds; anything else -- an unmatched glob that stayed
      literal, a ``.conf``, a dotfile -- is not a managed unit.

    Args:
        filename (str): The ``filename`` parameter.
    """
    suffix = filename.rsplit(".", 1)[-1] if "." in filename else ""
    return suffix if suffix in _UNIT_SUFFIXES else None


def _unit_path(filename: str) -> str:
    """The ``/etc/systemd/network`` path a bare unit filename maps to.

    The operation manages files *in* that directory only, so a name carrying a
      separator (or a ``.``-prefixed hidden name) is rejected rather than quoted into
      a path outside it, and only the three managed suffixes are accepted.

    Args:
        filename (str): The ``filename`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not filename or "/" in filename or filename.startswith("."):
        raise ValueError(
            f"networkd unit filename must be a bare name, got: {filename!r}"
        )
    if _unit_kind(filename) is None:
        raise ValueError(
            "networkd unit filename must end in .network, .netdev or .link, "
            f"got: {filename!r}"
        )
    return f"{_NETWORK_DIR}/{filename}"


def _normalize_mode(mode: str | None) -> str | None:
    """Keep a ``stat -c %a`` octal-digits mode, rejecting shell noise.

    ``stat`` prints no leading zero (``644``, ``600``, ``1777``). An empty capture --
      ``stat`` absent or unable to read the file, as on a non-GNU coreutils host --
      normalises to None: the mode is informational metadata, never a reason to treat a
      unit file as missing.

    Args:
        mode (str | None): The ``mode`` parameter.
    """
    return mode if mode and mode.isdigit() else None


def _unit_rows(
    output: Iterable[str], marker: str
) -> list[tuple[str, str | None, list[str]]]:
    """Split a marker-delimited multi-file walk into per-file sections.

    Each marker line carries the file path and (for the unit walk) the mode, the mode
      last so a path containing a space still splits with ``rpartition``; every following row
      belongs to that file until the next marker. Rows before the first marker are
      ignored -- a hostile or broken ``cat`` cannot forge a section. Pure and testable.

    Args:
        output (Iterable[str]): The ``output`` parameter.
        marker (str): The ``marker`` parameter.
    """
    files: list[tuple[str, str | None, list[str]]] = []
    prefix = f"{marker} "
    for line in output:
        if line.startswith(prefix):
            path, _, mode = line[len(prefix) :].rpartition(" ")
            files.append((path, mode or None, []))
        elif files:
            files[-1][2].append(line)
    return files


def _opt_str(value: Any) -> str | None:
    """Project a JSON string field, treating anything else as absent.

    Args:
        value (Any): The ``value`` parameter.
    """
    return value if isinstance(value, str) and value else None


def _opt_int(value: Any) -> int | None:
    """Project a JSON integer field, rejecting bools and anything else.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _byte_array(value: Any) -> bytes | None:
    """Decode a JSON array of octet integers (networkctl's raw address form).

    Args:
        value (Any): The ``value`` parameter.
    """
    if not isinstance(value, list) or not value:
        return None
    if any(
        isinstance(byte, bool) or not isinstance(byte, int) or not 0 <= byte <= 255
        for byte in value
    ):
        return None
    return bytes(value)


def _format_hardware_address(value: Any) -> str | None:
    """Render ``HardwareAddress`` as a colon-separated MAC address.

    systemd 255's JSON encodes the link-layer address as an octet array (``[188, 36, 17, 238, 58, 4]`` ->
      ``bc:24:11:ee:3a:04``); a plain string -- the older or per-device spelling -- is kept
      lowercased. A loopback or other address-less interface reads None.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, str):
        return value.lower() or None
    raw = _byte_array(value)
    if raw is None:
        return None
    return ":".join(f"{byte:02x}" for byte in raw)


def _format_ip(value: Any, family: Any) -> str | None:
    """Render one ``Addresses`` row's ``Address`` as its printable form.

    The row carries the raw octets (4 for IPv4, 16 for IPv6) beside ``Family`` (2/10), so
      the standard library decodes them; the length decides when ``Family`` is missing, and
      an undecodable row reads as absent rather than raising. A row already spelled as a
      string is kept verbatim.

    Args:
        value (Any): The ``value`` parameter.
        family (Any): The ``family`` parameter.
    """
    if isinstance(value, str):
        return value or None
    raw = _byte_array(value)
    if raw is None:
        return None
    if family == _AF_INET6 or len(raw) == 16:
        address_cls: type[ipaddress.IPv4Address | ipaddress.IPv6Address] = (
            ipaddress.IPv6Address
        )
    else:
        address_cls = ipaddress.IPv4Address
    try:
        return str(address_cls(raw))
    except (ipaddress.AddressValueError, ValueError):
        return None


def _format_addresses(value: Any) -> list[str]:
    """Render each ``Addresses`` row as ``address/prefixlen`` (CIDR form).

    Rows that are not dicts, carry an undecodable address or an unusable ``PrefixLength``
      degrade to the bare address or are skipped, so a partially-modelled row never
      loses the whole interface's list. The order follows the JSON (link-local first on
      the observed hosts), and an address-less interface reads ``[]``.

    Args:
        value (Any): The ``value`` parameter.
    """
    if not isinstance(value, list):
        return []
    addresses: list[str] = []
    for row in value:
        if not isinstance(row, dict):
            continue
        text = _format_ip(row.get("Address"), row.get("Family"))
        if text is None:
            continue
        prefix = _opt_int(row.get("PrefixLength"))
        addresses.append(f"{text}/{prefix}" if prefix is not None else text)
    return addresses


def _sysfs_flags(value: str) -> int | None:
    """Parse a ``/sys/class/net/<iface>/flags`` value such as ``0x83``.

    Args:
        value (str): The ``value`` parameter.
    """
    text = value.strip()
    if not text:
        return None
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text, 16)
        except ValueError:
            return None


def _link_is_up(item: dict[str, Any], sysfs_flags: int | None = None) -> bool:
    """Whether the kernel has ``IFF_UP`` set on the interface.

    ``networkctl up``/``down`` toggle exactly that flag (upstream ``link_up_or_down_now`` sets ``IFF_UP`` in a
      ``RTM_SETLINK``), so it is the observable state ``link_state`` reconciles against. The numeric
      ``Flags`` bitmask is authoritative; ``FlagsString`` (``"up,broadcast,running"``) is the fallback for a release
      that omits the number. A release that omits both (systemd 249 on Ubuntu 22.04)
      falls back to the ``/sys/class/net`` flags value read in the same round-trip, which exposes
      the same kernel bit.

    Args:
        item (dict[str, Any]): The ``item`` parameter.
        sysfs_flags (int | None, optional): The ``sysfs_flags`` parameter. Defaults to None.
    """
    flags = _opt_int(item.get("Flags"))
    if flags is not None:
        return bool(flags & _IFF_UP)
    names = item.get("FlagsString")
    if isinstance(names, str):
        return "up" in {token.strip() for token in names.split(",")}
    if sysfs_flags is not None:
        return bool(sysfs_flags & _IFF_UP)
    return False


def _parse_networkd_conf(rows: Iterable[str]) -> dict[str, str]:
    """Parse networkd manager config text into ``Section.Key`` -> value.

    Comment rows (``#``/``;``), blank lines and rows without a ``=`` are
      skipped; a ``[Section]`` header prefixes every later key, and a row before the first
      header keeps its bare key. Values stay the stripped raw text -- networkd's own
      units are case-sensitive INI files, so nothing is folded or coerced. Within one
      file the last assignment wins.

    Args:
        rows (Iterable[str]): The ``rows`` parameter.
    """
    config: dict[str, str] = {}
    section = ""
    for line in rows:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key:
            config[f"{section}.{key}" if section else key] = value.strip()
    return config


# --- Facts -------------------------------------------------------------------


class NetworkdUnitInfo(TypedDict):
    """``NetworkdUnitInfo`` response fields.

    Returned by [`NetworkdUnits`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnits].

    Attributes:
        kind (str): The unit kind -- ``network``, ``netdev`` or ``link``.
        path (str): The absolute path under ``/etc/systemd/network``.
        mode (str | None): The octal permission digits ``stat -c %a`` reports (no leading
            zero, e.g. ``"644"``); None when ``stat`` could not answer.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    kind: str
    path: str
    mode: str | None


def _sort_units(units: dict[str, NetworkdUnitInfo]) -> dict[str, NetworkdUnitInfo]:
    """Order unit entries the way the shell walk emits them (kind, then path).

    Args:
        units (dict[str, NetworkdUnitInfo]): The ``units`` parameter.
    """
    order = {kind: index for index, kind in enumerate(_UNIT_SUFFIXES)}
    return dict(
        sorted(
            units.items(),
            key=lambda item: (order.get(item[1]["kind"], len(order)), item[1]["path"]),
        )
    )


class NetworkdUnits:
    """The unit files systemd-networkd loads, as a dict of filename -> info.

    **Commands:**

    ```bash
        for f in /etc/systemd/network/*.network /etc/systemd/network/*.netdev /etc/systemd/network/*.link; do test -f "$f" && { m=$(stat -c %a -- "$f" 2>/dev/null); printf '#reemote-systemd-networkd-units %s %s
    ' "$f" "$m"; }; done || true
    ```

    **Returns:**

    ``dict[str, NetworkdUnitInfo]``

    ::: reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnitInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        so operations detect drift or stale files"). One round-trip walks the three
          glob groups; each file contributes only a marker row, never its content,
          because an interleaved ``cat`` walk loses every file's trailing newline
          through the transport's line split -- whole-file idempotence therefore
          compares [`NetworkdUnitFile`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnitFile] instead. An unmatched glob stays literal and fails ``test -f``,
          so a host with only ``.network`` files simply contributes no ``.netdev``/``.link`` rows,
          and an empty directory (very common: netplan writes ``/run/systemd/network``) reads as ``{}``.
          Keys are the basenames -- the name an operation takes -- and the dict keeps
          the walk's order: kind group first, then path. Vendor (``/usr/lib/systemd/network``) and volatile
          (``/run/systemd/network``) units are deliberately out of scope; this fact reports the
          admin-managed files the operations write. : Marker prefix printed before each
          unit file's row, followed by the path: and the octal mode, so ``parse`` can
          attribute each row to its file.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original, the inventory half of the proposal's ``NetworkdUnits``
    # ("path, file type and mode ... so operations detect drift or stale
    # files"). One round-trip walks the three glob groups; each file
    # contributes only a marker row, never its content, because an interleaved
    # ``cat`` walk loses every file's trailing newline through the transport's
    # line split -- whole-file idempotence therefore compares ``NetworkdUnitFile``
    # instead. An unmatched glob stays literal and fails ``test -f``, so a host
    # with only ``.network`` files simply contributes no ``.netdev``/``.link``
    # rows, and an empty directory (very common: netplan writes
    # ``/run/systemd/network``) reads as ``{}``. Keys are the basenames -- the
    # name an operation takes -- and the dict keeps the walk's order: kind
    # group first, then path. Vendor (``/usr/lib/systemd/network``) and
    # volatile (``/run/systemd/network``) units are deliberately out of scope;
    # this fact reports the admin-managed files the operations write.

    #: Marker prefix printed before each unit file's row, followed by the path
    #: and the octal mode, so ``parse`` can attribute each row to its file.
    MARKER = "#reemote-systemd-networkd-units"

    #: Shell used to list every managed unit file over SSH.
    COMMAND = (
        "for f in /etc/systemd/network/*.network "
        "/etc/systemd/network/*.netdev /etc/systemd/network/*.link; do "
        'test -f "$f" && { '
        'm=$(stat -c %a -- "$f" 2>/dev/null); '
        "printf '#reemote-systemd-networkd-units %s %s\\n' \"$f\" \"$m\"; "
        "}; done || true"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, NetworkdUnitInfo]:
        """Turn the walk's marker rows into the filename -> info dict.

        Unmanaged suffixes are skipped, a mode that is not all digits becomes None, and
          the result keeps the walk's kind-group then path order. Pure and testable.
        """
        units: dict[str, NetworkdUnitInfo] = {}
        for path, mode, _rows in _unit_rows(output, cls.MARKER):
            kind = _unit_kind(path)
            if kind is None:
                continue
            units[posixpath.basename(path)] = {
                "kind": kind,
                "path": path,
                "mode": _normalize_mode(mode),
            }
        return _sort_units(units)

    @classmethod
    async def process(cls, host: Host) -> dict[str, NetworkdUnitInfo]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: project the shared content store onto the
            # managed unit paths, taking the mode from the metadata rows the
            # install mutators leave behind (stored as the decimal digits of
            # the octal mode, so ``str`` renders the ``stat`` spelling).
            file_stats = getattr(host, "file_stats", {})
            units: dict[str, NetworkdUnitInfo] = {}
            for path in sorted(remote_files):
                kind = _unit_kind(path)
                if kind is None or not path.startswith(f"{_NETWORK_DIR}/"):
                    continue
                stats = file_stats.get(path)
                mode = stats.get("mode") if isinstance(stats, dict) else None
                units[posixpath.basename(path)] = {
                    "kind": kind,
                    "path": path,
                    "mode": str(mode) if mode is not None else None,
                }
            return _sort_units(units)
        # Real transport: the marker-delimited walk over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class NetworkdUnitFile:
    """The raw text of one systemd-networkd unit file, or None when absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the systemd-networkd unit file to read. | <em>required</em> |

    **Commands:**

    ```bash
    test -e <path> && { printf '#reemote-systemd-networkd-unit\\n'; cat -- <path>; }
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The marker distinguishes an existing-but-empty file ("") from a missing one
          (None), so a removal is gated on real existence. Any unit path reads here --
          the operation's ``/etc/systemd/network`` file as much as a ``/run`` or vendor copy a caller
          wants to diff against. : Marker printed before the ``cat``'d content, only
          when ``test -e``: passes, so ``process`` can tell an existing (possibly empty) file
          from a: missing one (no marker on stdout).

        Transport uses ``run_shell`` transport.
    """

    # A reemote original, added to the proposal's three facts because whole-file
    # idempotence needs the bytes: ``NetworkdUnits`` reports which files exist
    # and their mode, but only a single-file raw read can answer "is this file
    # already exactly the content I am about to write" (the ``SysctlFile`` /
    # ``DnfRepoFile`` pattern in-namespace). The marker distinguishes an
    # existing-but-empty file ("") from a missing one (None), so a removal is
    # gated on real existence. Any unit path reads here -- the operation's
    # ``/etc/systemd/network`` file as much as a ``/run`` or vendor copy a
    # caller wants to diff against.

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from a
    #: missing one (no marker on stdout).
    MARKER = "#reemote-systemd-networkd-unit"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        """
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam (shared with files.FileContents): decode the
            # content the simulated remote filesystem holds at the path.
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        # Real transport: cat the file over asyncssh behind the marker, so a
        # missing file (no marker) reads as None rather than empty content.
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class NetworkdLinkInfo(TypedDict):
    """``NetworkdLinkInfo`` response fields.

    Returned by [`NetworkdLinks`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdLinks].

    Attributes:
        index (int | None): The kernel interface index; None when the field is
            absent.
        type (str): The link type as ``networkctl`` prints it (``ether``, ``bridge``, ``loopback``,
            ...); empty when absent.
        administrative_state (str): What systemd-networkd was asked to do with the
            link -- ``pending``, ``initialized``, ``configuring``, ``configured``, ``unmanaged`` or ``failed``; empty when
            absent.
        operational_state (str): The carrier-level state -- ``routable``, ``enslaved``,
            ``no-carrier``, ``off``, ...; empty when absent.
        up (bool): Whether the kernel ``IFF_UP`` flag is set, the state ``link_state``
            reconciles.
        mac (str | None): The hardware address as ``bc:24:11:ee:3a:04``; None for a link-less
            interface.
        addresses (list[str]): Every address in ``address/prefixlen`` form.
        network_file (str | None): The ``.network`` file the link matched, which may live
            under ``/run/systemd/network`` (what netplan writes); None when the interface is unmanaged.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    index: int | None
    type: str
    administrative_state: str
    operational_state: str
    up: bool
    mac: str | None
    addresses: list[str]
    network_file: str | None


class NetworkdLinks:
    """The links systemd-networkd knows about, as a dict of name -> info.

    **Commands:**

    ```bash
        networkctl list --json=short && for d in /sys/class/net/*; do printf '#reemote-systemd-networkd-link-flags %s %s
    ' "${d##*/}" "$(cat "$d/flags" 2>/dev/null)"; done
    ```

    **Returns:**

    ``dict[str, NetworkdLinkInfo]``

    ::: reemote.modules.systemd_networkd.systemd_networkd.NetworkdLinkInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``--json=short`` emits one compact object whose ``Interfaces`` array carries every field this
          fact projects; the CLI emits an object, not a bare JSON list
          (a list-shaped document simply parses as ``{}``). The document's ``RoutingPolicyRules``
          array is out of scope. Malformed or empty output reads as ``{}`` -- an
          interface missing from the dict is "unknown to networkctl", which is what
          ``link_state`` needs to know. Systemd 249 (Ubuntu 22.04) omits both ``Flags`` and
          ``FlagsString`` from its JSON, so the same shell appends a ``/sys/class/net/<name>/flags`` marker per
          interface (``&&`` keeps a missing networkctl's exit 127 as the command's
          status); ``parse`` feeds the marker values into ``_link_is_up`` as the last-resort
          fallback. : Seam attribute holding a ``NetworkdLinkInfo``-shaped table per name.

        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``networkd_links`` state store,
          deep-copying simulated values before returning. ``parse`` works by returning
          ``deepcopy`` results so callers never mutate simulated state, returning ``{}``
          when input is empty or unmatched.
    """

    # ``--json=short`` emits one compact object whose ``Interfaces`` array
    # carries every field this fact projects; the proposal's assumption of a
    # bare JSON list is corrected here (a list-shaped document simply parses as
    # ``{}``). ``networkctl list`` is readable unprivileged on systemd 255, so
    # the read needs no elevation, and pyinfra's ``requires_command`` gate is
    # deliberately dropped: a host without systemd exits 127 and raises
    # ``CommandNotFoundError``. The document's ``RoutingPolicyRules`` array is
    # out of scope. Malformed or empty output reads as ``{}`` -- an interface
    # missing from the dict is "unknown to networkctl", which is what
    # ``link_state`` needs to know. Systemd 249 (Ubuntu 22.04) omits both
    # ``Flags`` and ``FlagsString`` from its JSON, so the same shell appends a
    # ``/sys/class/net/<name>/flags`` marker per interface (``&&`` keeps a
    # missing networkctl's exit 127 as the command's status); ``parse`` feeds
    # the marker values into ``_link_is_up`` as the last-resort fallback.

    #: Seam attribute holding a ``NetworkdLinkInfo``-shaped table per name.
    SEAM = "networkd_links"

    #: Marker prefix for the per-interface sysfs flags rows appended after the
    #: JSON document, followed by the interface name and its flags value.
    FLAGS_MARKER = "#reemote-systemd-networkd-link-flags"

    #: Shell used to read the link table over SSH.
    COMMAND = (
        "networkctl list --json=short && "
        "for d in /sys/class/net/*; do "
        "printf '#reemote-systemd-networkd-link-flags %s %s\\n' "
        '"${d##*/}" "$(cat "$d/flags" 2>/dev/null)"; '
        "done"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, NetworkdLinkInfo]:
        """Project the ``Interfaces`` array onto the public per-link records.

        Marker rows appended by ``COMMAND`` carry each interface's kernel flags from sysfs,
          the ``IFF_UP`` fallback for a release whose JSON omits both ``Flags`` and ``FlagsString``
          (systemd 249). An entry without a usable ``Name`` is skipped; every other field
          degrades to its documented empty value rather than raising, so one unexpected
          release cannot lose the whole table. Pure and testable.
        """
        json_lines: list[str] = []
        sysfs_flags: dict[str, int] = {}
        prefix = f"{cls.FLAGS_MARKER} "
        for line in output:
            if line.startswith(prefix):
                name, _, raw = line[len(prefix) :].rpartition(" ")
                parsed = _sysfs_flags(raw)
                if name and parsed is not None:
                    sysfs_flags[name] = parsed
            else:
                json_lines.append(line)
        interfaces = _json_object(json_lines).get("Interfaces")
        if not isinstance(interfaces, list):
            return {}
        links: dict[str, NetworkdLinkInfo] = {}
        for item in interfaces:
            if not isinstance(item, dict):
                continue
            name = _opt_str(item.get("Name"))
            if name is None:
                continue
            links[name] = {
                "index": _opt_int(item.get("Index")),
                "type": _opt_str(item.get("Type")) or "",
                "administrative_state": _opt_str(item.get("AdministrativeState"))
                or "",
                "operational_state": _opt_str(item.get("OperationalState")) or "",
                "up": _link_is_up(item, sysfs_flags.get(name)),
                "mac": _format_hardware_address(item.get("HardwareAddress")),
                "addresses": _format_addresses(item.get("Addresses")),
                "network_file": _opt_str(item.get("NetworkFile")),
            }
        return links

    @classmethod
    async def process(cls, host: Host) -> dict[str, NetworkdLinkInfo]:
        links = getattr(host, cls.SEAM, None)
        if links is not None:
            # SimulatedHost seam: callers receive a copy, never mutable state.
            return deepcopy(links)
        # Real transport: the JSON document plus the sysfs flag markers over
        # asyncssh in one round-trip.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class NetworkdConfig:
    """The effective systemd-networkd manager configuration, key -> value.

    **Commands:**

    ```bash
        for f in /etc/systemd/networkd.conf /etc/systemd/networkd.conf.d/*.conf; do test -f "$f" && { printf '#reemote-systemd-networkd-conf %s
    ' "$f"; cat -- "$f"; }; done || true
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        systemd-networkd's own configuration is ``networkd.conf`` plus
        ``networkd.conf.d/*.conf`` drop-ins -- ``systemd-networkd.service`` drop-ins are
        systemd's unit-file business and are what
        [`systemd.dropin`][reemote.modules.systemd.systemd.dropin] manages, and
        ``/run/systemd/resolve`` belongs to systemd-resolved, a different daemon. Keys
        are flattened to ``Section.Key`` (``Network.WatchdogSec``, ``Resolve.MDNS``)
        because the sections are only a namespacing device in this file format, and a
        single flat mapping is the *effective* answer: drop-ins are read after the main
        file and an earlier assignment is overwritten, matching networkd's
        last-one-wins behaviour. Ubuntu's default ``networkd.conf`` comments out every
        row, so a stock host reads ``{}`` rather than a wall of defaults. A marker
        prefix is printed before each file's content, followed by its path.

        Transport uses ``run_shell`` transport.
    """

    # The proposal's ``NetworkdConfig`` ("reads drop-ins or overrides"), with
    # its scope settled: systemd-networkd's own configuration is
    # ``networkd.conf`` plus ``networkd.conf.d/*.conf`` drop-ins -- the
    # ``systemd-networkd.service`` drop-ins the proposal also named are
    # systemd's unit-file business and are what ``systemd.dropin`` manages, and
    # ``/run/systemd/resolve`` belongs to systemd-resolved, a different
    # daemon. Keys are flattened to ``Section.Key`` (``Network.WatchdogSec``,
    # ``Resolve.MDNS``) because the sections are only a namespacing device in
    # this file format, and a single flat mapping is the *effective* answer:
    # drop-ins are read after the main file and an earlier assignment is
    # overwritten, matching networkd's last-one-wins behaviour. Ubuntu's
    # default ``networkd.conf`` comments out every row, so a stock host reads
    # ``{}`` rather than a wall of defaults.

    #: Marker prefix printed before each file's content, followed by its path.
    MARKER = "#reemote-systemd-networkd-conf"

    #: Shell used to gather the manager configuration files over SSH.
    COMMAND = (
        "for f in /etc/systemd/networkd.conf "
        "/etc/systemd/networkd.conf.d/*.conf; do "
        'test -f "$f" && { '
        "printf '#reemote-systemd-networkd-conf %s\\n' \"$f\"; "
        'cat -- "$f"; }; done || true'
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Merge the marker-delimited sections into the effective mapping.

        Files are merged in the order the walk emitted them (main file first, drop-ins
          sorted), so a later file wins; within a file a later row wins. Pure and testable.
        """
        config: dict[str, str] = {}
        for _path, _mode, rows in _unit_rows(output, cls.MARKER):
            config.update(_parse_networkd_conf(rows))
        return config

    @classmethod
    async def process(cls, host: Host) -> dict[str, str]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: project the shared content store onto the
            # manager paths, main file before its sorted drop-ins.
            paths = sorted(
                path
                for path in remote_files
                if path == _CONF_FILE
                or (path.startswith(f"{_CONF_DIR}/") and path.endswith(".conf"))
            )
            config: dict[str, str] = {}
            for path in paths:
                config.update(
                    _parse_networkd_conf(remote_files[path].decode("utf-8").splitlines())
                )
            return config
        # Real transport: the marker-delimited walk over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


def _spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool path ``network_unit`` uploads to.

    Same sha1-derived-directory scheme as the other spool-and-install namespaces: the
      name is a function of the managed path, so it is identical across the two deploy
      phases (a per-materialization temp name would diverge and trip the determinism
      guard) while two managed units get two spools, and the elevated install ``rm -rf``s
      the whole directory so no leftover lands in ``/tmp``. The directory stays
      world-writable ``/tmp`` because the *unprivileged* scp has to create it; on a
      multi-tenant host the spool is still a symlink-race exposure (the trade-off every
      spool-and-install operation here makes).

    Args:
        dest (str): The ``dest`` parameter.
    """

    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-systemd-networkd-{digest}/{posixpath.basename(dest)}"


@dataclass(frozen=True)
class NetworkdFileUploadCommand(TransferCommand):
    """Spool unit-file content to a ``/tmp`` path on the target.

    The first half of ``network_unit``'s write direction and a *non-shell* descriptor: it
      copies the content over the connection's scp channel via ``Host.upload_file`` rather than
      running shell text, so it has no ``shell()`` and its loggable form is the ``__str__``
      rendering ``command_shell`` falls back to. Like the other namespaces' upload descriptors the
      content is the text the operation writes (a plain ``str`` -- hashable and
      identical across phases), wrapped in a fresh ``io.BytesIO`` only at transfer time. The
      copy rides as the login user (transfers are unprivileged, so the request's ``sudo``
      does not apply), which is why the spool path is world-writable ``/tmp`` and not the
      root-owned unit directory.

    Yielded by [`network_unit`][reemote.modules.systemd_networkd.systemd_networkd.network_unit] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the unit-file text the operation writes
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <networkd unit> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the content lands inside
        # a sha1-derived /tmp directory, so mkdir -p it first. Unprivileged:
        # /tmp is world-writable, so the login user can create the directory.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class NetworkdFileInstallCommand(Command):
    """Install the spooled unit file ``0644``, then remove the spool dir.

    The second half of ``network_unit``'s write direction and the elevated one: writing under
      ``/etc`` needs root, so the request is flagged ``sudo=True`` and the whole sequence is
      wrapped in ``sh -c`` -- a bare ``sudo`` prefix would elevate only the first command
      of the ``&&`` chain. The sequence creates the directory (``mkdir -p``: a minimal host
      has no ``/etc/systemd/network`` yet), copies the spooled content over the target, chmods it ``0644``
      (the mode ``systemd.network`` documents for unit files; a ``.link`` file that needs to stay
      root-only is better managed by [`files.install`][reemote.modules.files.files.install]) and removes the whole sha1-derived spool
      directory. All paths are shell-quoted.

    Yielded by [`network_unit`][reemote.modules.systemd_networkd.systemd_networkd.network_unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str  # where NetworkdFileUploadCommand wrote the content
    dest: str  # the /etc/systemd/network/<name> path

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} && "
            f"cp {spool} {dest} && "
            f"chmod 0644 {dest} && "
            f"rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class NetworkdFileRemoveCommand(Command):
    """``rm -f <path>``: delete a systemd-networkd unit file.

    The removal mutation ``network_unit(present=False)`` yields when [`NetworkdUnitFile`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnitFile] reports the file present. ``rm -f``
      tolerates an absent path, and deleting under ``/etc`` needs root, so flag the
      request ``sudo=True`` (or ``su=True``). The path is shell-quoted.

    Yielded by [`network_unit`][reemote.modules.systemd_networkd.systemd_networkd.network_unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class NetworkctlCommand(Command):
    """One ``networkctl <action> [<interface> ...]`` invocation.

    ``action`` is ``up`` or ``down`` (toggle the kernel ``IFF_UP`` flag), ``renew`` (ask for a
      fresh DHCP lease), ``reconfigure`` (re-apply the matching ``.network``/``.netdev`` to the listed
      links *without* re-reading the unit files) or ``reload`` (re-read the unit files,
      then reconfigure the matching interfaces). ``interfaces`` is empty only for ``reload``;
      every name is shell-quoted, and ``action`` is a ``Literal`` that call sites select
      from, never user text. The mutating actions need root (networkctl asks the bus for
      a privileged write), so flag the request ``sudo=True``.

    Yielded by [`network_unit`][reemote.modules.systemd_networkd.systemd_networkd.network_unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``interfaces``.
    """

    action: Literal["up", "down", "renew", "reconfigure", "reload"]
    interfaces: tuple[str, ...] = ()

    def shell(self) -> str:
        targets = "".join(f" {shlex.quote(name)}" for name in self.interfaces)
        return f"networkctl {self.action}{targets}"


async def network_unit(
    ctx: OpContext,
    filename: str,
    content: str | None = None,
    present: bool = True,
    reload: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure one systemd-networkd unit file under ``/etc/systemd/network``.

    Args:
        ctx (OpContext): Execution context for the operation.
        filename (str): The bare unit filename to manage (``20-eth0.network``, ``10-br0.netdev`` or
            ``90-lan.link``). A directory component is rejected -- the operation always writes
            under ``/etc/systemd/network`` -- and the suffix must be one of those three.
        content (str | None, optional): The whole file text, compared against
            [`NetworkdUnitFile`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnitFile] byte for byte (so the caller owns the trailing newline). Required
            when ``present=True``; ignored when it is False. Defaults to None.
        present (bool, optional): Whether the file should exist. ``False`` removes it.
            Defaults to True.
        reload (bool, optional): Chain ``networkctl reload`` after a *changed* write or removal of
            a ``.network``/``.netdev`` file, the step that makes the daemon re-read its units and
            reconfigure matching links. A ``.link`` write never chains it (systemd-udevd
            owns those files) and an unchanged file never chains it either. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    networkctl reload
    ```

    The spool transfer + elevated install (+ reload) when the content differs, or a
      removal (+ reload) when ``present=False`` and the file exists.

    Descriptor types yielded on changes: ``NetworkdFileUploadCommand``, ``NetworkdFileInstallCommand``, ``NetworkdFileRemoveCommand``, ``NetworkctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd_networkd

        # A DHCP client on the WAN link. Changing the address or default
        # route of the interface you are connected through can drop the
        # session, so review the dry-run plan first.
        yield op(
            systemd_networkd.network_unit,
            name="DHCP on eth0",
            filename="20-eth0.network",
            content="[Match]\\nName=eth0\\n\\n[Network]\\nDHCP=yes\\n",
            sudo=True,
        )

        # Stage the file without touching the running configuration.
        yield op(
            systemd_networkd.network_unit,
            name="Bridge netdev (deferred)",
            filename="10-br0.netdev",
            content="[NetDev]\\nName=br0\\nKind=bridge\\n",
            reload=False,
            sudo=True,
        )

        # Remove a unit a previous deploy left behind.
        yield op(
            systemd_networkd.network_unit,
            name="Retire the static address",
            filename="30-legacy.network",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NetworkdUnitFile`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdUnitFile].
        Early-return gates skip yielding when ``not present`` or ``content == current`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``NetworkdFileUploadCommand`` then ``NetworkdFileInstallCommand`` then ``NetworkdFileRemoveCommand``
          then ``NetworkctlCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A reemote original adapting the proposal's ``network_unit``. Three
    # deviations: the proposal's parameter is ``name``, which ``op()`` already
    # reserves for the request label, so this one is ``filename``; the
    # proposed ``src``/template input is dropped in favour of ``content``
    # (render a template in the deploy and pass the text, or compose
    # ``files.put`` for a binary source); and the proposal's unconditional
    # ``yield "networkctl reload"`` is gated on an actual change and on the
    # unit kind. The whole-file model (compare ``NetworkdUnitFile``) rather
    # than a keyed edit: networkd units are sectioned INI files whose meaning
    # depends on the section, and ``[Match]`` in particular is a matcher, not
    # a key to overwrite. Writing, removing and reloading all need root: flag
    # the request ``sudo=True`` (the transfer stays unprivileged regardless).
    path = _unit_path(filename)
    kind = _unit_kind(filename)
    reloads = reload and kind in _RELOAD_KINDS
    current = await ctx.facts.get(NetworkdUnitFile, path)

    if not present:
        if current is None:
            ctx.reason = f"networkd unit already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"networkd unit {path} present, will remove"
        yield NetworkdFileRemoveCommand(path=path)
        if reloads:
            yield NetworkctlCommand(action="reload")
        return

    if content is None:
        raise ValueError("network_unit requires content when present=True")
    if content == current:
        ctx.reason = f"networkd unit already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = f"networkd unit {path} missing or differs from the content"
    spool = _spool_path(path)
    yield NetworkdFileUploadCommand(content=content, dest=spool)
    yield NetworkdFileInstallCommand(spool=spool, dest=path)
    if reloads:
        yield NetworkctlCommand(action="reload")


async def link_state(
    ctx: OpContext,
    interface: str,
    up: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a link's administrative state (``IFF_UP``) matches the request.

    Args:
        ctx (OpContext): Execution context for the operation.
        interface (str): The interface name as ``networkctl list`` reports it.
        up (bool, optional): True brings the link up with ``networkctl up``; False takes it
            down with ``networkctl down``. Note that taking down the interface carrying the
            connection drops the session. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    networkctl list
    networkctl up
    networkctl down
    ```

    One ``networkctl up``/``down`` when the kernel flag differs from the request.

    Descriptor types yielded on changes: ``NetworkctlCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, systemd_networkd

        # Bring a freshly cabled bridge port up (needs root: networkctl asks
        # the bus for a privileged write).
        yield op(
            systemd_networkd.link_state,
            name="Enable br0",
            interface="br0",
            sudo=True,
        )

        # Take an unused interface down.
        yield op(
            systemd_networkd.link_state,
            name="Disable the spare NIC",
            interface="eth1",
            up=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NetworkdLinks`][reemote.modules.systemd_networkd.systemd_networkd.NetworkdLinks].
        Early-return gates skip yielding when ``info['up'] == up`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``NetworkctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Idempotence reads the kernel flag rather than networkd's
    # ``AdministrativeState``: ``configured``/``unmanaged`` describes what the
    # *daemon* thinks it owns, and an unmanaged link can still be up (every
    # bridge on the verified host). ``networkctl up``/``down`` is a plain
    # ``RTM_SETLINK`` of ``IFF_UP`` upstream, so the flag is the state the
    # command changes and the state worth comparing. An interface missing from
    # the fact is a hard error rather than a silent no-op -- guessing that a
    # typo'd name is "already down" would leave a NIC enabled. ``.link``
    # renaming (Policy) is out of scope: the name here is the current one.
    links = await ctx.facts.get(NetworkdLinks)
    info = links.get(interface)
    if info is None:
        raise OperationError(
            f"interface {interface!r} is not known to networkctl; "
            "check `networkctl list` before changing its link state."
        )
    if info["up"] == up:
        ctx.reason = f"link {interface} is already {'up' if up else 'down'}"
        return
    action = "up" if up else "down"
    ctx.changed = True
    ctx.reason = f"link {interface} is {'down' if up else 'up'}, will bring {action}"
    yield NetworkctlCommand(action=action, interfaces=(interface,))


async def reconfigure_links(
    ctx: OpContext,
    interfaces: tuple[str, ...],
    renew: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ask systemd-networkd to re-apply its configuration to given links.

    Args:
        ctx (OpContext): Execution context for the operation.
        interfaces (tuple[str, ...]): The interfaces to reconfigure; at least one. A
            tuple, not a list: ``op()`` rejects unhashable arguments.
        renew (bool, optional): Ask for a fresh DHCP lease (``networkctl renew``) instead of
            re-applying the unit files (``networkctl reconfigure``). Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    networkctl renew
    networkctl reconfigure
    ```

    One ``networkctl reconfigure``/``renew`` naming every interface.

    Descriptor types yielded on changes: ``NetworkctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, systemd_networkd

        # Apply an out-of-band unit change without reloading the files.
        yield op(
            systemd_networkd.reconfigure_links,
            name="Reapply networkd to the WAN links",
            interfaces=("eth0", "eth1"),
            sudo=True,
        )

        # Renew the DHCP lease on one interface.
        yield op(
            systemd_networkd.reconfigure_links,
            name="Renew eth0's lease",
            interfaces=("eth0",),
            renew=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``NetworkctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Deliberately STATELESS (the ``firewalld.reload`` precedent): there is no
    # fact that records "these links already have this unit applied", so every
    # request yields and reports a change. Deploys that want convergence
    # instead let ``network_unit``'s chained reload do the work and only call
    # this operation as an explicit remediation step. Note the upstream
    # distinction the proposal blurred: ``reconfigure`` does *not* re-read the
    # unit files (``reload`` does), and a ``.link`` file is never applied by
    # either -- that is systemd-udevd's job.
    if not interfaces:
        raise ValueError("reconfigure_links requires at least one interface")
    action = "renew" if renew else "reconfigure"
    names = tuple(interfaces)
    ctx.changed = True
    ctx.reason = f"networkctl {action} {', '.join(names)} will run"
    yield NetworkctlCommand(action=action, interfaces=names)


async def reload(
    ctx: OpContext,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reload systemd-networkd's unit files and reconfigure matching links.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    networkctl reload
    ```

    One ``networkctl reload``.

    Descriptor types yielded on changes: ``NetworkctlCommand``.

    Examples:

        ```python
        from reemote import op, systemd_networkd

        # Pick up unit files that were installed by another namespace
        # (``files.put``, a template role) -- needs root, and can change the
        # addressing of the interface carrying the connection.
        yield op(systemd_networkd.reload, name="Re-read networkd units", sudo=True)
        ```

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``networkctl reload will run``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``NetworkctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Deliberately STATELESS (the ``selinux.restorecon`` / ``apt.update`` /
    # ``firewalld.reload`` precedent): every request yields and reports a
    # change, so the proposal's ``force`` parameter is unnecessary -- forcing is
    # the only mode. The proposal's companion ``systemd.daemon_reload`` is
    # deliberately *not* chained: ``systemctl daemon-reload`` refreshes
    # systemd's service unit files, which networkd's ``.network``/``.netdev``
    # units are not, and on a host where networkd is unmasked it would touch
    # the manager for no effect. Compose ``systemd.daemon_reload`` in the
    # deploy when a ``systemd-networkd.service`` drop-in changed too.
    ctx.changed = True
    ctx.reason = "networkctl reload will run"
    yield NetworkctlCommand(action="reload")


__all__ = [
    "NetworkctlCommand",
    "NetworkdConfig",
    "NetworkdFileInstallCommand",
    "NetworkdFileRemoveCommand",
    "NetworkdFileUploadCommand",
    "NetworkdLinkInfo",
    "NetworkdLinks",
    "NetworkdUnitFile",
    "NetworkdUnitInfo",
    "NetworkdUnits",
    "link_state",
    "network_unit",
    "reconfigure_links",
    "reload",
]
