# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``ufw`` module: facts and operations in one source.
#
# Fact side: ``UfwStatus`` (active flag, logging level and the three default policies
# from ``ufw status verbose`` -- the standalone ``DefaultPolicy``/``defaults`` facts are
# folded into this one record, following the iptables module's
# IptablesDefaultPolicies precedent), ``UfwRules`` (the numbered ruleset from ``ufw
# status numbered``, parsed into structured ``UfwRule`` entries with
# port/protocol/app/address decomposition, source ports, v6 markers, input/output
# interfaces, log flags and comments) and ``UfwApplications`` (the installed application
# profiles from ``ufw app list``). Like every fact they are phase-unaware: their
# ``process`` coroutine just gathers the raw value.
#
# Privilege note: ``ufw status`` needs root on the target. Every
# root-read fact is two-tier: the cheap tier runs the command and a
# passwordless ``sudo -n`` retry in one shell (never prompts,
# side-effect free, safe under the across-host fan-out), and when that
# tier reports a *denial* -- a permission error or sudo asking for a
# password -- the fact re-reads elevated through
# ``run_shell_privileged`` (the iptables module's precedent; the
# run-as user and any password come from the inventory privilege data,
# never from an operation). The contract is truthful data on every host
# the configured elevation can reach: a denial the elevation cannot
# clear raises ``PrivilegeError`` rather than reading a false-inactive
# default, and a missing ufw raises ``CommandNotFoundError``. The
# operations below flag their commands ``sudo=True`` at the ``op()``
# call site.
#
# Operation side: ``ufw.state`` (enable/disable, idempotent on UfwStatus;
# the Discussion's separate enable/disable pair collapsed into one
# bidirectional operation), ``ufw.default_policy`` (incoming/outgoing/
# routed fallback policy, idempotent on UfwStatus), ``ufw.rule`` (the core
# add/delete surface -- ports, multiports, ranges, application profiles
# via ``app``, source/destination restrictions, interfaces, logging,
# comments, route rules and positional inserts, idempotent on UfwRules),
# ``ufw.logging`` (off/on/low/medium/high/full, idempotent on UfwStatus)
# and ``ufw.reset`` (stateless destructive reset to installation
# defaults).
#
# Deliberately absent (decided with the developer): the Proposal's
# ``ipv6`` toggle on the state operation -- ufw has no CLI for it (IPv6
# support is IPV6=yes in /etc/default/ufw, a files.edit recipe's job), and
# ufw manages both families together, so the rule operation needs no
# ``version`` argument either: an address-less rule is matched against its
# IPv4 row and ufw maintains the ``(v6)`` twin itself, while a rule with an
# IPv6 address is v6-only. A separate ``ufw.application`` operation -- the
# ``app`` parameter on ``rule`` covers profiles in one idempotence path.
# A standalone defaults fact -- UfwStatus already answers it. Bulk rule
# lists -- ``op()`` arguments must be hashable, so ``port`` accepts a
# tuple (rendered as one ufw multiport), not a list of rule dicts. A
# ``reload`` operation -- ufw applies every mutation immediately; reloading
# the backend is Shell-action territory. Route rules expose input and output
# interfaces through ``interface_in``/``interface_out`` (the backward-compatible
# ``interface`` spelling remains the input interface); ``log-all`` stays
# raw-shell territory.
#
# Operations are async generators that receive an ``OpContext``, await
# facts, set ``ctx.changed``/``ctx.reason``, and yield command
# descriptors; they never touch the host directly.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host, PrivilegeUnavailableError

# --- Shared helpers ----------------------------------------------------------


class _ReadDenied:
    """Sentinel type: a root read the login user could not make.

    Answered both by a refusal (the login user and the in-shell ``sudo -n`` retry were
      denied) and by an escalation tier with no usable tool at all -- in both cases the
      state is not observable from where the fact stands, and the caller decides what
      that reads as.
    """


#: The single sentinel instance ``_root_read`` returns when the probe failed
#: with a *denial* signature; the fact's ``process`` re-reads elevated on it.
#: A private object, so no command output can ever compare equal to it.
_DENIED = _ReadDenied()

#: Case-insensitive fragments that identify a refusal to read as root, as
#: opposed to a legitimate empty state or an ordinary command failure: the
#: ufw permission errors and ``sudo -n``'s password exhaustion. The
#: elevated re-read never triggers on plain emptiness (an inactive ufw
#: legitimately prints just ``Status: inactive``) or on a bare non-zero
#: exit.
_DENIAL_MARKERS = (
    "permission denied",
    "operation not permitted",
    "must be root",
    "need to be root",
    "need root",
    "a password is required",
)

#: The escalation tool the cheap probe tier retries through. It stays
#: ``sudo`` -- the overwhelmingly common passwordless tool, and the one
#: every documented ``COMMAND`` shell shows -- because a host without it
#: is handled by ``_root_read``'s classification below rather than by
#: re-rendering the probe (issue #78).
_PROBE_TOOL = "sudo"

#: The signatures of the probe tool *itself* being absent, as a stock
#: Alpine image (doas-only, no sudo) reports them. That failure says
#: nothing about the target command, so it must not read as the target's
#: absence.
_PROBE_TOOL_MISSING = (
    f"{_PROBE_TOOL}: not found",
    f"{_PROBE_TOOL}: command not found",
)


def _root_read_shell(command: str) -> str:
    """Wrap a root-read command with the cheap passwordless ``sudo -n`` tier.

    The first tier still runs as the login user, so a root login or a NOPASSWD sudoers
      rule answers in one round trip without ever touching the elevation layer (facts
      stay side-effect free and prompt-free). Nothing is masked: the denial text and the
      exit status survive for ``_root_read`` to classify, and a missing binary is no longer
      hidden behind ``|| true``. A host with no ``sudo`` at all fails this tier with exit
      127, which ``_root_read`` reads as a denial so the elevated tier can pick the host's own
      tool.

    Args:
        command (str): The ``command`` parameter.
    """
    return f"{command} || {_PROBE_TOOL} -n {command}"


def _drop_probe_tool_noise(text: str) -> str:
    """The lowercased failure text with the probe tool's own complaint removed.

    Returned unchanged when the tool did not complain, so a caller tells "the retry
      tier could not run at all" from "the target binary is missing" by comparing the
      two.

    Args:
        text (str): The ``text`` parameter.
    """
    kept = [
        line
        for line in text.splitlines()
        if not any(marker in line for marker in _PROBE_TOOL_MISSING)
    ]
    return "\n".join(kept)


async def _root_read(host: Host, command: str) -> str | _ReadDenied:
    """Run one root-read probe over the raw transport and classify it.

    A missing ufw surfaces as ``CommandNotFoundError`` (either tier reports the absence as ``command not found``),
      and a denial -- permission error or ``sudo -n`` asking for a password -- surfaces as
      the ``_DENIED`` sentinel, which the fact's ``process`` turns into one elevated re-read
      through ``run_shell_privileged``. Every other outcome, including the legitimate ``Status: inactive`` print of a
      disabled firewall, returns the stdout for the fact's parser. A host shipping no
      ``sudo`` makes the retry tier itself fail with 127; that is a missing *escalation
      tool*, not a missing target binary, so it also reads as ``_DENIED`` and the elevated
      re-read picks the host's own tool.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """
    shell = _root_read_shell(command)
    result = await host.run_shell_result(shell)
    if result.exit_status != 0:
        combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        # What is left of the failure once the retry tier's own complaint
        # is set aside: the target command's answer on its own.
        target = _drop_probe_tool_noise(combined)
        target_missing = "command not found" in target or ": not found" in target
        if target_missing or (result.exit_status == 127 and target == combined):
            # The target binary is absent -- it said so, or the probe tool
            # ran fine and the 127 is the target's own. A 127 from a
            # missing probe tool is deliberately not this branch.
            raise CommandNotFoundError(
                host.name, shell, result.exit_status, result.stderr
            )
        if target != combined or any(marker in combined for marker in _DENIAL_MARKERS):
            return _DENIED
    return result.stdout or ""


def _seam_denied(host: Host, privileged: bool) -> bool:
    """Whether the SimulatedHost seam should answer the denial sentinel.

    The ``firewall_reads_denied`` field models a login that can read the firewall state neither directly
      nor through passwordless sudo; only the unprivileged tier honours it, so the
      elevated re-read of the same seam succeeds offline exactly as ``run_shell_privileged`` does over
      SSH.

    Args:
        host (Host): The ``host`` parameter.
        privileged (bool): The ``privileged`` parameter.
    """
    return not privileged and bool(getattr(host, "firewall_reads_denied", False))


# A port token as ufw prints it: a single port, a comma multiport or a
# colon range (``22``, ``80,443``, ``8000:8010``).
_PORT_PATTERN = re.compile(r"\d+(?:[,:]\d+)*")

# An address/CIDR token: hex digits, dots and colons with an optional
# prefix length. The digit/colon requirement keeps hex-letter words
# (``cafe``) from reading as addresses.
_ADDR_PATTERN = re.compile(r"[0-9A-Fa-f:.]+(?:/\d+)?")

# The numbered-row skeleton: ``[ N] <To> <ACTION> <DIR> <From>`` with the
# action words as the anchor (the To column can overflow its 26-character
# padding, so fixed-width slicing would misparse long targets).
_RULE_LINE_PATTERN = re.compile(r"^\[\s*(\d+)\]\s+(.*)$")
_ACTION_PATTERN = re.compile(r"\s+(ALLOW|DENY|REJECT|LIMIT)\s+(IN|OUT|FWD)\s+")

# The trailing attribute group ufw appends after the From column: the log
# flag and (in numbered output) a redundant ``out`` marker. ``(v6)`` is
# deliberately not matched here -- it belongs to the location text.
_ATTRIB_PATTERN = re.compile(r"\s+\((log(?:-all)?(?:, out)?|out)\)$")


def _looks_like_address(token: str) -> bool:
    """Whether a location token is an address/CIDR rather than a word.

    Args:
        token (str): The ``token`` parameter.
    """
    return bool(_ADDR_PATTERN.fullmatch(token)) and any(
        char in token for char in "0123456789:"
    )


def _parse_location(text: str) -> dict[str, str | bool]:
    """Decompose one To/From column into its parts. Pure and testable.

    ufw builds each column as ``[address] [port|app][/protocol] [(v6)] [on interface]`` (the backend_iptables ``get_status`` format): the
      interface suffix comes last, then the v6 marker, then the protocol suffix. An
      ``Anywhere/tcp`` column is a protocol-only rule -- the ``/proto`` suffix is stripped before
      the address/port split, while a CIDR's ``/24`` (all digits) stays part of the
      address.

    Args:
        text (str): The ``text`` parameter.
    """
    text = text.strip()
    interface = ""
    match = re.search(r" on (\S+)$", text)
    if match:
        interface = match.group(1)
        text = text[: match.start()]
    v6 = text.endswith(" (v6)")
    if v6:
        text = text[: -len(" (v6)")]
    protocol = ""
    head, slash, suffix = text.rpartition("/")
    if slash and suffix and not suffix.isdigit():
        protocol = suffix
        text = head
    tokens = text.split()
    port = ""
    if tokens and _PORT_PATTERN.fullmatch(tokens[-1]):
        port = tokens.pop()
    address = ""
    if tokens and (tokens[0] == "Anywhere" or _looks_like_address(tokens[0])):
        address = tokens.pop(0)
    app = " ".join(tokens)
    return {
        "address": address or "Anywhere",
        "port": port,
        "protocol": protocol,
        "app": app,
        "v6": v6,
        "interface": interface,
    }


def _parse_rule_line(line: str) -> "UfwRule | None":
    """Parse one ``ufw status numbered`` row into a ``UfwRule``. Pure.

    Returns None for every non-rule line (the status header, the To/Action/From table
      header, blank lines). The comment is split off first (``" # "``), then the action
      words anchor the column split, then the trailing ``(log)``/ ``(log-all)``/ ``(out)``
      attribute group is stripped from the From column before both locations are
      decomposed. ``log-all`` reads as ``log=True`` -- the fact records that the rule logs, not
      which log type (the rule operation only sets ``log``).

    Args:
        line (str): The ``line`` parameter.
    """
    match = _RULE_LINE_PATTERN.match(line)
    if not match:
        return None
    number = int(match.group(1))
    rest = match.group(2)
    comment = ""
    if " # " in rest:
        rest, _, comment = rest.partition(" # ")
    action_match = _ACTION_PATTERN.search(rest)
    if not action_match:
        return None
    to_text = rest[: action_match.start()]
    from_text = rest[action_match.end() :]
    log = False
    attrib = _ATTRIB_PATTERN.search(from_text)
    if attrib:
        log = "log" in attrib.group(1)
        from_text = from_text[: attrib.start()]
    to = _parse_location(to_text)
    source = _parse_location(from_text)
    return UfwRule(
        number=number,
        action=action_match.group(1),
        direction=action_match.group(2),
        log=log,
        v6=bool(to["v6"] or source["v6"]),
        to_addr=str(to["address"]),
        port=str(to["port"]),
        protocol=str(to["protocol"] or source["protocol"]),
        app=str(to["app"]),
        from_addr=str(source["address"]),
        from_port=str(source["port"]),
        interface=(
            str(source["interface"])
            if action_match.group(2) == "FWD"
            else str(to["interface"] or source["interface"])
        ),
        interface_out=(
            str(to["interface"]) if action_match.group(2) == "FWD" else ""
        ),
        comment=comment.strip(),
    )


# One ``### tuple ###`` line of the user.rules files. UFW's field order is
# ``<action> <protocol> <dport> <dst> <sport> <src>`` plus a tail: a plain
# rule ends with its ``<ifaces>`` spelling, an application-profile rule
# rides two fields before it (``<dapp> <sapp>``, a profile name with its
# spaces written ``%20`` and ``-`` for "no profile"), and a comment always
# rides last as ``comment=<hex>`` (the text hex-encoded by ufw). A route
# action is ``route:<action>``, a logged action carries a ``_log`` suffix
# and paired interfaces use ``in_<iface>!out_<iface>``. ufw accepts a
# 6..9-field tuple: the short forms are its upgrade path, which simply
# spells no ``<ifaces>`` and so means the default ``in`` direction.
_TUPLE_PATTERN = re.compile(
    r"^### tuple ### (\S+) (\S+) (\S+) (\S+) (\S+) (\S+)(?: (.*))?$"
)

# The ``comment=`` payload: lower-case hex, as ufw's own writer emits it.
_TUPLE_COMMENT_PATTERN = re.compile(r"[0-9a-f]+")


def _parse_tuple_line(line: str, *, v6: bool, number: int) -> "UfwRule | None":
    """Parse one ``### tuple ###`` user.rules line into a ``UfwRule``. Pure.

    Returns None for a token shape the numbered listing does not model (an unknown
      direction, an unparsable comment hex, more trailing fields than the profile
      spelling ufw writes). The addresses normalize through ``_normalize_addr``, so a v4 row's
      ``0.0.0.0/0`` and a v6 row's ``::/0`` both read ``Anywhere`` exactly as the ``ufw status`` columns
      do; ``v6`` comes from the file the line was read from, not the address spellings.

    A profile row gives up the fields the listing hides with it: ufw's non-verbose
      status prints ``<dapp>`` where the port would go (and ``<sapp>`` likewise on the From
      side) and suppresses the ``/proto`` suffix for the whole rule, so an app tuple reads
      ``app`` with an empty ``port``, ``from_port`` and ``protocol``. That keeps the stored file and
      the numbered listing two spellings of one rule -- which is what the rule operation
      matches against and what the ``ufw_rules`` seam stores.

    Args:
        line (str): The ``line`` parameter.
        v6 (bool): The ``v6`` parameter.
        number (int): The ``number`` parameter.
    """
    match = _TUPLE_PATTERN.match(line.strip())
    if not match:
        return None
    (
        action_word,
        protocol,
        port,
        to_addr,
        from_port,
        from_addr,
        tail,
    ) = match.groups()
    app = ""
    comment_hex = ""
    rest = (tail or "").strip()
    if " comment=" in rest:
        # The comment is always ufw's last field, so it splits off cleanly.
        rest, _, comment_hex = rest.partition(" comment=")
    fields = rest.split()
    ifaces = ""
    if len(fields) == 1:
        ifaces = fields[0]
    elif len(fields) in (2, 3):
        dapp, sapp = fields[0], fields[1]
        if len(fields) == 3:
            ifaces = fields[2]
        if dapp != "-":
            app = dapp.replace("%20", " ")
            port = ""
        if sapp != "-":
            from_port = ""
        if dapp != "-" or sapp != "-":
            protocol = ""
    elif len(fields) > 3:
        return None
    route = action_word.startswith("route:")
    if route:
        action_word = action_word.partition(":")[2]
    action, _, logtype = action_word.partition("_")
    direction = "in"
    interface = ""
    interface_out = ""
    if ifaces:
        if "!" in ifaces:
            incoming, _, outgoing = ifaces.partition("!")
            if not incoming.startswith("in_") or not outgoing.startswith("out_"):
                return None
            if route:
                interface = incoming.partition("_")[2]
                interface_out = outgoing.partition("_")[2]
            else:
                return None
        elif "_" in ifaces:
            bound_direction, _, interface_name = ifaces.partition("_")
            if bound_direction == "in":
                direction = "in"
                interface = interface_name
            elif bound_direction == "out":
                direction = "out"
                if route:
                    interface_out = interface_name
                else:
                    interface = interface_name
            else:
                return None
        elif ifaces in ("in", "out"):
            direction = ifaces
        else:
            return None
    if direction not in ("in", "out"):
        return None
    comment = ""
    if comment_hex:
        if not _TUPLE_COMMENT_PATTERN.fullmatch(comment_hex):
            return None
        try:
            comment = bytes.fromhex(comment_hex).decode()
        except ValueError:
            return None
    return UfwRule(
        number=number,
        action=action.upper(),
        direction="FWD" if route else direction.upper(),
        log=bool(logtype),
        v6=v6,
        to_addr=_normalize_addr(to_addr),
        port=port if _PORT_PATTERN.fullmatch(port) else "",
        from_port=from_port if _PORT_PATTERN.fullmatch(from_port) else "",
        protocol="" if protocol in ("any", "--") else protocol,
        app=app,
        from_addr=_normalize_addr(from_addr),
        interface=interface,
        interface_out=interface_out,
        comment=comment,
    )


def _rule_to_tuple_line(rule: "UfwRule") -> str:
    """Render a rule entry as the ``### tuple ###`` line ufw stores.

    The inverse of ``_parse_tuple_line`` for the fields the rule operation sets (an application
      profile has a separate tuple spelling); the any-address renders ``0.0.0.0/0`` or ``::/0``
      like the v4/v6 files do, and a comment hex-encodes the way ufw's own writer does.
      It pins the tuple-line grammar as the exact inverse of the parser.

    Args:
        rule ('UfwRule'): The ``rule`` parameter.
    """
    protocol = rule["protocol"] or "any"
    port = rule["port"] or "any"
    from_port = rule["from_port"] or "any"
    any_addr = "::/0" if rule["v6"] else "0.0.0.0/0"
    from_addr = any_addr if rule["from_addr"] in ("", "Anywhere") else rule["from_addr"]
    to_addr = any_addr if rule["to_addr"] in ("", "Anywhere") else rule["to_addr"]
    action = rule["action"].lower()
    if rule["direction"] == "FWD":
        action = f"route:{action}"
        if rule["interface"] and rule["interface_out"]:
            direction = f"in_{rule['interface']}!out_{rule['interface_out']}"
        elif rule["interface"]:
            direction = f"in_{rule['interface']}"
        elif rule["interface_out"]:
            direction = f"out_{rule['interface_out']}"
        else:
            direction = "in"
    else:
        direction = rule["direction"].lower()
        if rule["interface"]:
            direction = f"{direction}_{rule['interface']}"
    if rule["log"]:
        action += "_log"
    line = (
        f"### tuple ### {action} {protocol} {port} "
        f"{to_addr} {from_port} {from_addr} {direction}"
    )
    if rule["comment"]:
        line += f" comment={rule['comment'].encode().hex()}"
    return line


# The comparison projection: every identity field of a rule except its
# position (``number``) and address family (``v6``), which the operation
# checks separately. Shared by the rule operation and the SimulatedHost
# delete mutator so both match rules exactly the same way.
_KEY_FIELDS = (
    "action",
    "direction",
    "log",
    "to_addr",
    "port",
    "protocol",
    "app",
    "from_addr",
    "from_port",
    "interface",
    "interface_out",
    "comment",
)


def _rule_key(rule: "UfwRule") -> dict[str, Any]:
    """Project a parsed rule onto its identity fields. Pure.

    Args:
        rule ('UfwRule'): The ``rule`` parameter.
    """
    return {field: rule.get(field, "") for field in _KEY_FIELDS}  # type: ignore[literal-required]


def _copy_rule(rule: "UfwRule") -> "UfwRule":
    """Copy one rule entry (flat str/int/bool values).

    Args:
        rule ('UfwRule'): The ``rule`` parameter.
    """
    return dict(rule)  # type: ignore[return-value]


def _normalize_port(port: int | str | tuple[int | str, ...] | None) -> str:
    """Render a port argument as ufw's port token ("" when absent).

    A tuple becomes one comma multiport (``(80, 443)`` -> ``"80,443"``); a range is the colon
      string form (``"8000:8010"``). ufw prints the token back verbatim, so no sorting or
      expansion happens here.

    Args:
        port (int | str | tuple[int | str, ...] | None): The ``port`` parameter.
    """
    if port is None:
        return ""
    if isinstance(port, tuple):
        return ",".join(str(item) for item in port)
    return str(port)


def _normalize_addr(value: str | None) -> str:
    """Normalize an address argument to the column form ufw prints.

    None/``any``/``0.0.0.0/0``/``::/0`` all read as ``Anywhere`` -- the any-address column text --
      so a desired rule compares equal to the parsed row regardless of which spelling
      the deploy used.

    Args:
        value (str | None): The ``value`` parameter.
    """
    if value is None or value in ("any", "Anywhere", "0.0.0.0/0", "::/0"):
        return "Anywhere"
    return value


def _is_v6(from_ip: str | None, to_ip: str | None) -> bool:
    """Whether a rule spec addresses IPv6 (a colon in either address).

    Args:
        from_ip (str | None): The ``from_ip`` parameter.
        to_ip (str | None): The ``to_ip`` parameter.
    """
    return ":" in (from_ip or "") or ":" in (to_ip or "")


# --- Facts -------------------------------------------------------------------


class UfwStatusInfo(TypedDict):
    """``UfwStatusInfo`` response fields.

    Returned by [`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus].

    Attributes:
        active (bool): Whether ``ufw status verbose`` reported ``Status: active``; False for an inactive
            firewall, a missing binary or an unprivileged read.
        logging (str): The logging level word (``off``, ``low``, ``medium``, ``high``,
            ``full`` or ``unknown`` when ufw cannot read its loglevel); ``""`` when inactive
            or unreadable.
        default_incoming (str): The default incoming policy (``deny``, ``allow`` or
            ``reject``); ``""`` when inactive or unreadable.
        default_outgoing (str): The default outgoing policy; ``""`` when inactive
            or unreadable.
        default_routed (str): The default routed (forwarded) policy (``disabled``,
            ``deny``, ``allow`` or ``reject``); ``""`` when inactive or unprinted.

    Note: Implementation details
        The single record [`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus] returns. An inactive ufw prints only ``Status: inactive`` --
          every other field keeps its empty default, which is real state (the module
          header's privilege note covers denied reads and missing binaries).

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The single record ``UfwStatus`` returns. An inactive ufw prints
    # only ``Status: inactive`` -- every other field keeps its empty
    # default, which is real state (the module header's privilege note
    # covers denied reads and missing binaries).

    active: bool
    logging: str
    default_incoming: str
    default_outgoing: str
    default_routed: str


class UfwStatus:
    """Whether ufw is active, its logging level and its default policies.

    **Commands:**

    ```bash
    ufw status verbose || sudo -n ufw status verbose
    ```

    **Returns:**

    ::: reemote.modules.ufw.ufw.UfwStatusInfo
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
        The ``New profiles:`` line and the rule table the verbose listing also prints are
          ignored -- [`UfwRules`][reemote.modules.ufw.ufw.UfwRules] answers the ruleset with rule numbers. The read is two-tier
          (the module header's privilege note): the in-shell passwordless ``sudo -n`` retry,
          then an elevated re-read on a denial; a missing ufw raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``ufw_status`` field stores the whole record; an
          unseeded host reads the inactive/empty record. The ``firewall_reads_denied`` field makes the
          unprivileged tier answer the denial sentinel; the elevated re-read then
          returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Status/DefaultPolicy/defaults proposals
    # answered by one record): the ``Status:``, ``Logging:`` and
    # ``Default:`` lines of ``ufw status verbose`` parse into the active
    # flag, the level word (``on (low)`` reduces to ``low``) and the three
    # policy words. The ``New profiles:`` line and the rule table the
    # verbose listing also prints are ignored -- ``UfwRules`` answers the
    # ruleset with rule numbers. The read is two-tier (the module
    # header's privilege note): the in-shell passwordless ``sudo -n``
    # retry, then an elevated re-read on a denial; a missing ufw raises
    # ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``ufw_status`` field stores the whole
    # record; an unseeded host reads the inactive/empty record. The
    # ``firewall_reads_denied`` field makes the unprivileged tier answer
    # the denial sentinel; the elevated re-read then returns to the seam
    # for the answer.

    #: Shell gathering the status over SSH: the bare read plus the
    #: passwordless ``sudo -n`` retry tier (a denial re-reads elevated).
    COMMAND = "ufw status verbose || sudo -n ufw status verbose"

    @classmethod
    def parse(cls, output: Iterable[str]) -> UfwStatusInfo:
        """Parse the verbose status header lines into the record. Pure.

        """
        info = UfwStatusInfo(
            active=False,
            logging="",
            default_incoming="",
            default_outgoing="",
            default_routed="",
        )
        for line in output:
            if line.startswith("Status:"):
                info["active"] = line.partition(":")[2].strip() == "active"
            elif line.startswith("Logging:"):
                value = line.partition(":")[2].strip()
                # "on (low)" -> "low"; "off"/"unknown" stay verbatim.
                match = re.match(r"on \((\w+)\)", value)
                info["logging"] = match.group(1) if match else value
            elif line.startswith("Default:"):
                for policy, direction in re.findall(
                    r"(\w+) \((incoming|outgoing|routed)\)", line
                ):
                    info[f"default_{direction}"] = policy  # type: ignore[literal-required]
        return info

    @classmethod
    async def process(cls, host: Host) -> UfwStatusInfo:
        status = await cls._read(host, privileged=False)
        if status is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            status = await cls._read(host, privileged=True)
            if status is _DENIED:
                # Nothing on this host elevates at all: the state is
                # unobservable rather than refused, so answer the
                # inactive-firewall status a host without ufw rules
                # would give.
                return cls.parse([])
        return status

    @classmethod
    async def _read(
        cls, host: Host, *, privileged: bool
    ) -> UfwStatusInfo | _ReadDenied:
        state = getattr(host, "ufw_status", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return dict(state)  # type: ignore[return-value]
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto("ufw status verbose")
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, "ufw status verbose")
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class UfwRule(TypedDict):
    """``UfwRule`` response fields.

    Returned by [`UfwRules`][reemote.modules.ufw.ufw.UfwRules].

    Attributes:
        number (int): The 1-based rule number (the ``[ N]`` column of ``ufw status numbered``).
        action (str): The verdict word (``ALLOW``, ``DENY``, ``REJECT`` or ``LIMIT``).
        direction (str): The direction word (``IN``, ``OUT`` or ``FWD`` for a route
            rule).
        log (bool): Whether the rule logs (the trailing ``(log)``/``(log-all)`` attribute).
        v6 (bool): Whether the row is the IPv6 family member (the ``(v6)`` marker on
            either column).
        to_addr (str): The destination address/CIDR (``Anywhere`` when the rule targets
            any address).
        port (str): The destination port token (``22``, ``80,443``, ``8000:8010``); ``""``
            when the rule names no port.
        protocol (str): The protocol suffix (``tcp``/``udp``); ``""`` when the rule
            covers both.
        app (str): The application profile name (``Nginx Full``); ``""`` when the rule is
            not profile-based.
        from_addr (str): The source address/CIDR (``Anywhere`` when the rule accepts any
            source).
        from_port (str): The source port token (``1024``, ``1024:65535``, ``80,443``); ``""``
            when the rule names no source port.
        interface (str): The incoming interface for a route rule, or the bound
            interface for an ordinary in/out rule; ``""`` when unbound.
        interface_out (str): The outgoing interface for a route rule; ``""`` for
            ordinary rules and route rules without an output binding.
        comment (str): The rule comment (the trailing ``# ...`` text); ``""`` when
            uncommented.

    Note: Implementation details
        One parsed numbered row ([`UfwRules`][reemote.modules.ufw.ufw.UfwRules]' entry). Every field is always present with
          an empty default so entries stay uniformly shaped and JSON-serializable. The
          To column is decomposed into to_addr/port/protocol/app; the From column
          contributes from_addr and from_port. Route rules report their input interface
          under From and their output interface under To.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One parsed numbered row (``UfwRules``' entry). Every field is
    # always present with an empty default so entries stay uniformly
    # shaped and JSON-serializable. The To column is decomposed into
    # to_addr/port/protocol/app; the From column contributes from_addr
    # and from_port. Route rules report their input interface under From
    # and their output interface under To.

    number: int
    action: str
    direction: str
    log: bool
    v6: bool
    to_addr: str
    port: str
    protocol: str
    app: str
    from_addr: str
    from_port: str
    interface: str
    interface_out: str
    comment: str


class UfwRules:
    """The ufw ruleset as numbered, structured rule entries.

    **Commands:**

    ```bash
    ufw status numbered || sudo -n ufw status numbered
    sh -c 'r=0; for f in /etc/ufw/user.rules /etc/ufw/user6.rules /var/lib/ufw/user.rules /var/lib/ufw/user6.rules; do [ -f "$f" ] || continue; grep -H "### tuple ###" "$f" || r=$?; done; exit $r' || sudo -n sh -c 'r=0; for f in /etc/ufw/user.rules /etc/ufw/user6.rules /var/lib/ufw/user.rules /var/lib/ufw/user6.rules; do [ -f "$f" ] || continue; grep -H "### tuple ###" "$f" || r=$?; done; exit $r'
    ```

    **Returns:**

    ``list[UfwRule]``

    ::: reemote.modules.ufw.ufw.UfwRule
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
        The numbered form is used rather than the verbose one because it keeps
          application profiles collapsed to one row per rule and carries the numbers
          deletes and inserts address. An ACTIVE firewall answers that listing; an
          inactive one prints only ``Status: inactive`` while its stored rules keep living as the
          ``### tuple ###`` lines of the v4 and v6 user.rules files -- under /etc/ufw on the
          Debian/Ubuntu build and under /var/lib/ufw on the RHEL-family EPEL build
          (`rpm -qc ufw` answers /var/lib/ufw/user.rules there) -- which is exactly the state
          a demo builds while the firewall is down, so the fact follows the listing with
          the file read whenever the status comes back inactive. The files need root
          (0640); the same two-tier privilege note as every other ufw fact applies. The
          numbered read still runs first: a missing ufw must raise ``CommandNotFoundError`` rather than
          read "no files". Both roots are named in one listing because a host carries
          exactly one of them, so no rule is reported twice, and grep keeps the argument
          order -- v4 before v6 -- that the numbered listing prints. The paths are
          walked one at a time because grep exits 2 when any named file is absent, and a
          root read that fails is classified as a denial: filtering on ``-f`` first
          keeps an absent package layout a plain skip while a present-but-unreadable
          file (the Debian 0640 rulesets) still fails the tier into the retry. A
          file-less failure (neither root present) reads the empty ruleset, matching the
          empty listing an inactive ufw prints there.
        SimulatedHost seam note: the ``ufw_rules`` field stores the entry list in numbered
          order and is the single ruleset source -- it backs both the active numbered
          listing and the inactive fallback (which reads the same field back, never an
          unseedable file read). The ``firewall_reads_denied`` field makes the unprivileged tier answer

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Rules proposal): every ``[ N]`` row of
    # ``ufw status numbered`` parses through ``_parse_rule_line`` into a
    # ``UfwRule``, in listing order (v4 rows first, then their v6 twins --
    # ufw's own numbering). The numbered form is used rather than the
    # verbose one because it keeps application profiles collapsed to one
    # row per rule and carries the numbers deletes and inserts address.
    # An ACTIVE firewall answers that listing; an inactive one prints
    # only ``Status: inactive`` while its stored rules keep living as the
    # ``### tuple ###`` lines of the v4 and v6 user.rules files -- under
    # /etc/ufw on the Debian/Ubuntu build and under /var/lib/ufw on the
    # RHEL-family EPEL build (`rpm -qc ufw` answers
    # /var/lib/ufw/user.rules there) -- which is exactly the state a demo
    # builds while the firewall is down, so the fact follows the listing
    # with the file read whenever the status comes back inactive. The
    # files need root (0640); the same two-tier privilege note as every
    # other ufw fact applies. The numbered read still runs first: a
    # missing ufw must raise ``CommandNotFoundError`` rather than read
    # "no files". Both roots are named in one listing because a host
    # carries exactly one of them, so no rule is reported twice, and
    # grep keeps the argument order -- v4 before v6 -- that the numbered
    # listing prints. The paths are walked one at a time because grep
    # exits 2 when any named file is absent, and a root read that fails is
    # classified as a denial: filtering on ``-f`` first keeps an absent
    # package layout a plain skip while a present-but-unreadable file (the
    # Debian 0640 rulesets) still fails the tier into the retry. A
    # file-less failure (neither root present) reads the
    # empty ruleset, matching the empty listing an inactive ufw prints
    # there.
    #
    # SimulatedHost seam note: the ``ufw_rules`` field stores the entry
    # list in numbered order and is the single ruleset source -- it backs
    # both the active numbered listing and the inactive fallback (which
    # reads the same field back, never an unseedable file read). The
    # ``firewall_reads_denied`` field makes the unprivileged tier answer
    # the denial sentinel; the elevated re-read then returns to the seam
    # for the answer.

    #: Shell gathering the numbered ruleset over SSH: the bare read plus
    #: the passwordless ``sudo -n`` retry tier (a denial re-reads
    #: elevated).
    COMMAND = "ufw status numbered || sudo -n ufw status numbered"

    #: Shell gathering the stored (inactive-firewall) ruleset: every
    #: ``### tuple ###`` line of the v4 and v6 user.rules files, each
    #: prefixed with its path. Both package layouts are walked --
    #: /etc/ufw (Debian/Ubuntu) and /var/lib/ufw (RHEL-family EPEL) --
    #: since a host has rulesets in only one of them, and a missing path
    #: is skipped rather than passed to grep (whose 2-on-absent-file exit
    #: ``_root_read`` would read as a denial). The module's root-read
    #: wrapper adds the passwordless ``sudo -n`` tier (the files can be
    #: root-only), so this is the bare read.
    FILES_COMMAND = (
        "sh -c 'r=0; for f in /etc/ufw/user.rules /etc/ufw/user6.rules "
        '/var/lib/ufw/user.rules /var/lib/ufw/user6.rules; do '
        '[ -f "$f" ] || continue; grep -H "### tuple ###" "$f" || r=$?; '
        "done; exit $r'"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[UfwRule]:
        """Parse numbered status rows into rule entries. Pure and total.

        """
        rules = []
        for line in output:
            rule = _parse_rule_line(line)
            if rule is not None:
                rules.append(rule)
        return rules

    @classmethod
    def parse_files(cls, output: Iterable[str]) -> list[UfwRule]:
        """Parse ``grep -H``'d ``### tuple ###`` lines into rule entries.

        Pure and total: every other line, and every token shape the numbered listing does
          not model, is skipped. The v4 file's rows number first, then the v6 file's,
          mirroring how ``ufw status numbered`` prints the twins after the v4 section.
        """
        rules: list[UfwRule] = []
        for line in output:
            path, _, rest = line.partition(":")
            rule = _parse_tuple_line(
                rest, v6=path.endswith("user6.rules"), number=len(rules) + 1
            )
            if rule is not None:
                rules.append(rule)
        return rules

    @classmethod
    async def process(cls, host: Host) -> list[UfwRule]:
        rules = await cls._read(host, privileged=False)
        if rules is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated from the inventory privilege data.
            rules = await cls._read(host, privileged=True)
            if rules is _DENIED:
                # Nothing on this host elevates at all: the listing is
                # unobservable rather than refused, so answer the empty
                # rule list a host with no ufw rules would give.
                return []
        if rules:
            # An active firewall answered numbered rows -- the listing
            # is the ruleset.
            return rules
        if getattr(host, "ufw_rules", None) is not None:
            # SimulatedHost seam: the stored ``ufw_rules`` field is the
            # single ruleset source -- an inactive firewall reads it
            # back unchanged, since in the simulation the numbered
            # listing and the stored files are the same state. Issue no
            # file read (there is nothing to seed offline).
            return [_copy_rule(rule) for rule in host.ufw_rules]
        # The listing answered no rows on a real host -- an inactive (or absent)
        # firewall. The stored ruleset still lives in the root-only
        # user.rules files; read those through the same two-tier shape,
        # and fold an elevation denial into the empty listing an
        # inactive firewall prints there.
        files = await _root_read(host, cls.FILES_COMMAND)
        if files is _DENIED:
            return []
        return cls.parse_files(files.splitlines())

    @classmethod
    async def _read(
        cls, host: Host, *, privileged: bool
    ) -> list[UfwRule] | _ReadDenied:
        state = getattr(host, "ufw_rules", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each entry so callers never mutate simulated
            # state; the denial sentinel is answered only on the
            # unprivileged tier, so the elevated re-read falls back to
            # this state (the elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return [_copy_rule(rule) for rule in state]
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto("ufw status numbered")
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, "ufw status numbered")
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class UfwApplications:
    """The application profiles installed on the host.

    **Commands:**

    ```bash
    ufw app list || sudo -n ufw app list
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
        These are the names ``ufw.rule(app=...)`` references. A host with no profiles prints just
          the header and reads []. The read is two-tier (the module header's privilege
          note): the in-shell passwordless ``sudo -n`` retry, then an elevated re-read on a
          denial; a missing ufw raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``ufw_applications`` field stores the name list; an unseeded
          host reads []. The ``firewall_reads_denied`` field makes the unprivileged tier answer the denial
          sentinel; the elevated re-read then returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Applications/app_profiles proposal): the
    # profile names ``ufw app list`` prints under its ``Available
    # applications:`` header, one per line, in listing order (ufw sorts
    # them alphabetically). These are the names ``ufw.rule(app=...)``
    # references. A host with no profiles prints just the header and
    # reads []. The read is two-tier (the module header's privilege
    # note): the in-shell passwordless ``sudo -n`` retry, then an
    # elevated re-read on a denial; a missing ufw raises
    # ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``ufw_applications`` field stores the
    # name list; an unseeded host reads []. The ``firewall_reads_denied``
    # field makes the unprivileged tier answer the denial sentinel; the
    # elevated re-read then returns to the seam for the answer.

    #: Shell gathering the profile names over SSH: the bare read plus the
    #: passwordless ``sudo -n`` retry tier (a denial re-reads elevated).
    COMMAND = "ufw app list || sudo -n ufw app list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Keep the profile names under the header, stripped. Pure.

        """
        names = []
        for line in output:
            name = line.strip()
            if name and name != "Available applications:":
                names.append(name)
        return names

    @classmethod
    async def process(cls, host: Host) -> list[str]:
        names = await cls._read(host, privileged=False)
        if names is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated from the inventory privilege data.
            names = await cls._read(host, privileged=True)
            if names is _DENIED:
                # Nothing on this host elevates at all: the listing is
                # unobservable rather than refused, so answer the empty
                # profile list a host with no application profiles would
                # give.
                return []
        return names

    @classmethod
    async def _read(cls, host: Host, *, privileged: bool) -> list[str] | _ReadDenied:
        state = getattr(host, "ufw_applications", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return list(state)
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto("ufw app list")
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, "ufw app list")
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


# --- Operations ----------------------------------------------------------------


# --- ufw.state ------------------------------------------------------------------


@dataclass(frozen=True)
class UfwStateCommand(Command):
    """``ufw --force enable`` / ``ufw disable``: toggle the firewall.

    The descriptor [`ufw.state`][reemote.modules.ufw.ufw.state] yields. ``--force`` on enable skips the interactive "may
      disrupt existing ssh connections" prompt; disable never prompts. Enabling also
      makes ufw start on boot (ufw manages its own service enablement).

    Yielded by [`state`][reemote.modules.ufw.ufw.state] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``enabled``.
    """

    enabled: bool = True

    def shell(self) -> str:
        return "ufw --force enable" if self.enabled else "ufw disable"


async def state(
    ctx: OpContext,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure the ufw firewall is enabled or disabled.

    Args:
        ctx (OpContext): Execution context for the operation.
        enabled (bool, optional): Whether the firewall should be active (and start
            on boot). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated ufw state commands.

    Descriptor types yielded on changes: ``UfwStateCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, ufw

        # Enable the firewall (renders ufw --force enable; also starts on boot)
        yield op(
            ufw.state,
            name="Ensure the firewall is active",
            sudo=True,
        )

        # Disable the firewall
        yield op(
            ufw.state,
            name="Take the firewall down for maintenance",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus].
        Descriptors are constructed in code order (``UfwStateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the state/enable/disable proposals): idempotent
    # on the UfwStatus active flag -- ``ufw --force enable`` only when the
    # firewall is inactive, ``ufw disable`` only when active. The
    # Proposal's ``ipv6`` argument is deliberately dropped (decided with
    # the developer): ufw has no CLI toggle for IPv6 -- it is IPV6=yes in
    # /etc/default/ufw, a files.edit recipe's job -- and ufw manages both
    # address families together. The fact read is two-tier (the module
    # header's privilege note), so the active flag is truthful on every
    # host the configured elevation can reach -- a false-inactive read no
    # longer hides a needed ``disable``. The command needs root: flag the
    # request ``sudo=True``. ``**kwargs`` absorbs unknown arguments.
    status = await ctx.facts.get(UfwStatus)
    if status["active"] != enabled:
        ctx.changed = True
        ctx.reason = f"ufw will be {'enabled' if enabled else 'disabled'}"
        yield UfwStateCommand(enabled=enabled)
    else:
        ctx.reason = f"ufw is already {'active' if enabled else 'inactive'}"


# --- ufw.default_policy -----------------------------------------------------------


@dataclass(frozen=True)
class UfwDefaultPolicyCommand(Command):
    """``ufw default <policy> <direction>``: set one default policy.

    The descriptor [`ufw.default_policy`][reemote.modules.ufw.ufw.default_policy] yields. The policy and direction words are validated by the
      operation before the descriptor is built, and ``shlex``-quoted here.

    Yielded by [`default_policy`][reemote.modules.ufw.ufw.default_policy] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``policy``, ``direction``.
    """

    policy: str
    direction: str = "incoming"

    def shell(self) -> str:
        return (
            f"ufw default {shlex.quote(self.policy)} {shlex.quote(self.direction)}"
        )


async def default_policy(
    ctx: OpContext,
    direction: str = "incoming",
    policy: str = "deny",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Set the default policy for incoming, outgoing or routed traffic.

    Args:
        ctx (OpContext): Execution context for the operation.
        direction (str, optional): Which default policy to manage: ``incoming``, ``outgoing``
            or ``routed``. Defaults to 'incoming'.
        policy (str, optional): The fallback verdict: ``allow``, ``deny`` or ``reject``.
            Defaults to 'deny'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated ufw default-policy commands.

    Descriptor types yielded on changes: ``UfwDefaultPolicyCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, ufw

        # Deny all incoming traffic by default (the both-words default)
        yield op(
            ufw.default_policy,
            name="Default deny incoming",
            direction="incoming",
            policy="deny",
            sudo=True,
        )

        # Reject instead of silently dropping, so clients fail fast
        yield op(
            ufw.default_policy,
            name="Default reject incoming",
            direction="incoming",
            policy="reject",
            sudo=True,
        )

        # Outgoing traffic has no default in this example set: allow it
        yield op(
            ufw.default_policy,
            name="Default allow outgoing",
            direction="outgoing",
            policy="allow",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus].
        Descriptors are constructed in code order (``UfwDefaultPolicyCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the default/default_policy proposals):
    # idempotent on the UfwStatus record's matching default_* field. The
    # direction and policy words are validated statically (never against
    # fact state, so an unprivileged empty read still plans the change
    # rather than raising). ``routed`` accepts the same three verdicts;
    # ufw's ``disabled`` routed default is a reported state, not a
    # settable word. The command needs root: flag the request
    # ``sudo=True``. ``**kwargs`` absorbs unknown arguments.
    if direction not in ("incoming", "outgoing", "routed"):
        raise ValueError(
            f"direction must be incoming, outgoing or routed (got {direction!r})"
        )
    if policy not in ("allow", "deny", "reject"):
        raise ValueError(f"policy must be allow, deny or reject (got {policy!r})")
    status = await ctx.facts.get(UfwStatus)
    if status[f"default_{direction}"] != policy:  # type: ignore[literal-required]
        ctx.changed = True
        ctx.reason = f"ufw default {direction} policy will be set to {policy}"
        yield UfwDefaultPolicyCommand(policy=policy, direction=direction)
    else:
        ctx.reason = f"ufw default {direction} policy is already {policy}"


# --- ufw.logging ------------------------------------------------------------------


@dataclass(frozen=True)
class UfwLoggingCommand(Command):
    """``ufw logging <level>``: set the logging level.

    The descriptor [`ufw.logging`][reemote.modules.ufw.ufw.logging] yields. ``level`` is the validated word (``off``, ``on``,
      ``low``, ``medium``, ``high`` or ``full``), ``shlex``-quoted.

    Yielded by [`logging`][reemote.modules.ufw.ufw.logging] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``level``.
    """

    level: str

    def shell(self) -> str:
        return f"ufw logging {shlex.quote(self.level)}"


async def logging(
    ctx: OpContext,
    level: str = "low",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Set the ufw logging level.

    Args:
        ctx (OpContext): Execution context for the operation.
        level (str, optional): The logging level: ``off``, ``on``, ``low``,
            ``medium``, ``high`` or ``full``. ``on`` enables logging at the current level
            (``low`` when currently off), mirroring ufw's own semantics. Defaults to
            'low'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated ufw logging commands.

    Descriptor types yielded on changes: ``UfwLoggingCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, ufw

        # Log at low level (the default)
        yield op(
            ufw.logging,
            name="Low-level logging",
            sudo=True,
        )

        # Turn logging off entirely
        yield op(
            ufw.logging,
            name="Disable ufw logging",
            level="off",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`UfwStatus`][reemote.modules.ufw.ufw.UfwStatus].
        Descriptors are constructed in code order (``UfwLoggingCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the logging proposal): idempotent on the
    # UfwStatus logging word. A concrete level compares directly; ``on``
    # is a change only when logging is off (or unreadable) -- ufw's
    # set_loglevel keeps the current level when already logging, so
    # ``on`` against ``medium`` is a no-op, not a downgrade to low. The
    # yielded command stays ``ufw logging on`` verbatim (the descriptor
    # never depends on fact state, keeping both phases identical). The
    # command needs root: flag the request ``sudo=True``. ``**kwargs``
    # absorbs unknown arguments.
    if level not in ("off", "on", "low", "medium", "high", "full"):
        raise ValueError(
            f"level must be off, on, low, medium, high or full (got {level!r})"
        )
    status = await ctx.facts.get(UfwStatus)
    current = status["logging"]
    if level == "on":
        changed = current in ("off", "unknown", "")
    else:
        changed = current != level
    if changed:
        ctx.changed = True
        ctx.reason = f"ufw logging will be set to {level}"
        yield UfwLoggingCommand(level=level)
    else:
        ctx.reason = f"ufw logging is already {current}"


# --- ufw.reset --------------------------------------------------------------------


@dataclass(frozen=True)
class UfwResetCommand(Command):
    """``ufw --force reset``: reset to installation defaults.

    The descriptor [`ufw.reset`][reemote.modules.ufw.ufw.reset] yields. ``--force`` skips the interactive confirmation. The
      real command backs up the current rules, deletes every user rule and disables the
      firewall.

    Yielded by [`reset`][reemote.modules.ufw.ufw.reset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        return "ufw --force reset"


async def reset(
    ctx: OpContext,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reset ufw to installation defaults, deleting every rule.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    ufw --force reset
    ```

    The reset command, always (the operation is stateless).

    Descriptor types yielded on changes: ``UfwResetCommand``.

    Examples:

        ```python
        from reemote import op, ufw

        # Reset to installation defaults -- stateless and destructive:
        # deletes every rule and disables the firewall, so yields changed
        # every run; only put this in a deploy deliberately
        yield op(
            ufw.reset,
            name="Wipe the firewall before rebuilding the ruleset",
            sudo=True,
        )
        ```

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``ufw will be reset to installation defaults (all rules deleted)``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``UfwResetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the reset proposal): deliberately STATELESS
    # (the selinux.restorecon precedent) -- a reset does not map to a
    # persistent desired state, so it always yields and always reports
    # changed. Destructive: it deletes every user rule and disables the
    # firewall (which can lock a deploy out of its own hosts), so it runs
    # only when a deploy explicitly yields it. No fact is read, so
    # nothing on the operation's own code path raises. The command needs
    # root: flag the request ``sudo=True``. ``**kwargs`` absorbs unknown
    # arguments.
    ctx.changed = True
    ctx.reason = "ufw will be reset to installation defaults (all rules deleted)"
    yield UfwResetCommand()


# --- ufw.rule ---------------------------------------------------------------------


@dataclass(frozen=True)
class UfwRuleCommand(Command):
    """``ufw [route] allow|deny|reject|limit ...``: one rule change.

    The descriptor [`ufw.rule`][reemote.modules.ufw.ufw.rule] yields. ``present=False`` renders ``ufw delete <action> <spec>`` -- ufw's delete grammar is
      the add form with the verb (there is no ``--force`` for delete, and no ``comment`` clause:
      the spec matches on every other field and removes the stored comment with the
      rule; ``log`` stays in the spec because ufw keys logged rules separately, so a
      delete without it never matches a logged rule; a ``route`` rule renders ``ufw route delete <action> <spec>``);
      ``present=True`` renders the add form, with ``insert N`` when a position is requested. Every
      field is a normalized hashable string the operation built: ``port`` and ``from_port``
      are joined tokens, empty strings mean "unset", and user-supplied words are
      ``shlex``-quoted at render time.

    Yielded by [`rule`][reemote.modules.ufw.ufw.rule] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``direction``, ``route``, ``port``, ``protocol``, ``app``, ``from_ip``,
      ``to_ip``, ``interface``, ``log``, ``comment``, ``insert``, ``present``, ``from_port``, ``interface_out``.
    """

    action: str = "allow"
    direction: str = "in"
    route: bool = False
    port: str = ""
    protocol: str = ""
    app: str = ""
    from_ip: str = ""
    to_ip: str = ""
    interface: str = ""
    log: bool = False
    comment: str = ""
    insert: int | None = None
    present: bool = True
    from_port: str = ""
    interface_out: str = ""

    def shell(self) -> str:
        parts = ["ufw"]
        if self.route:
            parts.append("route")
        if not self.present:
            parts.append("delete")
        elif self.insert is not None:
            parts.extend(("insert", str(self.insert)))
        parts.append(self.action)
        if self.route:
            # Route rules take no bare direction word -- only explicit
            # incoming/outgoing interface clauses.
            if self.interface:
                parts.extend(("in", "on", shlex.quote(self.interface)))
            if self.interface_out:
                parts.extend(("out", "on", shlex.quote(self.interface_out)))
        else:
            parts.append(self.direction)
            if self.interface:
                parts.extend(("on", shlex.quote(self.interface)))
            # The delete grammar takes no comment clause (only the add
            # form quotes one), but log stays in both forms: ufw keys
            # logged rules separately, so a delete without it does not
            # match a logged rule.
            if self.log:
                parts.append("log")
        if self.app:
            parts.extend(
                (
                    "from",
                    shlex.quote(self.from_ip or "any"),
                    "to",
                    shlex.quote(self.to_ip or "any"),
                    "app",
                    shlex.quote(self.app),
                )
            )
        else:
            if self.protocol:
                parts.extend(("proto", self.protocol))
            if self.port:
                parts.extend(("from", shlex.quote(self.from_ip or "any")))
                if self.from_port:
                    parts.extend(("port", self.from_port))
                parts.extend(
                    (
                        "to",
                        shlex.quote(self.to_ip or "any"),
                        "port",
                        self.port,
                    )
                )
            elif self.from_port:
                parts.extend(
                    (
                        "from",
                        shlex.quote(self.from_ip or "any"),
                        "port",
                        self.from_port,
                    )
                )
                if self.to_ip:
                    parts.extend(("to", shlex.quote(self.to_ip)))
            else:
                if self.from_ip:
                    parts.extend(("from", shlex.quote(self.from_ip)))
                if self.to_ip:
                    parts.extend(("to", shlex.quote(self.to_ip)))
        if self.comment and self.present:
            parts.extend(("comment", shlex.quote(self.comment)))
        return " ".join(parts)


def _command_rule_key(cmd: UfwRuleCommand) -> dict[str, Any]:
    """Project a rule descriptor onto the identity fields. Pure.

    The SimulatedHost delete mutator matches stored rows through this projection so
      the simulation deletes exactly what the operation matched (the ``_rule_key`` counterpart
      for the command side).

    Args:
        cmd (UfwRuleCommand): The ``cmd`` parameter.
    """
    return {
        "action": cmd.action.upper(),
        "direction": "FWD" if cmd.route else cmd.direction.upper(),
        "log": cmd.log,
        "to_addr": _normalize_addr(cmd.to_ip or None),
        "port": cmd.port,
        "protocol": cmd.protocol,
        "app": cmd.app,
        "from_addr": _normalize_addr(cmd.from_ip or None),
        "from_port": cmd.from_port,
        "interface": cmd.interface,
        "interface_out": cmd.interface_out,
        "comment": cmd.comment,
    }


async def rule(
    ctx: OpContext,
    port: int | str | tuple[int | str, ...] | None = None,
    protocol: str | None = None,
    action: str = "allow",
    present: bool = True,
    direction: str = "in",
    route: bool = False,
    from_ip: str | None = None,
    to_ip: str | None = None,
    app: str | None = None,
    interface: str | None = None,
    log: bool = False,
    comment: str | None = None,
    insert: int | None = None,
    from_port: int | str | tuple[int | str, ...] | None = None,
    interface_in: str | None = None,
    interface_out: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add or remove a ufw rule (ports, profiles, addresses, routes).

    Args:
        ctx (OpContext): Execution context for the operation.
        port (int | str | tuple[int | str, ...] | None, optional): The destination
            port: a single port (``22``), a colon range (``"8000:8010"``) or a tuple multiport
            (``(80, 443)``). Multiports and ranges require ``protocol``. Defaults to None.
        protocol (str | None, optional): The protocol, ``tcp`` or ``udp``; None
            covers both. Defaults to None.
        action (str, optional): The verdict: ``allow``, ``deny``, ``reject`` or ``limit``
            (rate limiting). Defaults to 'allow'.
        present (bool, optional): Whether the rule should exist. Defaults to True.
        direction (str, optional): Traffic direction, ``in`` or ``out``. Defaults
            to 'in'.
        route (bool, optional): Whether this is a routed (forwarded) traffic rule
            (``ufw route ...``). Defaults to False.
        from_ip (str | None, optional): Source address/CIDR restriction; None means
            any source. Defaults to None.
        to_ip (str | None, optional): Destination address/CIDR restriction; None
            means any destination. Defaults to None.
        app (str | None, optional): An application profile name (e.g. ``"Nginx Full"``)
            instead of a port; mutually exclusive with ``port``, ``from_port`` and ``protocol``.
            Defaults to None.
        interface (str | None, optional): Bind the rule to an interface. For route
            rules this is the incoming interface; for ordinary rules it follows ``direction``.
            Defaults to None.
        log (bool, optional): Whether matched packets are logged. Defaults to False.
        comment (str | None, optional): Rule comment -- the reliable auditing
            marker, shown by ``ufw status``. Defaults to None.
        insert (int | None, optional): The 1-based position to insert a new rule at;
            an existing rule is never repositioned, and deletion ignores it. Defaults to
            None.
        from_port (int | str | tuple[int | str, ...] | None, optional): The source
            port: a single port, colon range or tuple multiport. Multiports and ranges
            require ``protocol``. Defaults to None.
        interface_in (str | None, optional): Explicit incoming interface for a route
            rule; mutually exclusive with ``interface``. Defaults to None.
        interface_out (str | None, optional): Explicit outgoing interface for a
            route rule. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    ufw route ...
    ufw status
    ```

    Generated ufw rule commands.

    Descriptor types yielded on changes: ``UfwRuleCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, ufw

        # Allow SSH with a comment as the auditing marker
        yield op(
            ufw.rule,
            name="Allow SSH",
            port=22,
            protocol="tcp",
            comment="ssh",
            sudo=True,
        )

        # Rate-limit a brute-force-prone port with logging
        yield op(
            ufw.rule,
            name="Rate-limit SSH",
            port=22,
            action="limit",
            log=True,
            sudo=True,
        )

        # Open an application profile instead of raw ports
        yield op(
            ufw.rule,
            name="Allow the web",
            app="Nginx Full",
            sudo=True,
        )

        # Restrict a port range to one source network, inserted at rule 1
        yield op(
            ufw.rule,
            name="Allow metrics from the ops network",
            port=("9100:9200",),
            protocol="tcp",
            from_ip="10.0.0.0/24",
            insert=1,
            sudo=True,
        )

        # Restrict a UDP service to clients using high source ports
        yield op(
            ufw.rule,
            name="Allow DNS replies from client ports",
            port=53,
            from_port=1024,
            protocol="udp",
            sudo=True,
        )

        # Forward HTTP between two explicit interfaces
        yield op(
            ufw.rule,
            name="Forward HTTP from LAN to DMZ",
            port=80,
            protocol="tcp",
            route=True,
            interface_in="eth0",
            interface_out="eth1",
            sudo=True,
        )

        # Remove a rule (deletes every matching row and its v6 twin)
        yield op(
            ufw.rule,
            name="Remove the old MySQL rule",
            port=3306,
            protocol="tcp",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`UfwRules`][reemote.modules.ufw.ufw.UfwRules].
        Early-return gates skip yielding when ``matches`` or ``not matches`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``ufw rule exists``; ``ufw rule will be added``;
          ``ufw rule does not exist``), and ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``UfwRuleCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the rule/application proposals): the desired
    # spec is normalized into the same identity projection the UfwRules
    # fact parses (``_rule_key``), and compared against the numbered
    # rows (or, on an inactive firewall, the stored ``### tuple ###``
    # lines). present=True yields one add when no row matches;
    # present=False yields one ``ufw delete <action> <spec>`` per
    # matching row (ufw allows duplicates, so N duplicates need N
    # deletes; each delete removes the row and its v6 twin).
    #
    # IPv6 handling (the developer's drop-the-version-arg decision): ufw
    # manages both families together. An address-less or IPv4 rule is
    # matched against its IPv4 row only -- ufw maintains the ``(v6)`` twin
    # itself on add and delete -- while a rule naming an IPv6 address is
    # v6-only and matches the ``(v6)`` rows.
    #
    # Matching is exact on every identity field including log and
    # comment, EXCEPT that a deletion with no comment matches any comment
    # (mirroring ufw's own comment-less delete, which ignores the comment
    # when none is given). ``insert`` positions a NEW rule only -- an
    # existing rule at a different position is left alone (the iptables
    # ``position`` precedent; reordering live rules is destructive).
    #
    # Deliberate limits: route rules cannot log (ufw's route grammar has
    # no log keyword), and ``log-all`` stays raw-shell territory. The
    # commands need root: flag the request ``sudo=True``. ``**kwargs``
    # absorbs unknown arguments.
    action = action.lower()
    if action not in ("allow", "deny", "reject", "limit"):
        raise ValueError(
            f"action must be allow, deny, reject or limit (got {action!r})"
        )
    if direction not in ("in", "out"):
        raise ValueError(f"direction must be in or out (got {direction!r})")
    if protocol is not None:
        protocol = protocol.lower()
        if protocol not in ("tcp", "udp"):
            raise ValueError(f"protocol must be tcp or udp (got {protocol!r})")
    if app is not None and port is not None:
        raise ValueError("ufw rule cannot combine app with port")
    if app is not None and protocol is not None:
        raise ValueError("ufw rule cannot combine app with protocol")
    if app is not None and from_port is not None:
        raise ValueError("ufw rule cannot combine app with from_port")
    if interface is not None and interface_in is not None:
        raise ValueError("ufw rule cannot combine interface with interface_in")
    if not route and interface_in is not None:
        raise ValueError("ufw interface_in requires route=True")
    if not route and interface_out is not None:
        raise ValueError("ufw interface_out requires route=True")
    incoming_interface = interface_in or interface
    ports = _normalize_port(port)
    from_ports = _normalize_port(from_port)
    if ports and ("," in ports or ":" in ports) and not protocol:
        raise ValueError("ufw multiport and range rules require a protocol")
    if from_ports and ("," in from_ports or ":" in from_ports) and not protocol:
        raise ValueError("ufw source multiport and range rules require a protocol")
    if route and direction == "out":
        raise ValueError("ufw route rules cannot use direction out")
    if route and log:
        raise ValueError("ufw route rules cannot log")
    if insert is not None and insert < 1:
        raise ValueError(f"insert must be a positive rule number (got {insert!r})")
    if not (
        ports
        or from_ports
        or protocol
        or app
        or from_ip
        or to_ip
        or incoming_interface
        or interface_out
    ):
        raise ValueError(
            "ufw rule needs at least one of port, from_port, protocol, app, "
            "from_ip, to_ip, interface, interface_in or interface_out"
        )

    desired = {
        "action": action.upper(),
        "direction": "FWD" if route else direction.upper(),
        "log": log,
        "to_addr": _normalize_addr(to_ip),
        "port": ports,
        "protocol": protocol or "",
        "app": app or "",
        "from_addr": _normalize_addr(from_ip),
        "from_port": from_ports,
        "interface": incoming_interface or "",
        "interface_out": interface_out or "",
        "comment": comment or "",
    }
    v6 = _is_v6(from_ip, to_ip)
    rules = await ctx.facts.get(UfwRules)
    matches = []
    for row in rules:
        if row["v6"] != v6:
            continue
        key = _rule_key(row)
        target = dict(desired)
        if not present and comment is None:
            # ufw's comment-less delete ignores the stored comment.
            key.pop("comment")
            target.pop("comment")
        if key == target:
            matches.append(row)

    if present:
        if matches:
            ctx.reason = "ufw rule exists"
            return
        ctx.changed = True
        ctx.reason = "ufw rule will be added"
        count = 1
    else:
        if not matches:
            ctx.reason = "ufw rule does not exist"
            return
        ctx.changed = True
        count = len(matches)
        ctx.reason = "ufw rule will be deleted"
        if count > 1:
            ctx.reason += f" ({count} matches)"

    for _ in range(count):
        yield UfwRuleCommand(
            action=action,
            direction=direction,
            route=route,
            port=ports,
            protocol=protocol or "",
            app=app or "",
            from_ip=from_ip or "",
            from_port=from_ports,
            to_ip=to_ip or "",
            interface=incoming_interface or "",
            interface_out=interface_out or "",
            log=log,
            comment=comment or "",
            insert=insert if present else None,
            present=present,
        )


__all__ = [
    "UfwApplications",
    "UfwDefaultPolicyCommand",
    "UfwLoggingCommand",
    "UfwResetCommand",
    "UfwRule",
    "UfwRuleCommand",
    "UfwRules",
    "UfwStateCommand",
    "UfwStatus",
    "UfwStatusInfo",
    "default_policy",
    "logging",
    "reset",
    "rule",
    "state",
]