# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``iptables`` module: facts and operations in one source.
#
# Fact side: ``IptablesChains``/``IptablesRules`` and their ``Ip6tables`` siblings are
# the four iptables facts -- the chain -> policy mapping and the parsed rule-definition
# list, both read from ``iptables-save -t <table>`` (``ip6tables-save`` for IPv6). Like
# every fact they are phase-unaware: their ``process`` coroutine just gathers the raw
# value.
#
# Privilege note: ``iptables-save``, ``iptables -L`` and ``ipset list``
# need CAP_NET_ADMIN on the target. Every root-read fact is two-tier:
# the cheap tier runs the command and a passwordless ``sudo -n`` retry
# in one shell (never prompts, side-effect free, safe under the
# across-host fan-out), and when that tier reports a *denial* -- a
# permission error or sudo asking for a password -- the fact re-reads
# elevated through ``run_shell_privileged`` (the files.FileContents and
# mysql._MysqlFact precedent; the run-as user and any password come
# from the inventory privilege data, never from an operation). The
# contract is truthful data on every host the configured elevation can
# reach: a denial the elevation cannot clear raises ``PrivilegeError``
# rather than reading an empty default, and a missing binary raises
# ``CommandNotFoundError`` instead of parsing as empty state. The
# operations below flag their commands ``sudo=True`` at the ``op()``
# call site.
#
# Operation side: ``iptables.chain`` and ``iptables.rule`` are the two operations (chain
# create/delete/policy, rule add/insert/delete with the core matches, NAT target
# arguments and the ``extras`` escape hatch). ``rule`` gains first-class typed match
# extensions (``ctstate``, ``destination_ports``/``source_ports`` multiport, ``limit``/
# ``limit_burst``, ``match_set``, ``log_level``, and the ICMP/ICMPv6 matchers
# ``icmp_type``/``icmpv6_type``/``icmpv6_code`` with symbolic-to-numeric normalization)
# folded into the same extras comparison the port/comment shortcuts use, plus a
# ``position`` argument for insertion at an explicit line number. The protocol match
# module is looked up in ``_PROTOCOL_MATCH_MODULE`` rather than guessed from the
# protocol name, so ``-p ipv6-icmp`` (which loads ``icmp6``) and the module-less
# protocols (``all``, numeric) converge like ``tcp``/``udp``. Kernel-mutating iptables
# commands accept ``wait``: False keeps the fail-fast default, True waits indefinitely
# for the xtables lock, and an integer waits that many seconds.
#
# Deliberately absent (decided with the developer): a ``bulk_rule``
# operation taking a list of rule dicts -- ``op()`` arguments must be
# hashable, and atomic bulk application is covered by ``restore`` reading
# a host-side iptables-restore file (upload it with ``files.put`` first);
# a standalone ``match`` helper -- a match extension mutates nothing, so
# it cannot be an operation, and the typed ``rule`` kwargs cover it;
# high-level ``nat``/``log`` wrappers -- ``rule`` already validates the
# NAT arguments and ``log_level`` covers the LOG target; ``exact``
# full-chain reordering -- flush-and-reapply semantics are destructive
# and race with live traffic; ``IptablesDefaultPolicies`` (the Chains
# facts already answer it) and ``IptablesNatRules`` (``table="nat"``
# covers it); conntrack-table visibility (needs the separate
# conntrack-tools binary). Interface/address visibility lives in
# ``hardware.NetworkDevices`` (the ``Ipv4Address``/``Ipv6Address``
# blocks), not here.
#
# Operations are async generators that receive an ``OpContext``, await
# facts, set ``ctx.changed``/``ctx.reason``, and yield command
# descriptors; they never touch the host directly.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from typing import Any, NotRequired, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host, PrivilegeUnavailableError

# --- Shared helpers ----------------------------------------------------------

# The iptables-save flags that map
# to named definition keys. Everything else (``-m`` modules, ``--dport``,
# ``--log-level``, ...) lands in the sorted ``extras`` pair list, which
# is what makes the rule comparison order-independent.
_IPTABLES_ARGS = {
    "-A": "chain",
    "-j": "jump",
    # Boolean matches
    "-p": "protocol",
    "-s": "source",
    "-d": "destination",
    "-i": "in_interface",
    "-o": "out_interface",
    # Logging
    "--log-prefix": "log_prefix",
    # NAT exit rules
    "--to-destination": "to_destination",
    "--to-source": "to_source",
    "--to-ports": "to_ports",
}

#: Flags whose comma-separated value is an unordered set. The conntrack
#: match packs its states into a bitmask and ``iptables-save`` prints them
#: back in its own order, so a request for ``ESTABLISHED,RELATED`` reads
#: off the host as ``RELATED,ESTABLISHED``; ``_canonical_extras`` sorts
#: such a value's parts so both sides meet in one form. ``--dports`` and
#: ``--sports`` are deliberately absent: multiport prints its list in the
#: order it was given, so those pairs already round-trip unchanged.
_UNORDERED_MATCHER_FLAGS = frozenset({"--ctstate"})


def _parse_extras(tokens: Iterable[str]) -> list[list[str]]:
    """Parse tokens into a sorted list of ``[flag, value]`` pairs.

    Tokens that don't start with ``-`` (or ``! -`` for a negated flag) are joined as
      the value of the preceding flag, and the pairs are sorted so two rules differing
      only in argument order compare equal. The value inside a pair is left exactly as
      the host printed it; ``_canonical_extras`` normalizes the set-valued matchers when two
      definitions are compared. Pure and testable.

    Args:
        tokens (Iterable[str]): The ``tokens`` parameter.
    """
    extras: list[list[str]] = []
    current_flag: str | None = None
    current_values: list[str] = []

    for token in tokens:
        if token.startswith(("-", "! -")):
            if current_flag is not None:
                extras.append([current_flag, " ".join(current_values)])
            current_flag = token
            current_values = []
        else:
            current_values.append(token)

    if current_flag is not None:
        extras.append([current_flag, " ".join(current_values)])

    return sorted(extras)


def _canonical_extras(extras: Iterable[list[str]]) -> list[list[str]]:
    """Sort the extras pairs and the parts of every set-valued flag.

    ``_parse_extras`` sorts the pairs, which makes two rules that differ only in argument order
      compare equal, but it cannot see inside a value. A set-valued matcher whose parts
      the kernel repacks therefore never compares equal to the request that set it, and
      every re-run of ``rule`` appended a second copy of a rule the host already had.
      Sorting the comma-separated parts of each ``_UNORDERED_MATCHER_FLAGS`` value puts the request and the
      save output in one canonical form. Pure and testable.

    Args:
        extras (Iterable[list[str]]): The ``extras`` parameter.
    """
    canonical: list[list[str]] = []
    for pair in extras:
        flag, value = pair[0], pair[1]
        if flag.removeprefix("! ") in _UNORDERED_MATCHER_FLAGS:
            value = ",".join(sorted(value.split(",")))
        canonical.append([flag, value])
    return sorted(canonical)


def _canonical_rule(rule: "IptablesRule") -> "IptablesRule":
    """The comparison form of one rule definition.

    Returns a copy whose ``extras`` pairs are canonicalized (the nested pairs are
      rebuilt, so the fact's own list is never mutated); a definition without extras
      passes through unchanged. Both sides of ``rule``'s membership test go through here,
      so the fact a caller gathers still reports the host's own ordering.

    Args:
        rule ('IptablesRule'): The ``rule`` parameter.
    """
    if "extras" not in rule:
        return rule
    copied: dict[str, Any] = dict(rule)
    copied["extras"] = _canonical_extras([list(pair) for pair in rule["extras"]])
    return copied  # type: ignore[return-value]


def _parse_iptables_rule(line: str) -> "IptablesRule":
    """Parse one ``iptables-save`` rule line into a definition dict.

    Each flag maps through ``_IPTABLES_ARGS`` to a named key (a preceding ``!`` prefixes the
      key with ``not_``), and unmapped flags collect into the sorted ``extras`` pair list.
      An unmapped negated flag keeps its ``!`` in the extras flag so it cannot compare
      equal to the positive matcher. Pure and testable.

    Args:
        line (str): The ``line`` parameter.
    """
    bits = shlex.split(line)

    definition: dict[str, Any] = {}
    extra_tokens: list[str] = []

    key: str | None = None
    args: list[str] = []
    not_arg = False

    def add_args() -> None:
        arg_string = " ".join(args)

        if key and key in _IPTABLES_ARGS:
            definition_key = f"not_{_IPTABLES_ARGS[key]}" if not_arg else _IPTABLES_ARGS[key]
            definition[definition_key] = arg_string
        elif key:
            extra_tokens.append(f"! {key}" if not_arg else key)
            extra_tokens.extend(args)

    for bit in bits:
        if bit == "!":
            if key:
                add_args()
                args = []
                key = None

            not_arg = True

        elif bit.startswith("-"):
            if key:
                add_args()
                args = []
                not_arg = False

            key = bit

        else:
            args.append(bit)

    if key:
        add_args()

    if extra_tokens:
        definition["extras"] = _parse_extras(extra_tokens)

    return definition  # type: ignore[return-value]


def _copy_rule(rule: "IptablesRule") -> "IptablesRule":
    """Copy one rule definition including its nested extras pairs.

    Args:
        rule ('IptablesRule'): The ``rule`` parameter.
    """
    copied = dict(rule)
    if "extras" in copied:
        copied["extras"] = [list(pair) for pair in copied["extras"]]
    return copied  # type: ignore[return-value]


def _binary(version: int) -> str:
    """The iptables/ip6tables binary for a ``version`` argument.

    Raises ``ValueError`` for anything but 4 or 6 -- every operation validates its ``version``
      through this helper before reading facts.

    Args:
        version (int): The ``version`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if version == 4:
        return "iptables"
    if version == 6:
        return "ip6tables"
    raise ValueError(f"version must be 4 or 6 (got {version!r})")


def _wait_args(wait: bool | int) -> tuple[str, ...]:
    """Render the xtables lock wait option.

    ``False`` preserves iptables' fail-fast default, ``True`` waits indefinitely, and a
      non-negative integer waits that many seconds.

    Args:
        wait (bool | int): The ``wait`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if wait is True:
        return ("-w",)
    if wait is False:
        return ()
    if isinstance(wait, int) and wait >= 0:
        return ("-w", str(wait))
    raise ValueError(f"wait must be a boolean or a non-negative integer (got {wait!r})")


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
#: xtables/ipset permission errors and ``sudo -n``'s password exhaustion.
#: The elevated re-read never triggers on plain emptiness (an empty
#: ruleset is real state) or on a bare non-zero exit (an unsupported
#: old-daemon flag is an ordinary failure the parser still tolerates).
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

    A missing binary surfaces as ``CommandNotFoundError`` (either tier reports the absence as ``command not found``),
      and a denial -- permission error or ``sudo -n`` asking for a password -- surfaces as
      the ``_DENIED`` sentinel, which the fact's ``process`` turns into one elevated re-read
      through ``run_shell_privileged``. A host shipping no ``sudo`` makes the retry tier itself fail with
      127; that is a missing *escalation tool*, not a missing target binary, so it also
      reads as ``_DENIED`` and the elevated re-read picks the host's own tool.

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


def _normalize_host(value: str, version: int) -> str:
    """Expand a bare address to its host prefix the way iptables-save prints it.

    A slash-less source/destination gains ``/32`` for IPv4 and ``/128`` for IPv6 (the
      correct single-host prefix for each family), because a ``/32`` IPv6 definition
      would never compare equal to what ``ip6tables-save`` prints.

    Args:
        value (str): The ``value`` parameter.
        version (int): The ``version`` parameter.
    """
    if "/" in value:
        return value
    return f"{value}/32" if version == 4 else f"{value}/128"


# The protocol match modules iptables auto-loads for ``-p <protocol>``.
# ``iptables-save`` prints the loaded extension as ``-m <module>``, so a
# requested rule definition must carry the same pair to compare equal to
# the fact. The module name usually equals the protocol name, but not
# always: ``-p ipv6-icmp`` loads the ``icmp6`` extension, which is why
# the old ``["-m", protocol]`` guess never converged for ICMPv6 (issue
# #49). Protocols with no match extension -- ``all``, ``ip``, ``ipv6``
# and numeric protocols like ``47`` -- print no ``-m`` at all, so they
# are deliberately absent from this map.
_PROTOCOL_MATCH_MODULE = {
    "tcp": "tcp",
    "udp": "udp",
    "sctp": "sctp",
    "dccp": "dccp",
    "udplite": "udplite",
    "icmp": "icmp",
    "ipv6-icmp": "icmp6",
    "icmpv6": "icmp6",
    "esp": "esp",
    "ah": "ah",
}

# The ICMP type names iptables accepts for ``--icmp-type`` (IPv4), mapped
# to their numeric codes -- the ``xt_icmp_names`` table of
# ``libipt_icmp``. ``iptables-save`` always prints the numeric form, so a
# symbolic request must normalize to it before the definition can
# compare equal to the fact (issue #49: ``echo-request`` never equalled
# the printed ``8``).
_ICMP_TYPES = {
    "echo-reply": 0,
    "destination-unreachable": 3,
    "source-quench": 4,
    "redirect": 5,
    "echo-request": 8,
    "router-advertisement": 9,
    "router-solicitation": 10,
    "time-exceeded": 11,
    "parameter-problem": 12,
    "timestamp-request": 13,
    "timestamp-reply": 14,
    "address-mask-request": 17,
    "address-mask-reply": 18,
}

# The ICMPv6 type names iptables accepts for ``--icmpv6-type`` (IPv6),
# mapped to their numeric codes -- the ``xt_icmp_names`` table of
# ``libip6t_icmp6``. The British ``neighbour`` spelling is iptables'
# own. The SLAAC-plus-ping set a firewall role allows is 128..136.
_ICMPV6_TYPES = {
    "destination-unreachable": 1,
    "packet-too-big": 2,
    "time-exceeded": 3,
    "parameter-problem": 4,
    "echo-request": 128,
    "echo-reply": 129,
    "router-solicitation": 133,
    "router-advertisement": 134,
    "neighbour-solicitation": 135,
    "neighbour-advertisement": 136,
    "redirect": 137,
}


def _normalize_icmp_type(value: int | str, names: dict[str, int], label: str) -> str:
    """Normalize one ICMP/ICMPv6 type to the numeric string iptables-save prints.

    Accepts an int, a numeric string, or a symbolic name from ``names`` (``echo-request`` ->
      ``8``). Raises ``ValueError`` for an unknown name or an out-of-range number, so a typo
      fails the deploy instead of rendering a rule that never compares equal to the
      fact.

    Args:
        value (int | str): The ``value`` parameter.
        names (dict[str, int]): The ``names`` parameter.
        label (str): The ``label`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    text = str(value).strip().lower()
    if text in names:
        number = names[text]
    else:
        try:
            number = int(text)
        except ValueError:
            raise ValueError(
                f"unknown {label} type {value!r} (not a number or a known name)"
            ) from None
    if not 0 <= number <= 255:
        raise ValueError(f"{label} type must be 0-255 (got {number})")
    return str(number)


def _normalize_icmp_code(value: int | str, label: str) -> str:
    """Normalize one ICMP/ICMPv6 code to its numeric string form.

    Codes carry no symbolic names in iptables, so only an int or a numeric string is
      accepted; anything else is a ``ValueError``.

    Args:
        value (int | str): The ``value`` parameter.
        label (str): The ``label`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    text = str(value).strip()
    try:
        number = int(text)
    except ValueError:
        raise ValueError(
            f"{label} code must be a number 0-255 (got {value!r})"
        ) from None
    if not 0 <= number <= 255:
        raise ValueError(f"{label} code must be 0-255 (got {number})")
    return str(number)


def _persistence_command(binary: str, path: str) -> str:
    """The shell comparing the live rules against a saved snapshot file.

    Both sides drop ``#`` comment lines before comparing: the ``iptables-save`` header carries
      a fresh timestamp on every run, so a raw diff would always report drift. Command
      substitution keeps the whole probe POSIX-sh safe (no bash process substitution)
      and side-effect free. Inner failures propagate (``|| exit $?``) instead of being masked,
      so the surrounding ``_root_read`` wrapper can classify them: a missing binary or a denied
      live read surfaces for the ``sudo -n`` retry and the elevated re-read, and an
      unreadable snapshot says so on stderr rather than silently comparing against empty
      content (an *absent* snapshot is not an error -- it reads empty and compares as
      drifted). An empty live ruleset is real state: it matches only an empty or absent
      snapshot.

    Args:
        binary (str): The ``binary`` parameter.
        path (str): The ``path`` parameter.
    """
    quoted = shlex.quote(path)
    inner = (
        f"live=$({binary}-save) || exit $?; "
        f"live=$(printf '%s\\n' \"$live\" | sed '/^#/d'); "
        f"if [ -e {quoted} ] && [ ! -r {quoted} ]; then "
        f"echo {quoted}: Permission denied >&2; exit 1; fi; "
        f"saved=$(sed '/^#/d' {quoted} 2>/dev/null || true); "
        '[ -n "$live" ] && [ "$live" = "$saved" ] && echo synced || echo drifted'
    )
    return f"sh -c {shlex.quote(inner)}"


# --- Facts -------------------------------------------------------------------


class IptablesChains:
    """The iptables chains and their policies in one table.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |

    **Commands:**

    ```bash
    iptables-save -t <table> || sudo -n iptables-save -t <table>
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The ``:NAME POLICY [pkts:bytes]`` lines of ``iptables-save -t <table>`` map each chain to its policy word. A user-defined
          chain's policy is ``-`` (it has none); the built-in chains carry
          ACCEPT/DROP. The packet/byte counters on the same lines are ignored -- [`IptablesRulesOrdered`][reemote.modules.iptables.iptables.IptablesRulesOrdered]
          answers per-rule counters instead.
        Deliberate design choices: the ``table`` argument is shell-quoted rather than
          interpolated raw, there is no command-existence gate, and the bare ``iptables-save -t <table>``
          gains the two-tier root read (the module header's privilege note): the
          in-shell passwordless ``sudo -n`` retry, then an elevated re-read through ``run_shell_privileged``
          on a denial. A missing binary raises ``CommandNotFoundError`` instead of parsing as empty
          state.
        SimulatedHost seam note: the ``iptables_chains`` field stores table -> {chain: policy}; an
          unseeded table reads as {}. The ``firewall_reads_denied`` field makes the unprivileged tier
          answer the denial sentinel; the elevated re-read then returns to the seam for
          the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read. On ``SimulatedHost`` it reads the ``iptables_chains`` state store,
          deep-copying simulated values before returning.
    """

    # The ``:NAME POLICY
    # [pkts:bytes]`` lines of ``iptables-save -t <table>`` map each chain
    # to its policy word. A user-defined chain's policy is ``-`` (it has
    # none); the built-in chains carry ACCEPT/DROP. The packet/byte
    # counters on the same lines are ignored --
    # ``IptablesRulesOrdered`` answers per-rule counters instead.
    #
    # Deliberate design choices: the ``table`` argument is
    # shell-quoted rather than interpolated raw, there is no
    # command-existence gate, and the bare
    # ``iptables-save -t <table>`` gains the two-tier root read (the
    # module header's privilege note): the in-shell passwordless
    # ``sudo -n`` retry, then an elevated re-read through
    # ``run_shell_privileged`` on a denial. A missing binary raises
    # ``CommandNotFoundError`` instead of parsing as empty state.
    #
    # SimulatedHost seam note: the ``iptables_chains`` field stores
    # table -> {chain: policy}; an unseeded table reads as {}. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template gathering the chains over SSH (``<table>`` is the
    #: requested table, default ``filter``): the bare read plus the
    #: passwordless ``sudo -n`` retry tier (a denial re-reads elevated).
    COMMAND = "iptables-save -t <table> || sudo -n iptables-save -t <table>"

    #: The save binary this fact family runs (the IPv6 sibling flips it).
    BINARY = "iptables-save"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_chains"

    @classmethod
    def command(cls, table: str = "filter") -> str:
        """Two-tier root-read shell string ``_read`` probes for ``table``.

        """
        return _root_read_shell(f"{cls.BINARY} -t {shlex.quote(table)}")

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, str]:
        """Parse ``iptables-save`` chain lines into chain -> policy. Pure.

        """
        chains: dict[str, str] = {}
        for line in output:
            if line.startswith(":"):
                name, policy, _ = line[1:].split()
                chains[name] = policy
        return chains

    @classmethod
    async def process(cls, host: Host, table: str = "filter") -> dict[str, str]:
        chains = await cls._read(host, table, privileged=False)
        if chains is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            chains = await cls._read(host, table, privileged=True)
            if chains is _DENIED:
                # Nothing on this host elevates at all: the table is
                # unobservable rather than refused, so answer the empty
                # listing an unconfigured table would give.
                return {}
        return chains

    @classmethod
    async def _read(
        cls, host: Host, table: str, *, privileged: bool
    ) -> dict[str, str] | _ReadDenied:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly, with
            # copy-on-read; the denial sentinel is answered only on the
            # unprivileged tier, so the elevated re-read falls back to
            # this state (the elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return dict(state.get(table, {}))
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        command = f"{cls.BINARY} -t {shlex.quote(table)}"
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, command)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class Ip6tablesChains(IptablesChains):
    """The ip6tables chains and their policies in one table.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |

    **Commands:**

    ```bash
    ip6tables-save -t <table> || sudo -n ip6tables-save -t <table>
    ```

    **Returns:**

    ``dict[str, str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The IPv6 sibling of [`IptablesChains`][reemote.modules.iptables.iptables.IptablesChains]: the parse is inherited verbatim and only the save
          binary and the SimulatedHost seam field flip.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_chains`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesChains``: the parse is inherited
    # verbatim and only the save binary and the SimulatedHost seam field flip.

    #: Shell template gathering the chains over SSH (IPv6): the bare
    #: read plus the passwordless ``sudo -n`` retry tier.
    COMMAND = "ip6tables-save -t <table> || sudo -n ip6tables-save -t <table>"

    #: The save binary this fact family runs (IPv6).
    BINARY = "ip6tables-save"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_chains"


class IptablesRule(TypedDict):
    """``IptablesRule`` response fields.

    Returned by [`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules].

    Attributes:
        chain (str): The chain the rule lives in (the ``-A`` argument); the key may
            be omitted when the value is absent.
        jump (str): The rule's target (the ``-j`` argument), when the line carried
            one; the key may be omitted when the value is absent.
        protocol (str): The protocol match (``tcp``, ``udp``, ...), when set; the
            key may be omitted when the value is absent.
        source (str): The source address/CIDR match, when set; the key may be
            omitted when the value is absent.
        destination (str): The destination address/CIDR match, when set; the key may
            be omitted when the value is absent.
        in_interface (str): The incoming interface match, when set; the key may be
            omitted when the value is absent.
        out_interface (str): The outgoing interface match, when set; the key may be
            omitted when the value is absent.
        not_protocol (str): The negated protocol match (``! -p``), when set; the key
            may be omitted when the value is absent.
        not_source (str): The negated source match (``! -s``), when set; the key may
            be omitted when the value is absent.
        not_destination (str): The negated destination match (``! -d``), when set;
            the key may be omitted when the value is absent.
        not_in_interface (str): The negated incoming interface match, when set; the
            key may be omitted when the value is absent.
        not_out_interface (str): The negated outgoing interface match, when set; the
            key may be omitted when the value is absent.
        log_prefix (str): The LOG target's ``--log-prefix`` value, when set; the key may be
            omitted when the value is absent.
        to_destination (str): The DNAT target's ``--to-destination`` value, when set; the key may
            be omitted when the value is absent.
        to_source (str): The SNAT target's ``--to-source`` value, when set; the key may be
            omitted when the value is absent.
        to_ports (str): The REDIRECT target's ``--to-ports`` value, when set; the key may
            be omitted when the value is absent.
        extras (list[list[str]]): Every unmapped flag as sorted ``[flag, value]`` pairs
            (``-m`` modules, ``--dport``, ``--comment``, ``--log-level``, ...), with negation retained in
            the flag (``! --dport``), absent when the rule carried none.

    Note: Implementation details
        One parsed ``iptables-save`` rule line ([`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules]' entry), as a plain dict -- the ``_parse_iptables_rule``
          shape. Every key is NotRequired because the parser only records the flags the
          line actually carried; even ``chain``/``jump`` are absent on a degenerate line.
          The ``extras`` pairs are lists (not tuples) so the entries stay JSON-serializable
          and compare equal by value.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising. Optional keys (``chain``, ``jump``, ``protocol``, ``source``,
          ``destination``, ``in_interface``, ``out_interface``, ``not_protocol``, ``not_source``, ``not_destination``) are only present
          when the source output reports them.
    """

    # One parsed ``iptables-save`` rule line (``IptablesRules``' entry),
    # as a plain dict -- the ``_parse_iptables_rule`` shape.
    # Every key is NotRequired because the parser only records the flags
    # the line actually carried; even ``chain``/``jump`` are absent on a
    # degenerate line. The ``extras`` pairs are lists (not tuples) so the
    # entries stay JSON-serializable and compare equal by value.

    chain: NotRequired[str]
    jump: NotRequired[str]
    protocol: NotRequired[str]
    source: NotRequired[str]
    destination: NotRequired[str]
    in_interface: NotRequired[str]
    out_interface: NotRequired[str]
    not_protocol: NotRequired[str]
    not_source: NotRequired[str]
    not_destination: NotRequired[str]
    not_in_interface: NotRequired[str]
    not_out_interface: NotRequired[str]
    log_prefix: NotRequired[str]
    to_destination: NotRequired[str]
    to_source: NotRequired[str]
    to_ports: NotRequired[str]
    extras: NotRequired[list[list[str]]]


class IptablesRules:
    """The iptables rules of one table, as parsed rule definitions.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |

    **Commands:**

    ```bash
    iptables-save -t <table> || sudo -n iptables-save -t <table>
    ```

    **Returns:**

    ``list[IptablesRule]``

    ::: reemote.modules.iptables.iptables.IptablesRule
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
        Every ``-``-prefixed line of ``iptables-save -t <table>`` parses through ``_parse_iptables_rule`` into an ``IptablesRule``
          dict, in listing order (which is chain order, then rule order -- but the *line
          number* within a chain is not recorded; [`IptablesRulesOrdered`][reemote.modules.iptables.iptables.IptablesRulesOrdered] answers order and counters
          together). The table defaults to ``filter``; pass ``table="nat"``/``"mangle"``/``"raw"`` for the
          others.
        Deliberate design choices: the ``table`` argument is shell-quoted, there is no
          command-existence gate, and the save command gains the two-tier root read (the
          module header's privilege note); a missing binary raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``iptables_rules`` field stores table -> [rule definitions];
          an unseeded table reads as []. The ``firewall_reads_denied`` field makes the unprivileged tier
          answer the denial sentinel; the elevated re-read then returns to the seam for
          the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read. On ``SimulatedHost`` it reads the ``iptables_rules`` state store,
          deep-copying simulated values before returning.
    """

    # Every ``-``-prefixed
    # line of ``iptables-save -t <table>`` parses through
    # ``_parse_iptables_rule`` into an ``IptablesRule`` dict, in listing
    # order (which is chain order, then rule order -- but the *line
    # number* within a chain is not recorded; ``IptablesRulesOrdered``
    # answers order and counters together). The table defaults to
    # ``filter``; pass ``table="nat"``/``"mangle"``/``"raw"`` for the
    # others (the convenience ``IptablesNatRules`` proposal is this
    # argument).
    #
    # Deliberate design choices: the ``table`` argument is
    # shell-quoted, there is no command-existence gate, and the save
    # command gains the two-tier root read (the module header's
    # privilege note); a missing binary raises
    # ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``iptables_rules`` field stores
    # table -> [rule definitions]; an unseeded table reads as []. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template gathering the rules over SSH (``<table>`` is the
    #: requested table, default ``filter``): the bare read plus the
    #: passwordless ``sudo -n`` retry tier (a denial re-reads elevated).
    COMMAND = "iptables-save -t <table> || sudo -n iptables-save -t <table>"

    #: The save binary this fact family runs (the IPv6 sibling flips it).
    BINARY = "iptables-save"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_rules"

    @classmethod
    def command(cls, table: str = "filter") -> str:
        """Two-tier root-read shell string ``_read`` probes for ``table``.

        """
        return _root_read_shell(f"{cls.BINARY} -t {shlex.quote(table)}")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[IptablesRule]:
        """Parse ``iptables-save`` rule lines into definitions. Pure.

        """
        return [_parse_iptables_rule(line) for line in output if line.startswith("-")]

    @classmethod
    async def process(cls, host: Host, table: str = "filter") -> list[IptablesRule]:
        rules = await cls._read(host, table, privileged=False)
        if rules is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated from the inventory privilege data.
            rules = await cls._read(host, table, privileged=True)
            if rules is _DENIED:
                # Nothing on this host elevates at all: the table is
                # unobservable rather than refused, so answer the empty
                # rule list an unconfigured table would give.
                return []
        return rules

    @classmethod
    async def _read(
        cls, host: Host, table: str, *, privileged: bool
    ) -> list[IptablesRule] | _ReadDenied:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each definition including its extras pairs; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return [_copy_rule(rule) for rule in state.get(table, [])]
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        command = f"{cls.BINARY} -t {shlex.quote(table)}"
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, command)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class Ip6tablesRules(IptablesRules):
    """The ip6tables rules of one table, as parsed rule definitions.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |

    **Commands:**

    ```bash
    ip6tables-save -t <table> || sudo -n ip6tables-save -t <table>
    ```

    **Returns:**

    ``list[IptablesRule]``

    ::: reemote.modules.iptables.iptables.IptablesRule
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
        The IPv6 sibling of [`IptablesRules`][reemote.modules.iptables.iptables.IptablesRules]: the parse is inherited verbatim and only the save
          binary and the SimulatedHost seam field flip.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_rules`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesRules``: the parse is inherited
    # verbatim and only the save binary and the SimulatedHost seam field flip.

    #: Shell template gathering the rules over SSH (IPv6): the bare
    #: read plus the passwordless ``sudo -n`` retry tier.
    COMMAND = "ip6tables-save -t <table> || sudo -n ip6tables-save -t <table>"

    #: The save binary this fact family runs (IPv6).
    BINARY = "ip6tables-save"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_rules"


class IptablesOrderedRule(TypedDict):
    """``IptablesOrderedRule`` response fields.

    Returned by [`IptablesRulesOrdered`][reemote.modules.iptables.iptables.IptablesRulesOrdered].

    Attributes:
        chain (str): The chain the rule lives in (from the ``Chain`` header).
        number (int): The 1-based rule number within its chain (the ``--line-numbers`` column).
        packets (int): The exact packets counter (``-x``, never K/M-scaled).
        bytes (int): The exact bytes counter (``-x``, never K/M-scaled).
        target (str): The rule's target column (``ACCEPT``, ``DROP``, a user chain,
            ...).
        protocol (str): The protocol column as printed (``tcp``, ``udp``, ``all``,
            or a numeric protocol on some releases).
        opt (str): The options column, usually ``--``.
        in_interface (str): The incoming interface column (``*`` for any).
        out_interface (str): The outgoing interface column (``*`` for any).
        source (str): The source address/CIDR column (``0.0.0.0/0`` for any).
        destination (str): The destination address/CIDR column.
        options (str): The trailing match/target detail text (``tcp dpt:22``, ``ctstate RELATED,ESTABLISHED``,
            ...), ``""`` when the row carried none.

    Note: Implementation details
        One numbered, counted rule row ([`IptablesRulesOrdered`][reemote.modules.iptables.iptables.IptablesRulesOrdered]' entry), as a plain dict. Unlike
          ``IptablesRule`` (the iptables-save definition shape) every column is always present,
          because the ``-L -n -v -x --line-numbers`` listing is columnar; the counters are ints because ``-x``
          disables the K/M suffix scaling.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One numbered, counted rule row (``IptablesRulesOrdered``' entry),
    # as a plain dict. Unlike ``IptablesRule`` (the iptables-save
    # definition shape) every column is always present, because the
    # ``-L -n -v -x --line-numbers`` listing is columnar; the counters
    # are ints because ``-x`` disables the K/M suffix scaling.

    chain: str
    number: int
    packets: int
    bytes: int
    target: str
    protocol: str
    opt: str
    in_interface: str
    out_interface: str
    source: str
    destination: str
    options: str


class IptablesRulesOrdered:
    """The iptables rules with line numbers and packet/byte counters.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |
    | `chain` | <code>str &#124; None</code> | Optional chain name to list (`-L <chain>`); `None` lists every chain in the table. | `None` |

    **Commands:**

    ```bash
    iptables -t <table> -L <chain> -n -v -x --line-numbers || sudo -n iptables -t <table> -L <chain> -n -v -x --line-numbers
    ```

    **Returns:**

    ``list[IptablesOrderedRule]``

    ::: reemote.modules.iptables.iptables.IptablesOrderedRule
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
        ``chain`` narrows the listing to one chain; the default None lists every chain
          of the table and the ``Chain NAME (...)`` headers attribute each row. ``-n`` keeps
          addresses numeric (no DNS lookups -- a fact must not block on resolution).
        The ``protocol`` column stays as printed: releases disagree on numeric-vs-named
          protocol rendering under ``-n``, so no normalization is attempted. Chain
          policy/counter headers are not returned ([`IptablesChains`][reemote.modules.iptables.iptables.IptablesChains] answers policies).
        Reading the tables needs CAP_NET_ADMIN, so the listing rides the two-tier root
          read (the module header's privilege note): the in-shell passwordless ``sudo -n``
          retry, then an elevated re-read on a denial; a missing binary raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``iptables_ordered_rules`` field stores table -> [entries across all
          chains]; the ``chain`` argument filters that list, and the rule/flush/zero
          mutators keep the numbers renumbered per chain. The ``firewall_reads_denied`` field makes the
          unprivileged tier answer the denial sentinel; the elevated re-read then
          returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read. On ``SimulatedHost`` it reads the ``iptables_ordered_rules`` state store,
          deep-copying simulated values before returning.
    """

    # A reemote original answering the ordered-rules *and* rule-counters
    # proposals with one fact: ``-L`` is columnar, so one parse yields the
    # 1-based ``number`` (what ``iptables -I <chain> <number>`` and
    # ``-D <chain> <number>`` address) beside the exact ``packets``/
    # ``bytes`` counters (``-x`` defeats the K/M scaling that would make
    # auditing lossy). ``chain`` narrows the listing to one chain; the
    # default None lists every chain of the table and the ``Chain NAME
    # (...)`` headers attribute each row. ``-n`` keeps addresses numeric
    # (no DNS lookups -- a fact must not block on resolution).
    #
    # The ``protocol`` column stays as printed: releases disagree on
    # numeric-vs-named protocol rendering under ``-n``, so no
    # normalization is attempted. Chain policy/counter headers are not
    # returned (``IptablesChains`` answers policies).
    #
    # Reading the tables needs CAP_NET_ADMIN, so the listing rides the
    # two-tier root read (the module header's privilege note): the
    # in-shell passwordless ``sudo -n`` retry, then an elevated re-read
    # on a denial; a missing binary raises ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``iptables_ordered_rules`` field
    # stores table -> [entries across all chains]; the ``chain`` argument
    # filters that list, and the rule/flush/zero mutators keep the
    # numbers renumbered per chain. The ``firewall_reads_denied`` field
    # makes the unprivileged tier answer the denial sentinel; the
    # elevated re-read then returns to the seam for the answer.

    #: Shell template gathering the numbered rows over SSH (``<chain>``
    #: is omitted when the whole table is listed): the bare read plus the
    #: passwordless ``sudo -n`` retry tier (a denial re-reads elevated).
    COMMAND = (
        "iptables -t <table> -L <chain> -n -v -x --line-numbers "
        "|| sudo -n iptables -t <table> -L <chain> -n -v -x --line-numbers"
    )

    #: The binary this fact family runs (the IPv6 sibling flips it).
    BINARY = "iptables"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_ordered_rules"

    @classmethod
    def parse(cls, output: Iterable[str], chain: str | None = None) -> list[IptablesOrderedRule]:
        """Parse ``-L -n -v -x --line-numbers`` rows into entries. Pure.

        ``Chain NAME (...)`` headers set the current chain; a row whose first token is an integer is a
          rule (the column header line and blank lines contribute nothing). The first ten
          whitespace columns are fixed; everything after the destination column is the
          free-form ``options`` text.
        """
        rules: list[IptablesOrderedRule] = []
        current: str | None = None
        for line in output:
            if line.startswith("Chain "):
                parts = line.split()
                current = parts[1] if len(parts) > 1 else None
                continue
            columns = line.split(None, 9)
            if current is None or len(columns) < 10 or not columns[0].isdigit():
                continue
            if chain is not None and current != chain:
                continue
            # split(None, 9) caps at ten tokens, so the destination and
            # the trailing options share the last token; re-split it
            # once to separate the two columns.
            tail = columns[9].split(None, 1)
            rules.append(
                {
                    "chain": current,
                    "number": int(columns[0]),
                    "packets": int(columns[1]),
                    "bytes": int(columns[2]),
                    "target": columns[3],
                    "protocol": columns[4],
                    "opt": columns[5],
                    "in_interface": columns[6],
                    "out_interface": columns[7],
                    "source": columns[8],
                    "destination": tail[0],
                    "options": tail[1] if len(tail) > 1 else "",
                }
            )
        return rules

    @classmethod
    def command(cls, table: str = "filter", chain: str | None = None) -> str:
        """Two-tier root-read shell string ``_read`` probes for ``table``/``chain``.

        """
        target = f" {shlex.quote(chain)}" if chain is not None else ""
        cmd = f"{cls.BINARY} -t {shlex.quote(table)} -L{target} -n -v -x --line-numbers"
        return _root_read_shell(cmd)

    @classmethod
    async def process(
        cls, host: Host, table: str = "filter", chain: str | None = None
    ) -> list[IptablesOrderedRule]:
        rules = await cls._read(host, table, chain, privileged=False)
        if rules is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated from the inventory privilege data.
            rules = await cls._read(host, table, chain, privileged=True)
            if rules is _DENIED:
                # Nothing on this host elevates at all: the listing is
                # unobservable rather than refused, so answer the empty
                # rule list an unconfigured chain would give.
                return []
        return rules

    @classmethod
    async def _read(
        cls, host: Host, table: str, chain: str | None, *, privileged: bool
    ) -> list[IptablesOrderedRule] | _ReadDenied:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # filtering by chain and copying each flat entry dict; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return [
                dict(rule)
                for rule in state.get(table, [])
                if chain is None or rule["chain"] == chain
            ]
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        target = f" {shlex.quote(chain)}" if chain is not None else ""
        command = f"{cls.BINARY} -t {shlex.quote(table)} -L{target} -n -v -x --line-numbers"
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, command)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines(), chain)


class Ip6tablesRulesOrdered(IptablesRulesOrdered):
    """The ip6tables rules with line numbers and packet/byte counters.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `table` | `str` | Name of the iptables table to read (`-t <table>`), for example `filter` or `nat`. | `'filter'` |
    | `chain` | <code>str &#124; None</code> | Optional chain name to list (`-L <chain>`); `None` lists every chain in the table. | `None` |

    **Commands:**

    ```bash
    ip6tables -t <table> -L <chain> -n -v -x --line-numbers || sudo -n ip6tables -t <table> -L <chain> -n -v -x --line-numbers
    ```

    **Returns:**

    ``list[IptablesOrderedRule]``

    ::: reemote.modules.iptables.iptables.IptablesOrderedRule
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
        The IPv6 sibling of [`IptablesRulesOrdered`][reemote.modules.iptables.iptables.IptablesRulesOrdered]: the columnar parse is inherited verbatim (the
          address column simply holds IPv6 CIDRs) and only the binary and the
          SimulatedHost seam field flip.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_ordered_rules`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesRulesOrdered``: the columnar parse is
    # inherited verbatim (the address column simply holds IPv6 CIDRs)
    # and only the binary and the SimulatedHost seam field flip.

    #: Shell template gathering the numbered rows over SSH (IPv6): the
    #: bare read plus the passwordless ``sudo -n`` retry tier.
    COMMAND = (
        "ip6tables -t <table> -L <chain> -n -v -x --line-numbers "
        "|| sudo -n ip6tables -t <table> -L <chain> -n -v -x --line-numbers"
    )

    #: The binary this fact family runs (IPv6).
    BINARY = "ip6tables"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_ordered_rules"


class IptablesTables:
    """The iptables tables currently loaded in the kernel.

    **Commands:**

    ```bash
    cat /proc/net/ip_tables_names 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``/proc/net/ip_tables_names`` lists exactly the tables whose kernel modules are loaded (a table
          appears the first time something references it), in load order -- which is
          what the fact returns, unsorted, one name per line. The proc file is
          world-readable, so unlike the save/list facts this one needs no privileged
          login.
        The ``|| true`` guard masks a missing proc file (a kernel without the tables
          loaded) and a missing ``cat`` alike, so only ``HostConnectionError`` can surface.
        SimulatedHost seam note: the ``iptables_tables`` field stores the name list directly; the
          default [] models a host with no tables loaded.

        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``iptables_tables`` state store,
          deep-copying simulated values before returning.
    """

    # A reemote original: no other fact inventories the tables, yet
    # conditional logic ("only manage nat when the module is loaded")
    # needs one. ``/proc/net/ip_tables_names`` lists exactly the tables
    # whose kernel modules are loaded (a table appears the first time
    # something references it), in load order -- which is what the fact
    # returns, unsorted, one name per line. The proc file is
    # world-readable, so unlike the save/list facts this one needs no
    # privileged login.
    #
    # The ``|| true`` guard masks a missing proc file (a kernel without
    # the tables loaded) and a missing ``cat`` alike, so only
    # ``HostConnectionError`` can surface.
    #
    # SimulatedHost seam note: the ``iptables_tables`` field stores the
    # name list directly; the default [] models a host with no tables
    # loaded.

    #: Shell gathering the loaded table names over SSH.
    COMMAND = "cat /proc/net/ip_tables_names 2>/dev/null || true"

    #: The proc file this fact family reads (the IPv6 sibling flips it).
    PROC = "/proc/net/ip_tables_names"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_tables"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse proc-file lines into table names, in load order. Pure.

        """
        return [line.strip() for line in output if line.strip()]

    @classmethod
    async def process(cls, host: Host) -> list[str]:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly.
            return list(state)
        # Real transport: gather over asyncssh from the host's connection.
        stdout = await host.run_shell(f"cat {cls.PROC} 2>/dev/null || true")
        return cls.parse(stdout.splitlines())


class Ip6tablesTables(IptablesTables):
    """The ip6tables tables currently loaded in the kernel.

    **Commands:**

    ```bash
    cat /proc/net/ip6_tables_names 2>/dev/null || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The IPv6 sibling of [`IptablesTables`][reemote.modules.iptables.iptables.IptablesTables]: the IPv6 tables register in their own proc file,
          and only the path and the SimulatedHost seam field flip.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_tables`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesTables``: the IPv6 tables register in
    # their own proc file, and only the path and the SimulatedHost seam
    # field flip.

    #: Shell gathering the loaded table names over SSH (IPv6).
    COMMAND = "cat /proc/net/ip6_tables_names 2>/dev/null || true"

    #: The proc file this fact family reads (IPv6).
    PROC = "/proc/net/ip6_tables_names"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_tables"


class IptablesVersionInfo(TypedDict):
    """``IptablesVersionInfo`` response fields.

    Returned by [`IptablesVersion`][reemote.modules.iptables.iptables.IptablesVersion].

    Attributes:
        version (str): The iptables release string, as printed after the ``v``
            (e.g. ``1.8.9``).
        backend (str): The packet-filtering backend the binary drives: ``nf_tables`` or
            ``legacy``. A release too old to print a parenthesized backend reads ``legacy``
            (the nft backend arrived in 1.8).

    Note: Implementation details
        The [`IptablesVersion`][reemote.modules.iptables.iptables.IptablesVersion] fact's return record, as a plain dict. The backend matters because
          iptables-nft and iptables-legacy differ in extension behaviour and cannot
          share rule state -- a deploy can branch on it (gathered before the run) to
          pick the right tooling.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The ``IptablesVersion`` fact's return record, as a plain dict. The
    # backend matters because iptables-nft and iptables-legacy differ in
    # extension behaviour and cannot share rule state -- a deploy can
    # branch on it (gathered before the run) to pick the right tooling.

    version: str
    backend: str


class IptablesVersion:
    """The installed iptables release and its legacy-vs-nft backend.

    **Commands:**

    ```bash
    iptables --version
    ```

    **Returns:**

    ``IptablesVersionInfo`` | None

    ::: reemote.modules.iptables.iptables.IptablesVersionInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The ``--version`` probe needs no privileged login. Unparseable or empty output reads
          as None; a host without the binary raises ``CommandNotFoundError`` (exit 127, no guard).
        SimulatedHost seam note: the ``iptables_version`` field stores the record dict; the
          empty-dict default projects to None -- a simulated host whose version has not
          been seeded.

        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``iptables_version`` state store,
          deep-copying simulated values before returning. ``parse`` works by matching rows
          with ``_REGEX``, returning ``None`` when input is empty or unmatched.
    """

    # A reemote original: no other fact reports the version, yet the backend
    # question (``iptables v1.8.9 (nf_tables)`` vs ``(legacy)``) decides
    # whether a host's rules are even visible to nft tooling. The
    # ``--version`` probe needs no privileged login. Unparseable or
    # empty output reads as None; a host without the binary raises
    # ``CommandNotFoundError`` (exit 127, no guard).
    #
    # SimulatedHost seam note: the ``iptables_version`` field stores the
    # record dict; the empty-dict default projects to None -- a
    # simulated host whose version has not been seeded.

    #: Shell gathering the version banner over SSH.
    COMMAND = "iptables --version"

    #: The binary this fact family probes (the IPv6 sibling flips it).
    BINARY = "iptables"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_version"

    #: The banner shape: ``iptables v<release>`` with an optional
    #: parenthesized backend word.
    _REGEX = re.compile(r"ip6?tables v(\S+)(?: \((\w+)\))?")

    @classmethod
    def parse(cls, output: Iterable[str]) -> IptablesVersionInfo | None:
        """Parse the ``--version`` banner into a version record. Pure.

        """
        match = cls._REGEX.search("\n".join(output))
        if match is None:
            return None
        return {
            "version": match.group(1),
            "backend": match.group(2) or "legacy",
        }

    @classmethod
    async def process(cls, host: Host) -> IptablesVersionInfo | None:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly; the
            # empty dict models an unseeded (None-reading) host.
            return dict(state) if state else None  # type: ignore[return-value]
        # Real transport: gather over asyncssh from the host's connection.
        stdout = await host.run_shell(f"{cls.BINARY} --version")
        return cls.parse(stdout.splitlines())


class Ip6tablesVersion(IptablesVersion):
    """The installed ip6tables release and its legacy-vs-nft backend.

    **Commands:**

    ```bash
    ip6tables --version
    ```

    **Returns:**

    ``IptablesVersionInfo`` | None

    ::: reemote.modules.iptables.iptables.IptablesVersionInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The IPv6 sibling of [`IptablesVersion`][reemote.modules.iptables.iptables.IptablesVersion]: the banner regex already matches both binaries,
          and only the probed binary and the SimulatedHost seam field flip. The two
          families can be driven by different backends on a misconfigured host, so each
          is probed separately.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_version`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesVersion``: the banner regex already
    # matches both binaries, and only the probed binary and the
    # SimulatedHost seam field flip. The two families can be driven by
    # different backends on a misconfigured host, so each is probed
    # separately.

    #: Shell gathering the version banner over SSH (IPv6).
    COMMAND = "ip6tables --version"

    #: The binary this fact family probes (IPv6).
    BINARY = "ip6tables"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_version"


class IptablesModules:
    """The loaded ``xt_*`` iptables match/target kernel modules.

    **Commands:**

    ```bash
    lsmod | grep '^xt_' || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``lsmod`` is world-readable; the grep narrows to the netfilter extension family
          (the ``nf_*`` core modules are deliberately out of scope). Only the module-name column is kept, in listing
          order. The ``|| true`` guard masks both an empty grep (exit 1) and a missing
          lsmod, so only ``HostConnectionError`` can surface. Loading a module is [`server.modprobe`][reemote.modules.server.server.modprobe]'s job, not
          this namespace's.
        SimulatedHost seam note: the ``iptables_modules`` field stores the name list directly; the
          default [] models a host with no extension modules loaded.

        Transport uses ``run_shell`` transport.
    """

    # A reemote original: which ``-m`` extensions are usable on a host
    # is decided by the loaded ``xt_*`` modules (``xt_conntrack``,
    # ``xt_multiport``, ``xt_set``, ...). ``lsmod`` is world-readable;
    # the grep narrows to the netfilter extension family (the ``nf_*``
    # core modules are deliberately out of scope -- the proposal asked
    # for match availability). Only the module-name column is kept, in
    # listing order. The ``|| true`` guard masks both an empty grep
    # (exit 1) and a missing lsmod, so only ``HostConnectionError`` can
    # surface. Loading a module is ``server.modprobe``'s job, not this
    # namespace's.
    #
    # SimulatedHost seam note: the ``iptables_modules`` field stores the
    # name list directly; the default [] models a host with no extension
    # modules loaded.

    #: Shell gathering the loaded extension module names over SSH.
    COMMAND = "lsmod | grep '^xt_' || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse ``lsmod`` rows into module names, in listing order. Pure.

        """
        modules: list[str] = []
        for line in output:
            columns = line.split()
            if columns and columns[0].startswith("xt_"):
                modules.append(columns[0])
        return modules

    @classmethod
    async def process(cls, host: Host) -> list[str]:
        state = getattr(host, "iptables_modules", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly.
            return list(state)
        # Real transport: gather over asyncssh from the host's connection.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class IpSet(TypedDict):
    """``IpSet`` response fields.

    Returned by [`IpSets`][reemote.modules.iptables.iptables.IpSets].

    Attributes:
        type (str): The set's type (``hash:ip``, ``hash:net``, ``bitmap:port``, ...).
        revision (int): The kernel set-type revision number.
        header (str): The ``Header:`` line's creation parameters (``family inet hashsize 1024 maxelem 65536``), as printed.
        size_in_memory (int): The set's in-memory size in bytes.
        references (int): How many iptables rules reference the set.
        members (list[str]): The set's entries, one string per member (``10.0.0.5``,
            ``192.168.0.0/24``, ``10.0.0.5,tcp:80``); per-member counters/timeout suffixes are dropped, and an
            empty set reads [].

    Note: Implementation details
        One ipset container ([`IpSets`][reemote.modules.iptables.iptables.IpSets]' entry), as a plain dict. The member strings keep
          only the entry itself (the first whitespace token of each Members: row) so
          ``ipset add``/``del`` arguments compare equal to the listed membership regardless of
          the timeout/counter options a row may carry.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One ipset container (``IpSets``' entry), as a plain dict. The
    # member strings keep only the entry itself (the first whitespace
    # token of each Members: row) so ``ipset add``/``del`` arguments
    # compare equal to the listed membership regardless of the
    # timeout/counter options a row may carry.

    type: str
    revision: int
    header: str
    size_in_memory: int
    references: int
    members: list[str]


class IpSets:
    """The ipset containers, their types and their members.

    **Commands:**

    ```bash
    ipset list || sudo -n ipset list
    ```

    **Returns:**

    ``dict[str, IpSet]``

    ::: reemote.modules.iptables.iptables.IpSet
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
        Sets are the performance companion to ``-m set --match-set`` rules: one hash lookup replaces
          thousands of linear rules. ``ipset list`` needs CAP_NET_ADMIN, so the listing rides
          the two-tier root read (the module header's privilege note): the in-shell
          passwordless ``sudo -n`` retry, then an elevated re-read on a denial; a missing
          ipset binary raises ``CommandNotFoundError`` instead of reading {}.
        SimulatedHost seam note: the ``ipsets`` field stores name -> ``IpSet`` record; the
          create/destroy/entry mutators maintain it. The ``firewall_reads_denied`` field makes the
          unprivileged tier answer the denial sentinel; the elevated re-read then
          returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (there is no other ipset support): the
    # ``ipset list`` blocks -- ``Name:`` opens a set, the labeled fields
    # carry its metadata, and the rows after ``Members:`` are its
    # entries. Sets are the performance companion to ``-m set
    # --match-set`` rules: one hash lookup replaces thousands of linear
    # rules. ``ipset list`` needs CAP_NET_ADMIN, so the listing rides
    # the two-tier root read (the module header's privilege note): the
    # in-shell passwordless ``sudo -n`` retry, then an elevated re-read
    # on a denial; a missing ipset binary raises
    # ``CommandNotFoundError`` instead of reading {}.
    #
    # SimulatedHost seam note: the ``ipsets`` field stores name ->
    # ``IpSet`` record; the create/destroy/entry mutators maintain it.
    # The ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell gathering every set's metadata and membership over SSH:
    #: the bare read plus the passwordless ``sudo -n`` retry tier (a
    #: denial re-reads elevated).
    COMMAND = "ipset list || sudo -n ipset list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, IpSet]:
        """Parse ``ipset list`` blocks into name -> set records. Pure.

        """
        sets: dict[str, IpSet] = {}
        current: IpSet | None = None
        in_members = False
        for line in output:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("Name:"):
                current = {
                    "type": "",
                    "revision": 0,
                    "header": "",
                    "size_in_memory": 0,
                    "references": 0,
                    "members": [],
                }
                sets[stripped.split(":", 1)[1].strip()] = current
                in_members = False
                continue
            if current is None:
                continue
            if stripped == "Members:":
                in_members = True
                continue
            if in_members:
                # Keep only the entry token; timeout/packets/bytes
                # suffixes are per-member options, not membership.
                current["members"].append(stripped.split()[0])
                continue
            label, _, value = stripped.partition(":")
            value = value.strip()
            if label == "Type":
                current["type"] = value
            elif label == "Revision":
                current["revision"] = int(value) if value.isdigit() else 0
            elif label == "Header":
                current["header"] = value
            elif label == "Size in memory":
                current["size_in_memory"] = int(value) if value.isdigit() else 0
            elif label == "References":
                current["references"] = int(value) if value.isdigit() else 0
        return sets

    @classmethod
    async def process(cls, host: Host) -> dict[str, IpSet]:
        sets = await cls._read(host, privileged=False)
        if sets is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated from the inventory privilege data.
            sets = await cls._read(host, privileged=True)
            if sets is _DENIED:
                # Nothing on this host elevates at all: the set listing is
                # unobservable rather than refused, so answer the empty
                # mapping a host with no sets would give.
                return {}
        return sets

    @classmethod
    async def _read(
        cls, host: Host, *, privileged: bool
    ) -> dict[str, IpSet] | _ReadDenied:
        state = getattr(host, "ipsets", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member list; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return {
                name: {**info, "members": list(info["members"])}
                for name, info in state.items()
            }
        # Real transport: the probe reads directly or through passwordless
        # sudo -n; a denial surfaces the sentinel for the elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto("ipset list")
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, "ipset list")
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class IptablesPersistence:
    """Whether the live iptables rules match a saved snapshot file.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | <code>str &#124; None</code> | Path of the saved `iptables-save` snapshot file to compare the live rules against. | `None` |

    **Commands:**

    ```bash
    sh -c 'live=$(iptables-save) || exit $?; live=$(printf '"'"'%s\\n'"'"' "$live" | sed '"'"'/^#/d'"'"'); if [ -e <path> ] && [ ! -r <path> ]; then echo <path>: Permission denied >&2; exit 1; fi; saved=$(sed '"'"'/^#/d'"'"' <path> 2>/dev/null || true); [ -n "$live" ] && [ "$live" = "$saved" ] && echo synced || echo drifted'
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Comment lines are dropped on both sides before comparing because the save
          header's timestamp changes every run; an absent file or any difference reads
          False, and an empty live ruleset is real state (it matches only an empty or
          absent snapshot). The probe is read-only, and its inner failures propagate so
          the two-tier root read (the module header's privilege note) can classify them:
          a denied live or snapshot read re-reads the whole comparison elevated, and a
          missing binary raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``iptables_persistence`` field stores path -> synced bool; an
          unseeded path reads False (like an absent file). The save/restore mutators set
          the path True, and every rule/chain/flush mutation flips the stored paths back
          to False. The ``firewall_reads_denied`` field makes the unprivileged tier answer the denial
          sentinel; the elevated re-read then returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read. On ``SimulatedHost`` it reads the ``iptables_persistence`` state store,
          deep-copying simulated values before returning.
    """

    # A reemote original answering the persistence-status proposal:
    # True means the on-disk snapshot (default
    # ``/etc/iptables/rules.v4``, the iptables-persistent location)
    # reproduces the live rules, so ``iptables.save`` can skip the
    # write. Comment lines are dropped on both sides before comparing
    # because the save header's timestamp changes every run; an absent
    # file or any difference reads False, and an empty live ruleset is
    # real state (it matches only an empty or absent snapshot). The
    # probe is read-only, and its inner failures propagate so the
    # two-tier root read (the module header's privilege note) can
    # classify them: a denied live or snapshot read re-reads the whole
    # comparison elevated, and a missing binary raises
    # ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``iptables_persistence`` field stores
    # path -> synced bool; an unseeded path reads False (like an absent
    # file). The save/restore mutators set the path True, and every
    # rule/chain/flush mutation flips the stored paths back to False.
    # The ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template comparing the live rules against ``<path>`` (the
    #: probe ``_persistence_command`` builds, with the placeholder path).
    COMMAND = _persistence_command("iptables", "<path>")

    #: The save binary this fact family compares with.
    BINARY = "iptables"

    #: The snapshot path used when the caller passes none.
    DEFAULT_PATH = "/etc/iptables/rules.v4"

    #: The SimulatedHost state field this fact family reads.
    SEAM = "iptables_persistence"

    @classmethod
    def command(cls, path: str | None = None) -> str:
        """Two-tier root-read shell string ``_read`` probes for ``path``.

        """
        resolved = cls.DEFAULT_PATH if path is None else path
        return _root_read_shell(_persistence_command(cls.BINARY, resolved))

    @classmethod
    async def process(cls, host: Host, path: str | None = None) -> bool:
        path = cls.DEFAULT_PATH if path is None else path
        synced = await cls._read(host, path, privileged=False)
        if synced is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-run
            # the whole comparison elevated from the inventory privilege
            # data.
            synced = await cls._read(host, path, privileged=True)
            if synced is _DENIED:
                # Nothing on this host elevates at all: the comparison is
                # unobservable rather than refused, so answer "drifted" --
                # the snapshot cannot be trusted as matching what reemote
                # cannot read.
                return False
        return synced

    @classmethod
    async def _read(
        cls, host: Host, path: str, *, privileged: bool
    ) -> bool | _ReadDenied:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            # SimulatedHost seam: an unseeded path reads False, like an
            # absent snapshot file; the denial sentinel is answered only
            # on the unprivileged tier, so the elevated re-read falls
            # back to this state (the elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return bool(state.get(path, False))
        # Real transport: the composite probe propagates a denied live
        # read for classification; the elevated tier re-runs it whole.
        command = _persistence_command(cls.BINARY, path)
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, command)
            if stdout is _DENIED:
                return _DENIED
        return stdout.strip() == "synced"


class Ip6tablesPersistence(IptablesPersistence):
    """Whether the live ip6tables rules match a saved snapshot file.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | <code>str &#124; None</code> | Optional path of the saved `ip6tables-save` snapshot file to compare the live rules against; `None` uses `/etc/iptables/rules.v6`. | `None` |

    **Commands:**

    ```bash
    sh -c 'live=$(ip6tables-save) || exit $?; live=$(printf '"'"'%s\\n'"'"' "$live" | sed '"'"'/^#/d'"'"'); if [ -e <path> ] && [ ! -r <path> ]; then echo <path>: Permission denied >&2; exit 1; fi; saved=$(sed '"'"'/^#/d'"'"' <path> 2>/dev/null || true); [ -n "$live" ] && [ "$live" = "$saved" ] && echo synced || echo drifted'
    ```

    **Returns:**

    ``bool``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The IPv6 sibling of [`IptablesPersistence`][reemote.modules.iptables.iptables.IptablesPersistence]: only the save binary, the default snapshot path
          (``rules.v6``) and the SimulatedHost seam field flip; the comment-stripping
          comparison is inherited.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``ip6tables_persistence`` state store, deep-copying simulated values before returning.
    """

    # The IPv6 sibling of ``IptablesPersistence``: only the save binary,
    # the default snapshot path (``rules.v6``) and the SimulatedHost seam
    # field flip; the comment-stripping comparison is inherited.

    #: Shell template comparing the live rules against ``<path>`` (IPv6).
    COMMAND = _persistence_command("ip6tables", "<path>")

    #: The save binary this fact family compares with (IPv6).
    BINARY = "ip6tables"

    #: The snapshot path used when the caller passes none (IPv6).
    DEFAULT_PATH = "/etc/iptables/rules.v6"

    #: The SimulatedHost state field this fact family reads (IPv6).
    SEAM = "ip6tables_persistence"


# --- Operations ----------------------------------------------------------------


# --- iptables.chain / iptables.policy -------------------------------------------


@dataclass(frozen=True)
class IptablesChainCommand(Command):
    """``iptables -t <table> -N|-X <chain>``: create or delete one chain.

    The descriptor [`iptables.chain`][reemote.modules.iptables.iptables.chain] yields for existence changes. The ``present`` flag toggles
      ``-N`` (new chain) vs ``-X`` (delete); a user chain created with ``-N`` has
      policy ``-`` until referenced. Chain and table are ``shlex``-quoted.

    Yielded by [`chain`][reemote.modules.iptables.iptables.chain] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``chain``, ``table``, ``version``, ``present``, ``wait``.
    """

    chain: str
    table: str = "filter"
    version: int = 4
    present: bool = True
    wait: bool | int = False

    def shell(self) -> str:
        action = "-N" if self.present else "-X"
        parts = [
            _binary(self.version),
            "-t",
            shlex.quote(self.table),
            action,
            shlex.quote(self.chain),
            *_wait_args(self.wait),
        ]
        return " ".join(parts)


@dataclass(frozen=True)
class IptablesPolicyCommand(Command):
    """``iptables -t <table> -P <chain> <policy>``: set one chain's policy.

    The descriptor both [`iptables.chain`][reemote.modules.iptables.iptables.chain] (its ``policy`` argument) and the standalone [`iptables.policy`][reemote.modules.iptables.iptables.policy]
      yield. Only built-in chains accept a policy on a real host; the kernel rejects
      ``-P`` on a user chain. Chain, table and the validated policy word are
      ``shlex``-quoted.

    Yielded by [`chain`][reemote.modules.iptables.iptables.chain] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``chain``, ``policy``, ``table``, ``version``, ``wait``.
    """

    chain: str
    policy: str
    table: str = "filter"
    version: int = 4
    wait: bool | int = False

    def shell(self) -> str:
        parts = [
            _binary(self.version),
            "-t",
            shlex.quote(self.table),
            "-P",
            shlex.quote(self.chain),
            shlex.quote(self.policy),
            *_wait_args(self.wait),
        ]
        return " ".join(parts)


async def chain(
    ctx: OpContext,
    chain: str,
    present: bool = True,
    table: str = "filter",
    policy: str | None = None,
    version: int = 4,
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add, remove or update an iptables chain.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str): The name of the chain to manage.
        present (bool, optional): Whether the chain should exist. Defaults to True.
        table (str, optional): The iptables table the chain belongs to. Defaults to
            'filter'.
        policy (str | None, optional): The policy the chain should have (built-in
            chains only -- the kernel rejects ``-P`` on user chains). Defaults to None.
        version (int, optional): Whether to target iptables (4) or ip6tables (6).
            Defaults to 4.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; an integer waits that many seconds; False preserves
            iptables' fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables chain commands.

    Descriptor types yielded on changes: ``IptablesChainCommand``, ``IptablesPolicyCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Create a user chain (the commands need root)
        yield op(
            iptables.chain,
            name="Add the SSH brute-force chain",
            chain="SSH_BRUTE_FORCE",
            sudo=True,
        )

        # Create a chain in the nat table with a default policy
        # (-P is only valid on built-in chains)
        yield op(
            iptables.chain,
            name="Prepare the proxy chain",
            chain="PROXY",
            table="nat",
            policy="DROP",
            sudo=True,
        )

        # Remove a user chain
        yield op(
            iptables.chain,
            name="Drop the old chain",
            chain="SSH_BRUTE_FORCE",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``IptablesChainCommand`` then ``IptablesPolicyCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Idempotent on the Chains fact. present=False deletes an existing
    # chain (-X) and no-ops an absent one; present=True creates a
    # missing chain (-N) and sets the policy (-P) when one is requested
    # and differs (or the chain is being created). The no-op reasons use
    # a fixed wording. ``policy`` is not validated against the built-in
    # chains (system chains only by convention, not enforced here) --
    # the standalone ``policy`` operation is the validated alternative.
    # The commands need root: flag the request ``sudo=True``.
    # ``**kwargs`` absorbs any global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    _binary(version)
    _wait_args(wait)
    fact = IptablesChains if version == 4 else Ip6tablesChains
    chains = await ctx.facts.get(fact, table)
    reasons: list[str] = []

    if not present:
        if chain in chains:
            ctx.changed = True
            reasons.append(f"iptables chain {chain} will be deleted")
            yield IptablesChainCommand(
                chain=chain, table=table, version=version, present=False, wait=wait
            )
        else:
            reasons.append(f"iptables chain {chain} does not exist")
        ctx.reason = "; ".join(reasons)
        return

    if chain not in chains:
        ctx.changed = True
        reasons.append(f"iptables chain {chain} will be created")
        yield IptablesChainCommand(chain=chain, table=table, version=version, present=True, wait=wait)
    else:
        reasons.append(f"iptables chain {chain} exists")

    if policy and (chain not in chains or chains[chain] != policy):
        ctx.changed = True
        reasons.append(f"iptables chain {chain} policy will be set to {policy}")
        yield IptablesPolicyCommand(
            chain=chain, policy=policy, table=table, version=version, wait=wait
        )
    elif policy:
        reasons.append(f"iptables chain {chain} policy is already {policy}")

    ctx.reason = "; ".join(reasons)


async def policy(
    ctx: OpContext,
    chain: str,
    policy: str,
    table: str = "filter",
    version: int = 4,
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Set the default policy of a built-in iptables chain.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str): The built-in chain whose policy to set (``INPUT``, ``FORWARD``,
            ``OUTPUT``, ``PREROUTING``, ``POSTROUTING`` -- which exist depends on the table).
        policy (str): The policy target: ``ACCEPT``, ``DROP``, ``QUEUE`` or ``RETURN``.
        table (str, optional): The iptables table the chain belongs to. Defaults to
            'filter'.
        version (int, optional): Whether to target iptables (4) or ip6tables (6).
            Defaults to 4.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; an integer waits that many seconds; False preserves
            iptables' fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables policy commands.

    Descriptor types yielded on changes: ``IptablesPolicyCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Default-deny incoming traffic (the command needs root)
        yield op(
            iptables.policy,
            name="Default DROP on INPUT",
            chain="INPUT",
            policy="DROP",
            sudo=True,
        )

        # Same for IPv6 (ip6tables), on a different table
        yield op(
            iptables.policy,
            name="ACCEPT forwarded IPv6 traffic",
            chain="FORWARD",
            policy="ACCEPT",
            table="filter",
            version=6,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Descriptors are constructed in code order (``IptablesPolicyCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the standalone-policy proposal): ``chain``
    # couples policy management to chain existence;
    # this operation manages the policy alone, idempotent on the Chains
    # fact. Unlike ``chain``'s unvalidated ``policy`` argument it
    # validates the policy word against iptables' built-in targets
    # (ACCEPT/DROP/QUEUE/RETURN) -- a static check that never depends on
    # fact state. Chain *existence* is deliberately not validated
    # against the fact for the same reason; a -P on a missing
    # chain fails at apply time with CommandError. The command needs
    # root: flag the request ``sudo=True``.
    _binary(version)
    _wait_args(wait)
    if policy not in ("ACCEPT", "DROP", "QUEUE", "RETURN"):
        raise ValueError(
            f"policy must be ACCEPT, DROP, QUEUE or RETURN (got {policy!r})"
        )
    fact = IptablesChains if version == 4 else Ip6tablesChains
    chains = await ctx.facts.get(fact, table)
    if chains.get(chain) != policy:
        ctx.changed = True
        ctx.reason = f"iptables chain {chain} policy will be set to {policy}"
        yield IptablesPolicyCommand(
            chain=chain, policy=policy, table=table, version=version, wait=wait
        )
    else:
        ctx.reason = f"iptables chain {chain} policy is already {policy}"


# --- iptables.rule ---------------------------------------------------------------


@dataclass(frozen=True)
class IptablesRuleCommand(Command):
    """``iptables -t <table> -A|-I|-D <chain> [n] <spec>``: one rule change.

    The descriptor [`iptables.rule`][reemote.modules.iptables.iptables.rule] yields. ``action`` is the iptables verb (``-A`` append,
      ``-I`` insert, ``-D`` delete); ``position`` is the 1-based line number an insert
      addresses (None appends at the top). ``spec`` carries the pre-rendered rule
      arguments -- matches, the ``extras`` text, the jump and the target options -- as a
      hashable token tuple, so the descriptor stays frozen and stable across phases.
      Chain and table are ``shlex``-quoted; the spec tokens were quoted where
      user-supplied when the operation built them.

    Yielded by [`rule`][reemote.modules.iptables.iptables.rule] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``chain``, ``spec``, ``table``, ``version``, ``position``, ``wait``.
    """

    action: str
    chain: str
    spec: tuple[str, ...]
    table: str = "filter"
    version: int = 4
    position: int | None = None
    wait: bool | int = False

    def shell(self) -> str:
        parts = [
            _binary(self.version),
            "-t",
            shlex.quote(self.table),
            self.action,
            shlex.quote(self.chain),
        ]
        if self.action == "-I" and self.position is not None:
            parts.append(str(self.position))
        parts.extend(_wait_args(self.wait))
        parts.extend(self.spec)
        return " ".join(parts)


async def rule(
    ctx: OpContext,
    chain: str,
    jump: str,
    present: bool = True,
    table: str = "filter",
    append: bool = True,
    version: int = 4,
    position: int | None = None,
    protocol: str | None = None,
    not_protocol: str | None = None,
    source: str | None = None,
    not_source: str | None = None,
    destination: str | None = None,
    not_destination: str | None = None,
    in_interface: str | None = None,
    not_in_interface: str | None = None,
    out_interface: str | None = None,
    not_out_interface: str | None = None,
    to_destination: str | None = None,
    to_source: str | None = None,
    to_ports: int | str | None = None,
    log_prefix: str | None = None,
    log_level: int | str | None = None,
    destination_port: int | None = None,
    source_port: int | None = None,
    destination_ports: tuple[int | str, ...] = (),
    source_ports: tuple[int | str, ...] = (),
    ctstate: tuple[str, ...] = (),
    limit: str | None = None,
    limit_burst: int | None = None,
    match_set: tuple[str, str] | None = None,
    icmp_type: int | str | None = None,
    icmpv6_type: int | str | None = None,
    icmpv6_code: int | str | None = None,
    comment: str | None = None,
    extras: str = "",
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add or remove an iptables rule, with typed match extensions.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str): The chain this rule should live in.
        jump (str): The target of the rule (``ACCEPT``, ``DROP``, ``LOG``, ``DNAT``, a
            user chain, ...).
        present (bool, optional): Whether the rule should exist. Defaults to True.
        table (str, optional): The iptables table this rule belongs to. Defaults to
            'filter'.
        append (bool, optional): Whether to append (True) or insert at the top
            (False) when adding the rule. Defaults to True.
        version (int, optional): Whether to target iptables (4) or ip6tables (6).
            Defaults to 4.
        position (int | None, optional): The 1-based line number to insert a new
            rule at (overrides ``append``); an existing rule is never repositioned.
            Defaults to None.
        protocol (str | None, optional): Filter by protocol (``tcp``, ``udp``, ...;
            case-insensitive). Defaults to None.
        not_protocol (str | None, optional): Negated protocol filter. Defaults to
            None.
        source (str | None, optional): Filter by source address/CIDR. Defaults to
            None.
        not_source (str | None, optional): Negated source filter. Defaults to None.
        destination (str | None, optional): Filter by destination address/CIDR.
            Defaults to None.
        not_destination (str | None, optional): Negated destination filter. Defaults
            to None.
        in_interface (str | None, optional): Filter by incoming interface. Defaults
            to None.
        not_in_interface (str | None, optional): Negated incoming interface filter.
            Defaults to None.
        out_interface (str | None, optional): Filter by outgoing interface. Defaults
            to None.
        not_out_interface (str | None, optional): Negated outgoing interface filter.
            Defaults to None.
        to_destination (str | None, optional): Where to route when ``jump="DNAT"`` (requires
            ``table="nat"``). Defaults to None.
        to_source (str | None, optional): Where to route when ``jump="SNAT"`` (requires
            ``table="nat"``). Defaults to None.
        to_ports (int | str | None, optional): Where to route when ``jump="REDIRECT"`` (requires
            ``table="nat"``). Defaults to None.
        log_prefix (str | None, optional): Log prefix when ``jump="LOG"``. Defaults to
            None.
        log_level (int | str | None, optional): Syslog level when ``jump="LOG"`` (0-7 or a
            level name). Defaults to None.
        destination_port (int | None, optional): Destination port shortcut (requires
            ``protocol``). Defaults to None.
        source_port (int | None, optional): Source port shortcut (requires ``protocol``).
            Defaults to None.
        destination_ports (tuple[int | str, ...], optional): Multiport destination
            match, e.g. ``(80, 443)`` or ``("8000:9000",)`` (requires ``protocol``). Defaults to ().
        source_ports (tuple[int | str, ...], optional): Multiport source match
            (requires ``protocol``). Defaults to ().
        ctstate (tuple[str, ...], optional): Conntrack state match, e.g. ``("ESTABLISHED", "RELATED")``.
            Compared as a set, since ``iptables-save`` repacks the states in its own order.
            Defaults to ().
        limit (str | None, optional): Rate limit match, e.g. ``"50/sec"`` or ``"10/min"``.
            Defaults to None.
        limit_burst (int | None, optional): Burst allowance for ``limit`` (requires
            ``limit``). Defaults to None.
        match_set (tuple[str, str] | None, optional): An ipset match as ``(set_name, direction)``
            where direction is ``src``, ``dst`` or a comma combination (e.g. ``("blacklist", "src")``);
            manage the set with [`iptables.ipset`][reemote.modules.iptables.iptables.ipset]. Defaults to None.
        icmp_type (int | str | None, optional): The ICMP type match for ``protocol="icmp"``
            (IPv4) -- a number, a numeric string, or a symbolic name iptables accepts
            (``echo-request``, ``destination-unreachable``, ...), normalized to the numeric form ``iptables-save`` prints.
            Requires ``protocol="icmp"``. Defaults to None.
        icmpv6_type (int | str | None, optional): The ICMPv6 type match for ``protocol="ipv6-icmp"``
            (IPv6) -- a number, a numeric string, or a symbolic name (``echo-request``, ``router-solicitation``,
            ``neighbour-advertisement``, ...), normalized to the numeric form. Requires ``protocol="ipv6-icmp"``. Defaults to
            None.
        icmpv6_code (int | str | None, optional): The ICMPv6 code match, rendered as
            ``--icmpv6-type <type>/<code>``. Requires ``icmpv6_type``. Defaults to None.
        comment (str | None, optional): Rule comment (the ``comment`` match -- the
            reliable idempotency/auditing marker). Defaults to None.
        extras (str, optional): Raw iptables extension arguments for anything the
            typed parameters do not cover (e.g. ``"-m physdev --physdev-in eth0"``). Defaults to ''.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; a non-negative integer waits that many seconds; False
            preserves iptables' fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables rule commands.

    Descriptor types yielded on changes: ``IptablesRuleCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Allow HTTPS (iptables -t filter -A INPUT -p tcp --dport 443 -j ACCEPT)
        yield op(
            iptables.rule,
            name="Allow HTTPS",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=443,
            sudo=True,
        )

        # Accept return traffic, inserted above a catch-all DROP
        # (-I without a position inserts at the top)
        yield op(
            iptables.rule,
            name="Accept established connections",
            chain="INPUT",
            jump="ACCEPT",
            ctstate=("ESTABLISHED", "RELATED"),
            append=False,
            sudo=True,
        )

        # Port-forward 8080 to a local web server
        # (iptables -t nat -A PREROUTING -p tcp --dport 8080 -j DNAT --to-destination 127.0.0.1:80)
        yield op(
            iptables.rule,
            name="Redirect 8080 to the internal web server",
            chain="PREROUTING",
            jump="DNAT",
            table="nat",
            protocol="tcp",
            destination_port=8080,
            to_destination="127.0.0.1:80",
            sudo=True,
        )

        # Rate-limit logged drops, marked with a comment for idempotent re-runs
        yield op(
            iptables.rule,
            name="Log and drop everything else",
            chain="INPUT",
            jump="LOG",
            log_prefix="reemote DROP: ",
            log_level="info",
            limit="10/min",
            limit_burst=5,
            comment="default-drop-log",
            sudo=True,
        )

        # Drop any source listed in an ipset (manage the set with iptables.ipset)
        yield op(
            iptables.rule,
            name="Drop blacklisted sources",
            chain="INPUT",
            jump="DROP",
            match_set=("blacklist", "src"),
            position=1,
            sudo=True,
        )

        # Allow ICMP echo-request (ping); the symbolic name normalizes to the
        # numeric 8 that iptables-save prints, so the rule converges
        # (iptables -t filter -A INPUT -p icmp --icmp-type 8 -j ACCEPT)
        yield op(
            iptables.rule,
            name="Allow IPv4 ping",
            chain="INPUT",
            jump="ACCEPT",
            protocol="icmp",
            icmp_type="echo-request",
            sudo=True,
        )

        # Allow the ICMPv6 types SLAAC and ping need on IPv6; -p ipv6-icmp
        # loads the icmp6 match module, which the definition now records
        # (ip6tables -t filter -A INPUT -p ipv6-icmp --icmpv6-type 128 -j ACCEPT)
        yield op(
            iptables.rule,
            name="Allow IPv6 ping",
            chain="INPUT",
            jump="ACCEPT",
            version=6,
            protocol="ipv6-icmp",
            icmpv6_type="echo-request",
            sudo=True,
        )

        # Remove a rule (present=False deletes the matching rule with -D)
        yield op(
            iptables.rule,
            name="Stop allowing HTTP",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=80,
            present=False,
            sudo=True,
        )

        # Wait up to 30 seconds for another iptables process to release the lock
        yield op(
            iptables.rule,
            name="Allow HTTPS with xtables lock wait",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=443,
            wait=30,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Early-return gates skip yielding when ``comparison in existing`` or ``comparison not in existing`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``IptablesRuleCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The rule definition (named matches + the sorted extras pair list)
    # is compared against the Rules fact; a missing wanted rule yields
    # -A (or -I), an existing unwanted rule yields -D, and the no-op
    # reasons use a fixed wording (including the "does not exists"
    # grammar).
    #
    # Typed matchers (the typed-matcher decision): ``ctstate``,
    # ``destination_ports``/``source_ports`` (multiport), ``limit``/
    # ``limit_burst``, ``match_set`` and ``log_level`` are first-class
    # parameters folded into the same extras comparison the
    # port/comment shortcuts use, so idempotence works unchanged --
    # iptables-save prints the extensions as ordinary flags and the
    # sorted pair list compares order-independently. One flag needs more:
    # ``--ctstate`` carries a comma-separated *set*, which the kernel
    # repacks into its own order (``ESTABLISHED,RELATED`` reads back as
    # ``RELATED,ESTABLISHED``), so pair sorting alone never converged and
    # a repeated request appended a duplicate rule. Both sides of the
    # membership test take ``_canonical_rule``, which sorts that value's
    # parts; the rendered command keeps the caller's order. The ICMP/ICMPv6
    # matchers (``icmp_type``/``icmpv6_type``/``icmpv6_code``) join the
    # same comparison, but normalize a symbolic type to the numeric form
    # iptables-save prints (``echo-request`` -> ``8``), because the
    # literal pair would never converge otherwise; their ``-m icmp`` /
    # ``-m icmp6`` pair comes from the protocol map below, not from the
    # matcher, so it is never duplicated. ``log_level``
    # renders AFTER the jump (LOG target options must follow -j LOG)
    # but compares through extras, because the fact has no named
    # log_level key. ``position`` inserts a new rule at an explicit line
    # number; an existing rule at a different position is left alone
    # (the destructive ``exact`` reordering proposal was dropped).
    #
    # Deliberate design choices: validation errors raise ValueError
    # (reemote's convention); a bare IPv6 source/destination normalizes
    # to /128 (not /32 for both families, which never matches
    # ip6tables-save output); ``not_protocol`` is lowercased in the
    # definition too (lowercasing only the command would leave an
    # uppercase not_protocol that never compares equal to the fact -- an
    # idempotence bug); user-supplied spec values are shlex-quoted (safe
    # tokens render unchanged, so the expected commands still match).
    #
    # The commands need root: flag the request ``sudo=True``.
    # ``**kwargs`` absorbs any further global arguments (``op()`` already
    # strips ``name``/``sudo``/``su``).
    _binary(version)
    _wait_args(wait)
    if isinstance(to_ports, int):
        to_ports = f"{to_ports}"

    # The typed matchers and the port/comment shortcuts all extend the
    # extras string; the comparison parses it back into sorted pairs,
    # exactly as for destination_port/source_port/comment.
    extra_bits = extras
    if destination_port:
        extra_bits = f"{extra_bits} --dport {destination_port}"
    if source_port:
        extra_bits = f"{extra_bits} --sport {source_port}"
    if destination_ports:
        ports = ",".join(str(port) for port in destination_ports)
        extra_bits = f"{extra_bits} -m multiport --dports {ports}"
    if source_ports:
        ports = ",".join(str(port) for port in source_ports)
        extra_bits = f"{extra_bits} -m multiport --sports {ports}"
    if ctstate:
        extra_bits = f"{extra_bits} -m conntrack --ctstate {','.join(ctstate)}"
    if limit:
        extra_bits = f"{extra_bits} -m limit --limit {limit}"
    if limit_burst is not None:
        if not limit:
            raise ValueError("iptables limit_burst requires limit")
        extra_bits = f"{extra_bits} --limit-burst {limit_burst}"
    if match_set:
        extra_bits = f"{extra_bits} -m set --match-set {match_set[0]} {match_set[1]}"
    if icmp_type is not None:
        if not protocol or protocol.lower() != "icmp":
            raise ValueError(
                "iptables icmp_type requires protocol='icmp' "
                f"(protocol={protocol!r})"
            )
        extra_bits = (
            f"{extra_bits} --icmp-type "
            f"{_normalize_icmp_type(icmp_type, _ICMP_TYPES, 'ICMP')}"
        )
    if icmpv6_type is not None or icmpv6_code is not None:
        if not protocol or protocol.lower() != "ipv6-icmp":
            raise ValueError(
                "iptables icmpv6_type/icmpv6_code requires protocol='ipv6-icmp' "
                f"(protocol={protocol!r})"
            )
        if icmpv6_type is None:
            raise ValueError("iptables icmpv6_code requires icmpv6_type")
        rendered_type = _normalize_icmp_type(icmpv6_type, _ICMPV6_TYPES, "ICMPv6")
        if icmpv6_code is not None:
            rendered_type = (
                f"{rendered_type}/{_normalize_icmp_code(icmpv6_code, 'ICMPv6')}"
            )
        extra_bits = f"{extra_bits} --icmpv6-type {rendered_type}"
    if comment:
        extra_bits = f"{extra_bits} -m comment --comment {shlex.quote(comment)}"

    extras_list = _parse_extras(shlex.split(extra_bits))

    # When protocol is set, iptables automagically loads the protocol's
    # match extension, which iptables-save prints as ``-m <module>``.
    # The module name is looked up rather than guessed from the protocol
    # name (issue #49): ``-p ipv6-icmp`` loads ``icmp6``, and ``all`` /
    # numeric protocols load no extension at all, so a blind
    # ``["-m", protocol]`` never compared equal to the fact for those.
    if protocol:
        protocol = protocol.lower()
        match_module = _PROTOCOL_MATCH_MODULE.get(protocol)
        if match_module is not None:
            extras_list.append(["-m", match_module])
            extras_list.sort()
    elif destination_port or source_port or destination_ports or source_ports:
        # --dport/--sport and multiport need -m [tcp|udp|...], which
        # only -p supplies.
        raise ValueError(
            "iptables cannot filter by destination_port/source_port without a protocol"
        )

    # NAT target arguments are only valid on the nat table with their
    # matching jump (validated here, message text preserved).
    if to_destination and (table != "nat" or jump != "DNAT"):
        raise ValueError(
            "iptables only supports to_destination on the nat table and the DNAT jump "
            f"(table={table}, jump={jump})"
        )
    if to_source and (table != "nat" or jump != "SNAT"):
        raise ValueError(
            "iptables only supports to_source on the nat table and the SNAT jump "
            f"(table={table}, jump={jump})"
        )
    if to_ports and (table != "nat" or jump != "REDIRECT"):
        raise ValueError(
            "iptables only supports to_ports on the nat table and the REDIRECT jump "
            f"(table={table}, jump={jump})"
        )
    if log_prefix and jump != "LOG":
        raise ValueError(
            f"iptables only supports log_prefix with the LOG jump (jump={jump})"
        )
    if log_level is not None:
        if jump != "LOG":
            raise ValueError(
                f"iptables only supports log_level with the LOG jump (jump={jump})"
            )
        # The fact parses --log-level into extras (no named key), so the
        # comparison joins it there; the rendering places it after -j.
        extras_list.append(["--log-level", str(log_level)])
        extras_list.sort()
    if position is not None and position < 1:
        raise ValueError(f"position must be a positive rule number (got {position!r})")

    definition: dict[str, Any] = {
        "chain": chain,
        "jump": jump,
        "protocol": protocol,
        "source": source,
        "destination": destination,
        "in_interface": in_interface,
        "out_interface": out_interface,
        "not_protocol": not_protocol.lower() if not_protocol else None,
        "not_source": not_source,
        "not_destination": not_destination,
        "not_in_interface": not_in_interface,
        "not_out_interface": not_out_interface,
        # These go *after* the jump argument when rendered.
        "log_prefix": log_prefix,
        "to_destination": to_destination,
        "to_source": to_source,
        "to_ports": to_ports,
        "extras": sorted(extras_list),
    }
    definition = {
        key: (
            _normalize_host(value, version)
            if key in ("source", "not_source", "destination", "not_destination")
            else value
        )
        for key, value in definition.items()
        if value
    }

    fact = IptablesRules if version == 4 else Ip6tablesRules
    rules = await ctx.facts.get(fact, table)

    # The canonical form on both sides, so a set-valued matcher the
    # kernel repacked still matches the request that set it.
    comparison = _canonical_rule(definition)
    existing = [_canonical_rule(rule) for rule in rules]

    if present:
        if comparison in existing:
            ctx.reason = f"iptables {chain} rule exists"
            return
        action = "-I" if position is not None else ("-A" if append else "-I")
        ctx.reason = f"iptables {chain} rule will be added"
    else:
        if comparison not in existing:
            ctx.reason = f"iptables {chain} rule does not exists"
            return
        action = "-D"
        ctx.reason = f"iptables {chain} rule will be deleted"

    # Build the command spec in a fixed argument order: positive
    # matches, negated matches, the extras text, the jump, then the
    # target options.
    spec: list[str] = []
    if protocol:
        spec.extend(("-p", protocol))
    if source:
        spec.extend(("-s", shlex.quote(source)))
    if destination:
        spec.extend(("-d", shlex.quote(destination)))
    if in_interface:
        spec.extend(("-i", shlex.quote(in_interface)))
    if out_interface:
        spec.extend(("-o", shlex.quote(out_interface)))
    if not_protocol:
        spec.extend(("!", "-p", not_protocol.lower()))
    if not_source:
        spec.extend(("!", "-s", shlex.quote(not_source)))
    if not_destination:
        spec.extend(("!", "-d", shlex.quote(not_destination)))
    if not_in_interface:
        spec.extend(("!", "-i", shlex.quote(not_in_interface)))
    if not_out_interface:
        spec.extend(("!", "-o", shlex.quote(not_out_interface)))
    if extra_bits.strip():
        spec.append(extra_bits.strip())
    spec.extend(("-j", shlex.quote(jump)))
    if log_prefix:
        spec.extend(("--log-prefix", shlex.quote(log_prefix)))
    if log_level is not None:
        spec.extend(("--log-level", shlex.quote(str(log_level))))
    if to_destination:
        spec.extend(("--to-destination", shlex.quote(to_destination)))
    if to_source:
        spec.extend(("--to-source", shlex.quote(to_source)))
    if to_ports:
        spec.extend(("--to-ports", shlex.quote(to_ports)))

    ctx.changed = True
    yield IptablesRuleCommand(
        action=action,
        chain=chain,
        spec=tuple(spec),
        table=table,
        version=version,
        position=position if action == "-I" else None,
        wait=wait,
    )


# --- iptables.flush ---------------------------------------------------------------


@dataclass(frozen=True)
class IptablesFlushCommand(Command):
    """``iptables -t <table> -F [chain]``: flush rules from one chain or all.

    The descriptor [`iptables.flush`][reemote.modules.iptables.iptables.flush] yields. A ``chain`` of None omits the argument, flushing
      every chain of the table; chain policies and user-defined chains survive a flush
      (only ``-X``/``-P`` touch those). Chain and table are ``shlex``-quoted.

    Yielded by [`flush`][reemote.modules.iptables.iptables.flush] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``table``, ``version``, ``chain``, ``wait``.
    """

    table: str = "filter"
    version: int = 4
    chain: str | None = None
    wait: bool | int = False

    def shell(self) -> str:
        parts = [_binary(self.version), "-t", shlex.quote(self.table), "-F"]
        if self.chain is not None:
            parts.append(shlex.quote(self.chain))
        parts.extend(_wait_args(self.wait))
        return " ".join(parts)


async def flush(
    ctx: OpContext,
    chain: str | None = None,
    table: str = "filter",
    version: int = 4,
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Flush the rules of one chain, or of every chain in a table.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str | None, optional): The chain to flush; None flushes every chain
            of the table. Defaults to None.
        table (str, optional): The iptables table to flush. Defaults to 'filter'.
        version (int, optional): Whether to target iptables (4) or ip6tables (6).
            Defaults to 4.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; an integer waits that many seconds; False preserves
            iptables' fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables flush commands.

    Descriptor types yielded on changes: ``IptablesFlushCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Flush every chain of the nat table (omitting chain flushes the whole table)
        yield op(
            iptables.flush,
            name="Clear NAT rules",
            table="nat",
            sudo=True,
        )

        # Flush one chain only; policies and user chains survive
        yield op(
            iptables.flush,
            name="Reset forwarding rules",
            chain="FORWARD",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Descriptors are constructed in code order (``IptablesFlushCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the flush proposal): idempotent on the Rules
    # fact -- a chain (or table) that already holds no rules is a no-op,
    # so a flush never shows changed twice. Only rules are flushed:
    # chain policies survive (``iptables.policy`` manages those) and
    # user-defined chains survive (``iptables.chain`` deletes those).
    # Destructive on a live firewall: the example is compile-checked,
    # not executed against the shared demo hosts. The command needs
    # root: flag the request ``sudo=True``.
    _binary(version)
    _wait_args(wait)
    fact = IptablesRules if version == 4 else Ip6tablesRules
    rules = await ctx.facts.get(fact, table)
    scope = f"chain {chain}" if chain is not None else f"table {table}"
    relevant = [r for r in rules if chain is None or r.get("chain") == chain]
    if relevant:
        ctx.changed = True
        ctx.reason = f"iptables {scope} holds {len(relevant)} rule(s), will flush"
        yield IptablesFlushCommand(table=table, version=version, chain=chain, wait=wait)
    else:
        ctx.reason = f"iptables {scope} holds no rules"


# --- iptables.zero ----------------------------------------------------------------


@dataclass(frozen=True)
class IptablesZeroCommand(Command):
    """``iptables -t <table> -Z [chain]``: zero counters in one chain or all.

    The descriptor [`iptables.zero`][reemote.modules.iptables.iptables.zero] yields. A ``chain`` of None omits the argument, zeroing every
      chain of the table. Chain and table are ``shlex``-quoted.

    Yielded by [`zero`][reemote.modules.iptables.iptables.zero] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``table``, ``version``, ``chain``, ``wait``.
    """

    table: str = "filter"
    version: int = 4
    chain: str | None = None
    wait: bool | int = False

    def shell(self) -> str:
        parts = [_binary(self.version), "-t", shlex.quote(self.table), "-Z"]
        if self.chain is not None:
            parts.append(shlex.quote(self.chain))
        parts.extend(_wait_args(self.wait))
        return " ".join(parts)


async def zero(
    ctx: OpContext,
    chain: str | None = None,
    table: str = "filter",
    version: int = 4,
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Zero the packet and byte counters of one chain, or of a whole table.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str | None, optional): The chain whose counters to zero; None zeroes
            every chain of the table. Defaults to None.
        table (str, optional): The iptables table to zero. Defaults to 'filter'.
        version (int, optional): Whether to target iptables (4) or ip6tables (6).
            Defaults to 4.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; an integer waits that many seconds; False preserves
            iptables' fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The iptables zero command, always (the operation is stateless).

    Descriptor types yielded on changes: ``IptablesZeroCommand``.

    Examples:

        ```python
        from reemote import op, iptables

        # Zero the counters of one chain (stateless: always reported changed)
        yield op(
            iptables.zero,
            name="Reset INPUT counters",
            chain="INPUT",
            sudo=True,
        )

        # Omit chain to zero every chain of the table
        yield op(
            iptables.zero,
            name="Reset all filter counters",
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``IptablesZeroCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the zero_counters proposal), deliberately
    # STATELESS like selinux.restorecon: counters grow with every
    # packet, so any fact comparison is stale before the command runs
    # and "already zero" is never a stable state on a live firewall.
    # The audit workflow is: read IptablesRulesOrdered, then zero, then
    # read again. Zeroing does not change the rule set, so the
    # Persistence facts (which compare rules, not counters --
    # iptables-save without -c omits them) stay synced across a zero.
    # The command needs root: flag the request ``sudo=True``.
    _binary(version)
    _wait_args(wait)
    ctx.changed = True
    scope = f"chain {chain}" if chain is not None else f"table {table}"
    ctx.reason = f"iptables {scope} counters will be zeroed"
    yield IptablesZeroCommand(table=table, version=version, chain=chain, wait=wait)


# --- iptables.save ----------------------------------------------------------------


@dataclass(frozen=True)
class IptablesSaveCommand(Command):
    """``sh -c 'iptables-save > <path>'``: snapshot the live rules to a file.

    The descriptor [`iptables.save`][reemote.modules.iptables.iptables.save] yields. The ``>`` redirect is wrapped in ``sh -c`` so the
      whole write runs elevated under ``sudo sh -c '...'`` -- a bare ``sudo iptables-save > /etc/...`` would open the redirect
      as the login user (the DnfRepoCommand precedent). The path is ``shlex``-quoted
      inside the wrapper.

    Yielded by [`save`][reemote.modules.iptables.iptables.save] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``version``.
    """

    path: str
    version: int = 4

    def shell(self) -> str:
        inner = f"{_binary(self.version)}-save > {shlex.quote(self.path)}"
        return f"sh -c {shlex.quote(inner)}"


async def save(
    ctx: OpContext,
    path: str | None = None,
    version: int = 4,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Persist the live iptables rules to a snapshot file on the host.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str | None, optional): The host-side file to write; None picks ``/etc/iptables/rules.v4``
            (version 4) or ``/etc/iptables/rules.v6`` (version 6), the iptables-persistent locations.
            Defaults to None.
        version (int, optional): Whether to save iptables (4) or ip6tables (6)
            rules. Defaults to 4.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables-save commands.

    Descriptor types yielded on changes: ``IptablesSaveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Snapshot the live rules to the iptables-persistent location
        # (sh -c 'iptables-save > /etc/iptables/rules.v4', skipped when already synced)
        yield op(
            iptables.save,
            name="Persist IPv4 rules",
            sudo=True,
        )

        # Save IPv6 rules to an explicit path
        yield op(
            iptables.save,
            name="Back up IPv6 rules",
            path="/root/rules.v6.bak",
            version=6,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Descriptors are constructed in code order (``IptablesSaveCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the save/persist proposal): idempotent on the
    # Persistence fact -- when the snapshot already reproduces the live
    # rules (comment lines ignored, the save header's timestamp changes
    # every run) the write is skipped. The path is HOST-side; reemote
    # transfers are IO-only, so uploading a snapshot from the controller
    # is files.put's job, not an option here. Distro auto-detection of
    # the persistence location (the Proposal's aside) is deliberately
    # dropped: the iptables-persistent default is explicit and a
    # deploy can pass any path. Writing under /etc needs root: flag the
    # request ``sudo=True`` (the descriptor wraps the redirect in
    # sh -c so the elevation covers the write). Reloading the snapshot
    # at boot is the distro's iptables-persistent/netfilter-persistent
    # service, not this operation's job.
    # Deliberately IN-PLACE, not spool-and-install: the payload is the
    # redirected output of iptables-save, generated on the host from
    # live kernel state -- not controller-computed file text, so there
    # is nothing to transform or upload (the mysql.dump /
    # postgresql.dump / gpg.export_key redirect-dump family). Capturing
    # the snapshot into a fact and spooling it back would also trip the
    # determinism guard: the save header's timestamp changes every run,
    # so the payload would differ between the two deploy phases.
    _binary(version)
    fact = IptablesPersistence if version == 4 else Ip6tablesPersistence
    path = fact.DEFAULT_PATH if path is None else path
    synced = await ctx.facts.get(fact, path)
    if not synced:
        ctx.changed = True
        ctx.reason = f"iptables rules drifted from {path}, will save"
        yield IptablesSaveCommand(path=path, version=version)
    else:
        ctx.reason = f"iptables rules already match {path}"


# --- iptables.restore ---------------------------------------------------------------


@dataclass(frozen=True)
class IptablesRestoreCommand(Command):
    """``sh -c 'iptables-restore [-n] < <path>'``: load rules from a file.

    The descriptor [`iptables.restore`][reemote.modules.iptables.iptables.restore] yields. ``noflush`` adds ``-n`` (append the file's rules
      without flushing the existing ones). The ``<`` redirect is wrapped in ``sh -c`` so
      the read runs elevated under ``sudo sh -c '...'`` even for a root-only snapshot file. The path
      is ``shlex``-quoted inside the wrapper.

    Yielded by [`restore`][reemote.modules.iptables.iptables.restore] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``version``, ``noflush``, ``wait``.
    """

    path: str
    version: int = 4
    noflush: bool = False
    wait: bool | int = False

    def shell(self) -> str:
        parts = [f"{_binary(self.version)}-restore", *_wait_args(self.wait)]
        if self.noflush:
            parts.append("-n")
        inner = f"{' '.join(parts)} < {shlex.quote(self.path)}"
        return f"sh -c {shlex.quote(inner)}"


async def restore(
    ctx: OpContext,
    path: str,
    version: int = 4,
    noflush: bool = False,
    wait: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Atomically load iptables rules from a snapshot file on the host.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The host-side iptables-restore format file to load (upload it
            with [`files.put`][reemote.modules.files.files.put] first when it lives on the controller).
        version (int, optional): Whether to restore iptables (4) or ip6tables (6)
            rules. Defaults to 4.
        noflush (bool, optional): Whether to append the file's rules without
            flushing the existing ones (``iptables-restore -n``). Defaults to False.
        wait (bool | int, optional): Whether to wait for the xtables lock. True
            waits indefinitely; a non-negative integer waits that many seconds; False
            preserves iptables-restore's fail-fast default. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated iptables-restore commands.

    Descriptor types yielded on changes: ``IptablesRestoreCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Atomically load a snapshot (upload it to the host first with files.put)
        yield op(
            iptables.restore,
            name="Apply the reviewed snapshot",
            path="/etc/iptables/rules.v4",
            sudo=True,
        )

        # Append the file's rules without flushing the live ones, for IPv6
        yield op(
            iptables.restore,
            name="Add the extra IPv6 rules",
            path="/etc/iptables/rules.v6",
            version=6,
            noflush=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``fact``.
        Descriptors are constructed in code order (``IptablesRestoreCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the restore/bulk_rule proposal): the atomic
    # bulk-apply surface -- iptables-restore applies the whole file or
    # fails without partial state, which is why the hashability-blocked
    # bulk_rule(rules=[...]) proposal resolves to this operation plus a
    # files.put upload. Idempotent on the Persistence fact: when the
    # file already reproduces the live rules, restoring it changes
    # nothing and is skipped (sound for noflush too -- a merge of
    # already-present rules is a no-op). The path is HOST-side
    # (IO-only transfers: no controller path strings). Destructive on a
    # live firewall with noflush=False: the example is compile-checked,
    # not executed against the shared demo hosts. The command needs
    # root: flag the request ``sudo=True``.
    _binary(version)
    _wait_args(wait)
    fact = IptablesPersistence if version == 4 else Ip6tablesPersistence
    synced = await ctx.facts.get(fact, path)
    if not synced:
        ctx.changed = True
        ctx.reason = f"iptables rules drifted from {path}, will restore"
        yield IptablesRestoreCommand(path=path, version=version, noflush=noflush, wait=wait)
    else:
        ctx.reason = f"iptables rules already match {path}"


# --- iptables.ipset -----------------------------------------------------------------


@dataclass(frozen=True)
class IpsetCreateCommand(Command):
    """``ipset create <name> <type> -exist``: ensure one set exists.

    The descriptor [`iptables.ipset`][reemote.modules.iptables.iptables.ipset] yields for a missing set. The ``-exist`` flag makes a
      concurrent re-create a no-op rather than an error (the fact read may be stale).
      Set name and type are ``shlex``-quoted.

    Yielded by [`ipset`][reemote.modules.iptables.iptables.ipset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``set_name``, ``set_type``.
    """

    set_name: str
    set_type: str = "hash:ip"

    def shell(self) -> str:
        return f"ipset create {shlex.quote(self.set_name)} {shlex.quote(self.set_type)} -exist"


@dataclass(frozen=True)
class IpsetDestroyCommand(Command):
    """``ipset destroy <name>``: delete one set.

    The descriptor [`iptables.ipset`][reemote.modules.iptables.iptables.ipset] yields for ``present=False`` with no entries. A set still referenced
      by a rule cannot be destroyed; the kernel rejects it and the apply fails with
      ``CommandError``.

    Yielded by [`ipset`][reemote.modules.iptables.iptables.ipset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``set_name``.
    """

    set_name: str

    def shell(self) -> str:
        return f"ipset destroy {shlex.quote(self.set_name)}"


@dataclass(frozen=True)
class IpsetEntryCommand(Command):
    """``ipset add|del <name> <entry>``: one membership change.

    The descriptor [`iptables.ipset`][reemote.modules.iptables.iptables.ipset] yields per differing entry. Adds carry ``-exist`` so a stale
      fact read cannot turn a re-add into an error; deletes carry no tolerance flag (the
      operation only yields them for entries the fact saw). Set name and entry are
      ``shlex``-quoted.

    Yielded by [`ipset`][reemote.modules.iptables.iptables.ipset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``set_name``, ``entry``, ``present``.
    """

    set_name: str
    entry: str
    present: bool = True

    def shell(self) -> str:
        if self.present:
            return f"ipset add {shlex.quote(self.set_name)} {shlex.quote(self.entry)} -exist"
        return f"ipset del {shlex.quote(self.set_name)} {shlex.quote(self.entry)}"


async def ipset(
    ctx: OpContext,
    set_name: str,
    set_type: str = "hash:ip",
    entries: tuple[str, ...] = (),
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage an ipset container and its members.

    Args:
        ctx (OpContext): Execution context for the operation.
        set_name (str): The name of the set to manage.
        set_type (str, optional): The set type used when creating it (``hash:ip``,
            ``hash:net``, ``hash:ip,port``, ...). An existing set of a different type raises ``ValueError``
            rather than silently recreating it. Defaults to 'hash:ip'.
        entries (tuple[str, ...], optional): The member entries to add (``present=True``) or
            remove (``present=False``); with ``present=False`` and no entries the whole set is destroyed.
            Membership is additive -- entries not listed are left alone. Defaults to ().
        present (bool, optional): Whether the set (and the listed entries) should
            exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated ipset commands.

    Descriptor types yielded on changes: ``IpsetCreateCommand``, ``IpsetEntryCommand``, ``IpsetDestroyCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, iptables

        # Create a set and add members (membership is additive)
        yield op(
            iptables.ipset,
            name="Create the blacklist",
            set_name="blacklist",
            set_type="hash:ip",
            entries=("203.0.113.7", "198.51.100.23"),
            sudo=True,
        )

        # Remove entries; the set itself survives
        yield op(
            iptables.ipset,
            name="Unblock an address",
            set_name="blacklist",
            entries=("203.0.113.7",),
            present=False,
            sudo=True,
        )

        # Destroy the whole set (present=False with no entries); fails while a
        # rule still references it -- remove the referencing iptables.rule first
        yield op(
            iptables.ipset,
            name="Remove the blacklist",
            set_name="blacklist",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`IpSets`][reemote.modules.iptables.iptables.IpSets].
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``IpsetCreateCommand`` then ``IpsetEntryCommand`` then ``IpsetDestroyCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # A reemote original (the ipset proposal -- there is no other ipset
    # support): idempotent on the IpSets fact. present=True creates a
    # missing set with the requested type and adds the missing entries
    # (sorted, so plan and apply report identically); an existing set
    # of a different type raises ValueError -- recreating it would
    # silently drop members and break referencing rules. present=False
    # removes the listed entries (the set survives) or destroys the
    # whole set when no entries are given. The parameter is ``set_name``
    # because ``op()`` consumes ``name`` as the plan-label
    # meta-parameter. Adds ride ``-exist`` so a stale fact read cannot
    # turn a re-add into an apply error. The
    # commands need root: flag the request ``sudo=True``.
    sets = await ctx.facts.get(IpSets)
    reasons: list[str] = []

    if not present:
        if entries:
            members = set(sets.get(set_name, {}).get("members", []))
            removing = sorted(set(entries) & members)
            if removing:
                ctx.changed = True
                reasons.append(f"ipset {set_name} entries will be removed: {', '.join(removing)}")
                for entry in removing:
                    yield IpsetEntryCommand(set_name=set_name, entry=entry, present=False)
            else:
                reasons.append(f"ipset {set_name} holds none of the listed entries")
        elif set_name in sets:
            ctx.changed = True
            reasons.append(f"ipset {set_name} will be destroyed")
            yield IpsetDestroyCommand(set_name=set_name)
        else:
            reasons.append(f"ipset {set_name} does not exist")
        ctx.reason = "; ".join(reasons)
        return

    if set_name not in sets:
        ctx.changed = True
        reasons.append(f"ipset {set_name} will be created ({set_type})")
        yield IpsetCreateCommand(set_name=set_name, set_type=set_type)
        members = set()
    else:
        current = sets[set_name]
        if current["type"] != set_type:
            raise ValueError(
                f"ipset {set_name} exists with type {current['type']!r}, "
                f"not {set_type!r}; destroy it first to change its type"
            )
        reasons.append(f"ipset {set_name} exists")
        members = set(current["members"])

    adding = sorted(set(entries) - members)
    if adding:
        ctx.changed = True
        reasons.append(f"ipset {set_name} entries will be added: {', '.join(adding)}")
        for entry in adding:
            yield IpsetEntryCommand(set_name=set_name, entry=entry, present=True)
    elif entries:
        reasons.append(f"ipset {set_name} entries already present")

    ctx.reason = "; ".join(reasons)


__all__ = [
    "Ip6tablesChains",
    "Ip6tablesPersistence",
    "Ip6tablesRules",
    "Ip6tablesRulesOrdered",
    "Ip6tablesTables",
    "Ip6tablesVersion",
    "IpSet",
    "IpSets",
    "IpsetCreateCommand",
    "IpsetDestroyCommand",
    "IpsetEntryCommand",
    "IptablesChainCommand",
    "IptablesChains",
    "IptablesFlushCommand",
    "IptablesModules",
    "IptablesOrderedRule",
    "IptablesPersistence",
    "IptablesPolicyCommand",
    "IptablesRestoreCommand",
    "IptablesRule",
    "IptablesRuleCommand",
    "IptablesRules",
    "IptablesRulesOrdered",
    "IptablesSaveCommand",
    "IptablesTables",
    "IptablesVersion",
    "IptablesVersionInfo",
    "IptablesZeroCommand",
    "chain",
    "flush",
    "ipset",
    "policy",
    "restore",
    "rule",
    "save",
    "zero",
]