# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``firewalld`` module: facts and operations in one source.
#
# Fact side: ``FirewalldStatus`` (running flag and daemon version),
# ``FirewalldDefaultZone`` (the zone unbound connections land in),
# ``FirewalldZones`` (every zone's complete configuration -- target,
# interfaces, sources, services, ports, protocols, masquerade, intra-zone
# forwarding, forward-ports, source-ports, icmp-blocks,
# icmp-block-inversion and rich rules -- with a ``permanent`` argument
# selecting the runtime or
# the on-disk configuration), ``FirewalldServices`` (the permanent
# service definitions and their port/protocol bundles),
# ``FirewalldIpSets`` (the ipset containers, their options and entries,
# runtime or permanent) and ``FirewalldPolicies`` (the ingress/egress
# zone-pair policies newer daemons support; an older daemon reads {}).
# Three private probes back operations whose public facts would read
# too much: ``_FirewalldLockdown`` and ``_FirewalldPanicMode`` (the
# runtime-only switches) and ``_FirewalldServiceDefinition`` (the
# permanent-only ``service`` operation's single-definition read).
#
# Privilege note: ``firewall-cmd`` queries need root or a polkit authorization on most
# deployments. Every fact read is two-tier (the files.FileContents/mysql precedent): an
# in-shell probe (the bare command, then the passwordless ``sudo -n`` retry -- never
# prompts, creates no askpass file, safe under the across-host fan-out) whose failures
# are classified, not masked, and an elevated re-read through the privilege layer when
# the probe was denied. The elevated tier uses the host's own escalation tool
# (``Host.privilege_method``: an explicit inventory ``privilege.method``, else a sudo ->
# doas -> su probe), so a target shipping no sudo still converges; a host with no usable
# tool at all reads the fact as the empty state an unseeded host answers rather than
# aborting the run (). The contract: full data for a root login, a NOPASSWD sudoers rule
# or an elevation-configured host; a stopped daemon and a genuinely empty listing are
# real state, never elevation triggers; a missing ``firewall-cmd`` raises
# ``CommandNotFoundError``; and a refusal at the elevated tier propagates
# (``PrivilegeError``/``CommandError``) rather than silently reading empty. The
# operations below flag their commands ``sudo=True`` at the ``op()`` call site; their
# fact reads ride the same two tiers, so idempotence reporting works on a password-sudo
# fleet.
#
# Operation side: firewalld keeps TWO configurations -- runtime (live,
# lost on reload/reboot) and permanent (on disk, applied by reload).
# The developer chose the dual-apply model: every zone-membership
# operation defaults ``permanent=True`` and manages BOTH scopes, each
# idempotent through the ``FirewalldZones`` fact's ``permanent``
# argument; ``permanent=False`` opts into runtime-only (ephemeral)
# changes. The permanent scope is yielded first so a failed runtime
# command still leaves the change persisted. Three concepts are
# permanent-only by firewall-cmd's own design and say so in their
# docstrings: zone existence (``--new-zone``/``--delete-zone`` accept
# only ``--permanent``), service definitions (``--new-service``) and
# ipset existence (``--new-ipset``); their runtime copies appear after
# ``firewalld.reload``. ``default_zone`` is inherently both scopes
# (``--set-default-zone`` applies immediately and persists).
# ``lockdown`` and ``panic`` are runtime-only switches (the permanent
# lockdown setting lives in firewalld.conf's Lockdown= key, a
# ``files.edit`` recipe). ``reload`` is the stateless utility applying
# permanent to runtime (``--reload``), dropping state
# (``--complete-reload``) or saving runtime to permanent
# (``--runtime-to-permanent``).
#
# Zone-membership operations skip a scope whose fact shows no such
# zone, with an explicit reason, rather than yielding a command that
# would certainly fail: create the zone with ``firewalld.zone`` first
# (and ``firewalld.reload`` to materialize it at runtime). A denied
# fact read no longer degrades to "zone not found" no-ops -- the
# elevated re-read answers it with real state (the privilege note
# above).
#
# Deliberately absent (decided with the developer): a ``config``
# operation bundling default_zone/lockdown -- the standalone
# ``default_zone`` and ``lockdown`` operations cover it, and
# firewalld.conf edits are a ``files.edit`` recipe; direct-rule
# management (the deprecated ``--direct`` interface) -- rich rules
# cover the same ground without the iptables-syntax escape hatch;
# ipset *option* mutation on an existing set -- options apply at
# creation only, changing them needs a destroy/recreate that would
# drop members and break referencing rules; helper (custom ipset
# type) management -- stock kernels ship the hash:* types the ipset
# operation defaults to.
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


_DENIED = _ReadDenied()

# Error-signature fragments (checked against the lowercased combined
# stdout/stderr of a failed probe) distinguishing a refused read from
# legitimate empty state -- an empty listing is real state, so plain
# emptiness never marks a denial. ``not authorized`` and ``authorization
# failed`` are polkit's two refusal wordings (``firewall-cmd`` on a
# RedHat-family host answers the latter, ``Authorization failed.\n    Make
# sure polkit agent is running...``, and a non-privileged login exits
# non-zero with nothing but that text); ``a password is required`` is
# sudo -n's.
_DENIAL_MARKERS = (
    "permission denied",
    "operation not permitted",
    "must be root",
    "need to be root",
    "need root",
    "a password is required",
    "not authorized",
    "authorization failed",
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
    """Wrap a root-read command with the passwordless ``sudo -n`` retry.

    The cheap probe tier (the iptables precedent, failure-masking removed): try the
      command as the login user, retry through ``sudo -n``, and let the nonzero exit and its
      stderr reach ``_root_read`` for classification -- only the ``firewall-cmd`` shells below
      additionally gate legitimate nonzero answers in (``_failure_gate``). A host with no ``sudo``
      at all fails this tier with exit 127, which ``_root_read`` reads as a denial so the
      elevated tier can pick the host's own tool.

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
    """Run the probe tier and classify its outcome.

    A zero exit is the answer whatever it prints (a stopped daemon's wrappers gate
      their own nonzero answers to 0). On a nonzero exit: a missing binary raises
      ``CommandNotFoundError`` (the swallowed 127 this replaces), ``not running`` is real state read as the
      (empty) stdout, a denial marker returns the ``_DENIED`` sentinel so the caller
      re-reads elevated, and anything else keeps the old ``|| true`` tolerance -- the answer
      plus stderr on a zero-exiting wrapper. A host shipping no ``sudo`` makes the retry
      tier itself fail with 127; that is a missing *escalation tool*, not a missing
      target binary, so it also reads as ``_DENIED`` and the elevated re-read picks the
      host's own tool.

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
        if "not running" in combined:
            # A stopped daemon answers every login the same way; it is
            # state, not a refusal, and never elevates.
            return result.stdout or ""
        if target != combined or any(marker in combined for marker in _DENIAL_MARKERS):
            return _DENIED
    return result.stdout or ""


def _seam_denied(host: Host, privileged: bool) -> bool:
    """Whether the simulated host should answer the denial sentinel.

    SimulatedHost's ``firewall_reads_denied`` field models a login that can read neither the firewall
      state nor through passwordless ``sudo -n``; it is honored only on the unprivileged
      tier, so the elevated re-read falls back to the seam state and proceeds offline.

    Args:
        host (Host): The ``host`` parameter.
        privileged (bool): The ``privileged`` parameter.
    """
    return not privileged and bool(getattr(host, "firewall_reads_denied", False))


def _permanent_flag(permanent: bool) -> str:
    """The ``--permanent`` infix (with trailing space) or the empty string.

    Args:
        permanent (bool): The ``permanent`` parameter.
    """
    return "--permanent " if permanent else ""


# The gate's denial branch: one case pattern per marker (the strings
# contain no shell metacharacters beyond the wildcards added here).
_DENIED_CASE = "|".join(f'*"{marker}"*' for marker in _DENIAL_MARKERS)


def _failure_gate(capture: str) -> str:
    """The POSIX-sh fragment classifying one failed ``firewall-cmd`` call.

    ``firewall-cmd`` exits nonzero for several legitimate answers -- a stopped daemon (``--state``,
      exit 1) and a negative query (``--query-...``, exit 1) -- as well as for refusals, so a
      wrapper cannot treat every nonzero exit as an elevation trigger. The gate re-runs
      ``capture`` capturing combined output, echoes it to stderr where ``_root_read`` can see it,
      and exits: 127 for a missing binary, 0 for a stopped daemon or any other
      unclassifiable failure (the old ``|| true`` tolerance -- e.g. a pre-0.9 daemon's
      unknown ``--get-policies``), 1 for a denial marker so the ``sudo -n`` retry and the elevated
      re-read fire. Every case branch exits, so the gate doubles as the failure
      terminator of its wrapper.

    Args:
        capture (str): The ``capture`` parameter.
    """
    return (
        f'err=$({capture} 2>&1); echo "$err" >&2; '
        'el=$(printf "%s" "$err" | tr "A-Z" "a-z"); '
        'case "$el" in '
        '*"command not found"*|*": not found"*) exit 127;; '
        '*"not running"*) exit 0;; '
        f'{_DENIED_CASE}) exit 1;; '
        '*) exit 0;; '
        'esac'
    )


# --- Definition display text (issue #116) --------------------------------------
#
# ``firewall-cmd`` never prints a ``short:``/``description:`` line for any
# object (measured on firewalld 1.3.4 and 2.4.3, in both the runtime and the
# permanent scope), so a record's display text cannot come from the CLI.
# ``--set-short``/``--set-description`` do persist it -- into the object's
# definition XML, a custom file in ``/etc/firewalld`` shadowing the built-in
# of the same name in ``/usr/lib/firewalld``. Every fact read therefore
# appends those two values to each block by grepping the shadowing XML in the
# SAME shell round-trip as the ``firewall-cmd`` read (still shell-only, no
# D-Bus): the world-readable definition files ride the existing privileged
# probe tier, and the indented ``short:``/``description:`` lines parse into
# the records that already carry the fields. Without it both ``service`` and
# ``zone`` compare a desired text against a CLI-sourced ``""`` and re-issue
# their ``--set-*`` commands forever.

#: The five predefined XML entities firewalld escapes into display text.
#: ``&amp;`` is reversed LAST so it never un-escapes an ``&lt;`` and friends
#: that an earlier replacement could not have formed.
_XML_ENTITIES = (
    ("&lt;", "<"),
    ("&gt;", ">"),
    ("&quot;", '"'),
    ("&apos;", "'"),
    ("&amp;", "&"),
)


def _xml_unescape(text: str) -> str:
    """Reverse the predefined XML entities in a definition's display text.

    firewalld stores ``--set-short``/``--set-description`` XML-escaped in the definition file, so the raw
      ``sed`` grab is not what the operation compares a plain desired string against;
      unescaping keeps both the record and the comparison faithful to what was written.

    Args:
        text (str): The ``text`` parameter.
    """
    for entity, char in _XML_ENTITIES:
        text = text.replace(entity, char)
    return text


def _definition_text_emit(kind: str, var: str) -> str:
    """POSIX-sh echoing one definition's XML display text.

    ``kind`` is the firewalld subdirectory (``services``/``zones``) and ``var`` the bare shell
      variable holding the object name (``s`` in the service loop, ``z`` in the zone
      loop). ``f`` points at the ``/etc/firewalld`` shadow of the ``/usr/lib/firewalld`` built-in; when neither
      file exists the fragment is a no-op (the record keeps the CLI's ``""``). The two
      ``sed`` grabs echo the ``<short>``/``<description>`` element bodies as indented
      ``short:``/``description:`` lines the record parsers already read -- single-line elements,
      exactly as firewalld writes them (its own ``--set-*`` refuses a newline).

    Args:
        kind (str): The ``kind`` parameter.
        var (str): The ``var`` parameter.
    """
    return (
        f'f=/etc/firewalld/{kind}/"${var}.xml"; '
        f'[ -f "$f" ] || f=/usr/lib/firewalld/{kind}/"${var}.xml"; '
        'if [ -f "$f" ]; then '
        """v=$(sed -n 's:.*<short>\\(.*\\)</short>.*:\\1:p' "$f"); """
        'echo "  short: $v"; '
        """v=$(sed -n 's:.*<description>\\(.*\\)</description>.*:\\1:p' "$f"); """
        'echo "  description: $v"; '
        "fi"
    )


def _zones_composite_command(permanent: bool | str = False) -> str:
    """The shell gathering every zone block AND its definition-XML text.

    ``--list-all-zones`` gives the blocks -- the ``(active)`` marker, target and member lists -- but
      never the display text, so the same round-trip loops ``--get-zones`` and appends each
      zone's XML ``<short>``/``<description>`` as a ``ztext: <name>`` block the parse overlays onto the matching
      record. The WHOLE composite is the privileged read (the ``_info_listing_command`` pattern): the
      listing failure rides ``_failure_gate`` so a stopped daemon reads ``{}`` and a denial
      escalates the tier, and a running daemon always answers ``--get-zones`` so the text loop
      needs no gate of its own. ``permanent`` selects the configuration scope; a string is
      used verbatim as the option infix (the ``"<permanent>"`` documentation template).

    Args:
        permanent (bool | str, optional): The ``permanent`` parameter. Defaults to False.
    """
    flag = permanent if isinstance(permanent, str) else _permanent_flag(permanent)
    list_command = f"firewall-cmd {flag}--list-all-zones"
    gate = _failure_gate(list_command)
    names_command = f"firewall-cmd {flag}--get-zones"
    text = _definition_text_emit("zones", "z")
    inner = (
        f'out=$({list_command} 2>&1) || {{ {gate}; }}; echo "$out"; '
        f'for z in $({names_command} 2>/dev/null); do echo "ztext: $z"; {text}; done'
    )
    return f"sh -c {shlex.quote(inner)}"


def _status_command() -> str:
    """The shell gathering the daemon state and version in one round-trip.

    The ``state:``/``version:`` markers keep the two payloads apart (the one-stdout
      multi-command pitfall) and print before any gating, so a stopped daemon still
      reports its version; a nonzero ``--state`` exit then rides ``_failure_gate``.

    Args:
    """
    gate = _failure_gate("firewall-cmd --state")
    inner = (
        "state=$(firewall-cmd --state); rc=$?; "
        "version=$(firewall-cmd --version); "
        'echo "state: $state"; echo "version: $version"; '
        "if [ $rc -ne 0 ]; then "
        f"{gate}; fi; exit 0"
    )
    return f"sh -c {shlex.quote(inner)}"


def _query_command(option: str) -> str:
    """The shell querying one yes/no runtime switch.

    ``--query-...`` exits 1 for a legitimate ``no``, so the answer is captured and only a
      nonzero exit rides ``_failure_gate``: the ``no`` and not-running cases exit 0 (the parse
      reads False from the gated output), a denial exits 1 to escalate the tier and a
      missing binary exits 127.

    Args:
        option (str): The ``option`` parameter.
    """
    gate = _failure_gate(f"firewall-cmd {option}")
    inner = f'out=$(firewall-cmd {option} 2>&1) || {{ {gate}; }}; echo "$out"'
    return f"sh -c {shlex.quote(inner)}"


def _info_listing_command(
    list_option: str,
    info_option: str,
    marker: str,
    permanent: bool | str = False,
    text_kind: str | None = None,
) -> str:
    """The shell enumerating definitions and printing each one's info block.

    ``firewall-cmd`` has no whole-table detail verb for services, ipsets or policies, so one
      POSIX-sh loop lists the names (``--get-...``) and prints a ``<marker>: <name>`` separator plus the
      per-name ``--info-...`` block for each. The WHOLE loop is the privileged read: the probe
      and the elevated re-read wrap the ``sh -c`` composite, not the inner commands. A
      failed listing rides ``_failure_gate`` -- a stopped daemon or an older daemon that does not
      know the list option (policies before firewalld 0.9) exits 0 with no names printed
      and reads {}, a denial escalates the tier. Per-name info failures stay tolerated
      (``|| true``): they cannot happen when the listing itself was permitted. ``permanent``
      selects the configuration scope; a string is used verbatim as the option infix
      (the ``"<permanent>"`` documentation template). ``text_kind`` is the definition subdirectory
      whose XML display text the loop appends after each info block; ``None`` (the
      ipset/policy listing) leaves the block as the CLI prints it.

    Args:
        list_option (str): The ``list_option`` parameter.
        info_option (str): The ``info_option`` parameter.
        marker (str): The ``marker`` parameter.
        permanent (bool | str, optional): The ``permanent`` parameter. Defaults to False.
        text_kind (str | None, optional): The ``text_kind`` parameter. Defaults to None.
    """
    flag = permanent if isinstance(permanent, str) else _permanent_flag(permanent)
    list_command = f"firewall-cmd {flag}{list_option}"
    gate = _failure_gate(list_command)
    text = f"{_definition_text_emit(text_kind, 's')}; " if text_kind else ""
    inner = (
        f"names=$({list_command}) || {{ {gate}; }}; "
        f'for s in $names; do echo "{marker}: $s"; '
        f'firewall-cmd {flag}{info_option} "$s" || true; {text}done'
    )
    return f"sh -c {shlex.quote(inner)}"


def _service_definition_command(service: str) -> str:
    """The shell printing one permanent service definition's info block.

    The single-definition sibling of ``_info_listing_command``'s loop: one ``--info-service`` call instead of
      the whole table. ``--info-service`` exits 101 for an absent definition (``Error: INVALID_SERVICE: <name>``) -- a
      legitimate answer, not a refusal -- so the capture rides ``_failure_gate`` exactly like
      ``_query_command``: the absent service and a stopped daemon exit 0 with nothing on stdout
      (the parse reads None), a denial exits 1 to escalate the tier, and a missing
      binary exits 127.

    Args:
        service (str): The ``service`` parameter.
    """
    query = f"firewall-cmd --permanent --info-service={shlex.quote(service)}"
    gate = _failure_gate(query)
    inner = (
        f'out=$({query} 2>&1) || {{ {gate}; }}; echo "$out"; '
        f's={shlex.quote(service)}; {_definition_text_emit("services", "s")}'
    )
    return f"sh -c {shlex.quote(inner)}"


def _info_blocks(output: Iterable[str], marker: str) -> dict[str, list[str]]:
    """Split an info listing into name -> stripped detail lines. Pure.

    A ``<marker>: <name>`` line opens a block; the indented lines that follow belong to it. The
      unindented name echo ``--info-...`` prints as its first output line is skipped (the
      marker already carries the name).

    Args:
        output (Iterable[str]): The ``output`` parameter.
        marker (str): The ``marker`` parameter.
    """
    prefix = f"{marker}: "
    blocks: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in output:
        if line.startswith(prefix):
            current = []
            blocks[line[len(prefix) :].strip()] = current
        elif current is not None and line.startswith((" ", "\t")):
            current.append(line.strip())
    return blocks


def _keyed_fields(lines: Iterable[str]) -> dict[str, list[str]]:
    """Parse ``key: value`` detail lines into key -> value tokens. Pure.

    Values split on whitespace (firewall-cmd prints lists space-separated); a line
      without a colon is ignored, except that ``rule`` lines following the ``rich rules:`` key
      collect whole into that key's list -- rich rules are one indented line each and
      may carry colons of their own.

    Args:
        lines (Iterable[str]): The ``lines`` parameter.
    """
    fields: dict[str, list[str]] = {}
    key: str | None = None
    for line in lines:
        if line.startswith("rule ") and key == "rich rules":
            fields.setdefault("rich rules", []).append(line)
            continue
        if line.startswith("port=") and key == "forward-ports":
            # Forwarding entries may follow the heading on separate lines;
            # their colons separate rule components, not detail-field names.
            fields.setdefault("forward-ports", []).append(line)
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        key = name.strip()
        fields[key] = value.split()
    return fields


def _yes(tokens: list[str]) -> bool:
    """firewall-cmd prints booleans as ``yes``/``no``; absent reads False.

    Args:
        tokens (list[str]): The ``tokens`` parameter.
    """
    return tokens[:1] == ["yes"]


def _copy_record(record: dict) -> dict:
    """Copy one fact entry including its nested lists and dicts.

    The seam returns copies so callers never mutate simulated state; every entry field
      is a scalar, a list of strings or a flat dict of strings, one level deep.

    Args:
        record (dict): The ``record`` parameter.
    """
    return {
        key: list(value)
        if isinstance(value, list)
        else dict(value)
        if isinstance(value, dict)
        else value
        for key, value in record.items()
    }


# The zone-membership kinds the generic descriptor manages, mapped to
# the FirewalldZone field each compares against. ``interface`` is the
# one special case at render time: present uses --change-interface
# (rebinding an interface already bound elsewhere) instead of
# --add-interface (which errors on a bound interface).
_ZONE_MEMBER_FIELDS = {
    "service": "services",
    "port": "ports",
    "interface": "interfaces",
    "source": "sources",
    "protocol": "protocols",
    "icmp-block": "icmp_blocks",
    "rich-rule": "rich_rules",
    "forward-port": "forward_ports",
}

# A port opening: a single port or a range, over one of firewalld's
# four transport protocols. Static validation -- it never depends on
# fact state, so planning the change is independent of how (or
# whether) the facts read.
_PORT_RE = re.compile(r"^\d+(-\d+)?/(tcp|udp|sctp|dccp)$")

# The zone targets firewall-cmd accepts for --set-target.
_ZONE_TARGETS = ("default", "ACCEPT", "DROP", "REJECT")


# --- Facts -------------------------------------------------------------------


class FirewalldStatusInfo(TypedDict):
    """``FirewalldStatusInfo`` response fields.

    Returned by [`FirewalldStatus`][reemote.modules.firewalld.firewalld.FirewalldStatus].

    Attributes:
        running (bool): Whether the daemon answered ``running`` to ``firewall-cmd --state``; False for a
            stopped daemon. A missing ``firewall-cmd`` raises ``CommandNotFoundError``.
        version (str): The daemon release string (e.g. ``2.1.1``), ``""`` when
            ``firewall-cmd --version`` printed nothing.

    Note: Implementation details
        The single record [`FirewalldStatus`][reemote.modules.firewalld.firewalld.FirewalldStatus] returns. Both fields are always present; a stopped
          daemon is real state (``running`` False), while a missing binary raises -- the
          module header's privilege contract.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The single record ``FirewalldStatus`` returns. Both fields are
    # always present; a stopped daemon is real state (``running``
    # False), while a missing binary raises -- the module header's
    # privilege contract.

    running: bool
    version: str


class FirewalldStatus:
    """Whether the firewalld daemon is running, and its version.

    **Commands:**

    ```bash
    sh -c 'state=$(firewall-cmd --state); rc=$?; version=$(firewall-cmd --version); echo "state: $state"; echo "version: $version"; if [ $rc -ne 0 ]; then err=$(firewall-cmd --state 2>&1); echo "$err" >&2; el=$(printf "%s" "$err" | tr "A-Z" "a-z"); case "$el" in *"command not found"*|*": not found"*) exit 127;; *"not running"*) exit 0;; *"permission denied"*|*"operation not permitted"*|*"must be root"*|*"need to be root"*|*"need root"*|*"a password is required"*|*"not authorized"*|*"authorization failed"*) exit 1;; *) exit 0;; esac; fi; exit 0'
    ```

    **Returns:**

    ::: reemote.modules.firewalld.firewalld.FirewalldStatusInfo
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
        Firewalld's capability fields (IPv4/IPv6/IPSet/bridge support) are D-Bus
          properties with no firewall-cmd equivalent and are deliberately dropped -- the
          version string is what capability gating needs. ``--state`` prints ``running`` or
          ``not running`` and exits 1 for the stopped daemon -- real state, gated in-shell so it
          never elevates; a denied read rides the passwordless ``sudo -n`` retry and then
          the elevated re-read (the module header's privilege note), and a missing
          ``firewall-cmd`` raises ``CommandNotFoundError``.
        SimulatedHost seam note: the ``firewalld_status`` field stores the whole record; an
          unseeded host reads {"running": False, "version": ""}. The ``firewall_reads_denied`` field makes
          the unprivileged tier answer the denial sentinel; the elevated re-read then
          returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the DaemonStatus/status proposal): one shell
    # round-trip gathers both answers behind ``state:``/``version:``
    # markers so the parse never confuses the two payloads (the
    # one-stdout multi-command pitfall). The proposal's capability
    # fields (IPv4/IPv6/IPSet/bridge support) are D-Bus properties with
    # no firewall-cmd equivalent and are deliberately dropped -- the
    # version string is what capability gating needs. ``--state``
    # prints ``running`` or ``not running`` and exits 1 for the
    # stopped daemon -- real state, gated in-shell so it never
    # elevates; a denied read rides the passwordless ``sudo -n``
    # retry and then the elevated re-read (the module header's
    # privilege note), and a missing ``firewall-cmd`` raises
    # ``CommandNotFoundError``.
    #
    # SimulatedHost seam note: the ``firewalld_status`` field stores the
    # whole record; an unseeded host reads {"running": False,
    # "version": ""}. The ``firewall_reads_denied`` field makes the
    # unprivileged tier answer the denial sentinel; the elevated
    # re-read then returns to the seam for the answer.

    #: Shell gathering both answers over SSH, behind echo markers: a
    #: stopped daemon exits 0 through the in-shell failure gate, a
    #: nonzero denial exit rides the ``sudo -n`` retry tier (a denied
    #: login re-reads elevated).
    COMMAND = _status_command()

    @classmethod
    def parse(cls, output: Iterable[str]) -> FirewalldStatusInfo:
        """Parse the marked state/version lines into the record. Pure.

        """
        running = False
        version = ""
        for line in output:
            if line.startswith("state: "):
                running = line[len("state: ") :].strip() == "running"
            elif line.startswith("version: "):
                version = line[len("version: ") :].strip()
        return FirewalldStatusInfo(running=running, version=version)

    @classmethod
    async def process(cls, host: Host) -> FirewalldStatusInfo:
        status = await cls._read(host, privileged=False)
        if status is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            status = await cls._read(host, privileged=True)
            if status is _DENIED:
                # The host offers no escalation tool at all, so the state is
                # unobservable rather than refused: the same empty record an
                # unseeded host reads, and a sentinel no caller ever sees.
                return cls.parse([])
        return status

    @classmethod
    async def _read(
        cls, host: Host, *, privileged: bool
    ) -> FirewalldStatusInfo | _ReadDenied:
        state = getattr(host, "firewalld_status", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return dict(state)  # type: ignore[return-value]
        # Real transport: the probe gathers directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(cls.COMMAND)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, cls.COMMAND)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class FirewalldDefaultZone:
    """The zone connections and interfaces without an explicit binding land in.

    **Commands:**

    ```bash
    firewall-cmd --get-default-zone || sudo -n firewall-cmd --get-default-zone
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
        A read denied to the login user and by passwordless ``sudo -n`` re-reads elevated
          (the module header's privilege note). The default zone is a single global
          setting, identical at runtime and in the permanent configuration, so the fact
          takes no permanent argument.
        SimulatedHost seam note: the ``firewalld_default_zone`` field stores the zone name; an unseeded
          host reads "". The ``firewall_reads_denied`` field makes the unprivileged tier answer the denial
          sentinel; the elevated re-read then returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the DefaultZone proposal): the first
    # non-empty line of --get-default-zone, stripped; a stopped daemon
    # prints its refusal to stderr and reads "" (the empty default,
    # not None -- the scalar-fact convention, and real state: the
    # refusal text carries no denial marker, so a stopped daemon
    # never elevates). A read denied to the login user and by
    # passwordless ``sudo -n`` re-reads elevated (the module header's
    # privilege note). The default zone is a single global setting,
    # identical at runtime and in the permanent configuration, so the
    # fact takes no permanent argument.
    #
    # SimulatedHost seam note: the ``firewalld_default_zone`` field
    # stores the zone name; an unseeded host reads "". The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell gathering the default zone over SSH: the bare read plus
    #: the passwordless ``sudo -n`` retry tier (a denial re-reads
    #: elevated).
    COMMAND = (
        "firewall-cmd --get-default-zone "
        "|| sudo -n firewall-cmd --get-default-zone"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Keep the first non-empty line, stripped. Pure and total.

        """
        for line in output:
            if line.strip():
                return line.strip()
        return ""

    @classmethod
    async def process(cls, host: Host) -> str:
        zone = await cls._read(host, privileged=False)
        if zone is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            zone = await cls._read(host, privileged=True)
            if zone is _DENIED:
                # No escalation tool at all: the zone is unobservable rather
                # than refused, and reads as the empty default an unseeded
                # host answers.
                return cls.parse([])
        return zone

    @classmethod
    async def _read(cls, host: Host, *, privileged: bool) -> str | _ReadDenied:
        state = getattr(host, "firewalld_default_zone", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return str(state)
        # Real transport: the probe reads directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        command = "firewall-cmd --get-default-zone"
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


class FirewalldZone(TypedDict):
    """``FirewalldZone`` response fields.

    Returned by [`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones].

    Attributes:
        active (bool): Whether the runtime listing marked the zone ``(active)`` (it has
            interfaces or sources bound); always False in a permanent listing, which
            carries no activity marker.
        target (str): The zone's default verdict (``default``, ``ACCEPT``, ``DROP`` or
            ``REJECT``); ``default`` when unset.
        short (str): The zone's short display name (from its definition XML, which
            the CLI listing never prints), ``""`` when unset.
        description (str): The zone's description text (from its definition XML),
            ``""`` when unset.
        icmp_block_inversion (bool): Whether the icmp-blocks list is inverted (block
            everything *except* the listed types).
        interfaces (list[str]): The interfaces bound to the zone.
        sources (list[str]): The source addresses/CIDRs/MACs/ipset references bound
            to the zone.
        services (list[str]): The service names enabled in the zone.
        ports (list[str]): The port openings (``80/tcp``, ``5000-5100/udp``).
        protocols (list[str]): The protocols allowed outright (``ah``, ``esp``,
            ...).
        forward (bool): Whether intra-zone forwarding is enabled.
        masquerade (bool): Whether source NAT (masquerading) is enabled.
        forward_ports (list[str]): The port-forwarding rules (``port=80:proto=tcp:toport=8080:toaddr=10.0.0.5``).
        source_ports (list[str]): The source-port openings.
        icmp_blocks (list[str]): The blocked ICMP type names.
        rich_rules (list[str]): The rich-language rule strings, one per entry,
            exactly as firewall-cmd prints them.

    Note: Implementation details
        One zone's complete configuration ([`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones]' entry). Every field is always
          present with an empty default, so a bare zone (a fresh --new-zone) reads as a
          fully-shaped record. The ingress/egress priority keys newer daemons print are
          ignored -- they order policy evaluation, not zone membership, and no operation
          here manages them.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One zone's complete configuration (``FirewalldZones``' entry).
    # Every field is always present with an empty default, so a bare
    # zone (a fresh --new-zone) reads as a fully-shaped record. The
    # ingress/egress priority keys newer daemons print are ignored --
    # they order policy evaluation, not zone membership, and no
    # operation here manages them.

    active: bool
    target: str
    short: str
    description: str
    icmp_block_inversion: bool
    interfaces: list[str]
    sources: list[str]
    services: list[str]
    ports: list[str]
    protocols: list[str]
    forward: bool
    masquerade: bool
    forward_ports: list[str]
    source_ports: list[str]
    icmp_blocks: list[str]
    rich_rules: list[str]


def _zone_record(active: bool, fields: dict[str, list[str]]) -> FirewalldZone:
    """Build one zone entry from parsed detail fields. Pure.

    Args:
        active (bool): The ``active`` parameter.
        fields (dict[str, list[str]]): The ``fields`` parameter.
    """
    return FirewalldZone(
        active=active,
        target=" ".join(fields.get("target", [])) or "default",
        short="",
        description="",
        icmp_block_inversion=_yes(fields.get("icmp-block-inversion", [])),
        interfaces=list(fields.get("interfaces", [])),
        sources=list(fields.get("sources", [])),
        services=list(fields.get("services", [])),
        ports=list(fields.get("ports", [])),
        protocols=list(fields.get("protocols", [])),
        forward=_yes(fields.get("forward", [])),
        masquerade=_yes(fields.get("masquerade", [])),
        forward_ports=list(fields.get("forward-ports", [])),
        source_ports=list(fields.get("source-ports", [])),
        icmp_blocks=list(fields.get("icmp-blocks", [])),
        rich_rules=list(fields.get("rich rules", [])),
    )


class FirewalldZones:
    """Every firewalld zone and its complete configuration.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `permanent` | `bool` | Read or query the permanent configuration (`--permanent`) instead of the runtime configuration. | `False` |

    **Commands:**

    ```bash
    sh -c 'out=$(firewall-cmd <permanent>--list-all-zones 2>&1) || { err=$(firewall-cmd <permanent>--list-all-zones 2>&1); echo "$err" >&2; el=$(printf "%s" "$err" | tr "A-Z" "a-z"); case "$el" in *"command not found"*|*": not found"*) exit 127;; *"not running"*) exit 0;; *"permission denied"*|*"operation not permitted"*|*"must be root"*|*"need to be root"*|*"need root"*|*"a password is required"*|*"not authorized"*|*"authorization failed"*) exit 1;; *) exit 0;; esac; }; echo "$out"; for z in $(firewall-cmd <permanent>--get-zones 2>/dev/null); do echo "ztext: $z"; f=/etc/firewalld/zones/"$z.xml"; [ -f "$f" ] || f=/usr/lib/firewalld/zones/"$z.xml"; if [ -f "$f" ]; then v=$(sed -n '"'"'s:.*<short>\\(.*\\)</short>.*:\\1:p'"'"' "$f"); echo "  short: $v"; v=$(sed -n '"'"'s:.*<description>\\(.*\\)</description>.*:\\1:p'"'"' "$f"); echo "  description: $v"; fi; done'
    ```

    **Returns:**

    ``dict[str, FirewalldZone]``

    ::: reemote.modules.firewalld.firewalld.FirewalldZone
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
        The ``permanent`` argument selects the configuration: False (the default) reads the
        live runtime state, True reads the on-disk permanent state a reload would apply.
        ``<permanent>`` in the command template is ``--permanent`` or empty. Rich rules
        collect whole (one indented ``rule ...`` line each) into the ``rich_rules`` list.
        SimulatedHost seam note: the ``firewalld_zones`` field stores the runtime name ->
        record map and ``firewalld_permanent_zones`` the permanent one; an unseeded scope
        reads {}. The ``firewall_reads_denied`` field makes the unprivileged tier answer
        the denial sentinel; the elevated re-read then returns to the seam for the answer.
        The whole composite is the privileged probe tier.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Zones proposal): --list-all-zones prints
    # one block per zone -- an unindented name line (the runtime
    # listing appends ``(active)`` to zones with bound interfaces or
    # sources) followed by indented ``key: value`` detail lines. The
    # ``permanent`` argument selects the configuration: False (the
    # default) reads the live runtime state, True reads the on-disk
    # permanent state a reload would apply -- the dual-configuration
    # diffing the proposal asks for. ``<permanent>`` in the command
    # template is ``--permanent `` or empty. Rich rules collect whole
    # (one indented ``rule ...`` line each) into the rich_rules list;
    # the separate RichRules fact proposal is this field.
    #
    # SimulatedHost seam note: the ``firewalld_zones`` field stores the
    # runtime name -> record map and ``firewalld_permanent_zones`` the
    # permanent one; an unseeded scope reads {}. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template gathering every zone block AND its definition-XML
    #: display text over SSH (``<permanent>`` is ``--permanent `` or
    #: empty): one composite ``sh -c`` that lists the zones, then loops
    #: ``--get-zones`` appending each zone's ``ztext: <name>`` XML text
    #: (issue #116). The whole composite is the privileged probe tier.
    COMMAND = _zones_composite_command("<permanent>")

    @classmethod
    def command(cls, permanent: bool = False) -> str:
        """The two-tier probe shell for one configuration scope.

        """
        return _root_read_shell(_zones_composite_command(permanent))

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, FirewalldZone]:
        """Parse ``--list-all-zones`` blocks, overlaying ``ztext:`` text.

        The unindented name lines open a block (a runtime listing tags active zones with
          ``(active)``), the indented lines feed its fields; the composite's trailing ``ztext: <name>``
          sections carry each zone's XML ``short``/``description``, which the CLI never prints, and
          are overlaid onto the matching record.
        """
        blocks: list[tuple[str, bool, list[str]]] = []
        text_blocks: dict[str, list[str]] = {}
        text_current: list[str] | None = None
        for line in output:
            if not line.strip():
                continue
            if line.startswith("ztext: "):
                text_current = []
                text_blocks[line[len("ztext: ") :].strip()] = text_current
            elif line.startswith((" ", "\t")):
                if text_current is not None:
                    text_current.append(line.strip())
                elif blocks:
                    blocks[-1][2].append(line.strip())
            else:
                text_current = None
                parts = line.split()
                active = len(parts) > 1 and parts[1] == "(active)"
                blocks.append((parts[0], active, []))
        records = {
            name: _zone_record(active, _keyed_fields(lines))
            for name, active, lines in blocks
        }
        for name, lines in text_blocks.items():
            record = records.get(name)
            if record is not None:
                fields = _keyed_fields(lines)
                record["short"] = _xml_unescape(" ".join(fields.get("short", [])))
                record["description"] = _xml_unescape(
                    " ".join(fields.get("description", []))
                )
        return records

    @classmethod
    async def process(
        cls, host: Host, permanent: bool = False
    ) -> dict[str, FirewalldZone]:
        zones = await cls._read(host, permanent, privileged=False)
        if zones is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            zones = await cls._read(host, permanent, privileged=True)
            if zones is _DENIED:
                # No escalation tool at all: the zone table is unobservable
                # rather than refused, and reads as the empty map an
                # unseeded host answers.
                return cls.parse([])
        return zones

    @classmethod
    async def _read(
        cls, host: Host, permanent: bool, *, privileged: bool
    ) -> dict[str, FirewalldZone] | _ReadDenied:
        seam = "firewalld_permanent_zones" if permanent else "firewalld_zones"
        state = getattr(host, seam, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member lists; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return {
                name: _copy_record(record)  # type: ignore[misc]
                for name, record in state.items()
            }
        # Real transport: the probe reads directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        command = _zones_composite_command(permanent)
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


class FirewalldService(TypedDict):
    """``FirewalldService`` response fields.

    Returned by [`FirewalldServices`][reemote.modules.firewalld.firewalld.FirewalldServices].

    Attributes:
        short (str): The service's short display name (e.g. ``WWW (HTTP)``, from its
            definition XML, which ``--info-service`` never prints), ``""`` when unset.
        description (str): The service's description text (from its definition XML),
            ``""`` when unset.
        ports (list[str]): The destination port openings the service bundles
            (``80/tcp``).
        source_ports (list[str]): The source port openings the service bundles.
        protocols (list[str]): The protocols the service allows outright.
        modules (list[str]): The netfilter connection-tracking helper modules the
            service loads (e.g. ``nf_conntrack_ftp``).
        destination (dict[str, str]): The destination address limits keyed by family
            (``{"ipv4": "192.168.1.0/24", "ipv6": "::1"}``), ``{}`` when the service is not destination-limited.

    Note: Implementation details
        One service definition ([`FirewalldServices`][reemote.modules.firewalld.firewalld.FirewalldServices]' entry). Service definitions exist only in the
          permanent configuration -- firewall-cmd loads them from
          /usr/lib/firewalld/services and /etc/firewalld/services at startup -- so the
          record carries no runtime/permanent distinction.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One service definition (``FirewalldServices``' entry). Service
    # definitions exist only in the permanent configuration --
    # firewall-cmd loads them from /usr/lib/firewalld/services and
    # /etc/firewalld/services at startup -- so the record carries no
    # runtime/permanent distinction.

    short: str
    description: str
    ports: list[str]
    source_ports: list[str]
    protocols: list[str]
    modules: list[str]
    destination: dict[str, str]


def _service_record(fields: dict[str, list[str]]) -> FirewalldService:
    """Build one service record from parsed ``key: value`` fields. Pure.

    The shared body of ``FirewalldServices.parse`` (per marker block) and the ``_FirewalldServiceDefinition`` probe (one info
      block). The display texts join their tokens back with single spaces; the
      destination tokens split on the FIRST colon so an IPv6 address (``ipv6:::1``) survives.

    Args:
        fields (dict[str, list[str]]): The ``fields`` parameter.
    """
    destination: dict[str, str] = {}
    for token in fields.get("destination", []):
        family, sep, address = token.partition(":")
        if sep:
            destination[family] = address
    return FirewalldService(
        short=_xml_unescape(" ".join(fields.get("short", []))),
        description=_xml_unescape(" ".join(fields.get("description", []))),
        ports=list(fields.get("ports", [])),
        source_ports=list(fields.get("source-ports", [])),
        protocols=list(fields.get("protocols", [])),
        modules=list(fields.get("modules", [])),
        destination=destination,
    )


class FirewalldServices:
    """Every firewalld service definition and the ports/protocols it bundles.

    **Commands:**

    ```bash
    sh -c 'names=$(firewall-cmd --permanent --get-services) || { err=$(firewall-cmd --permanent --get-services 2>&1); echo "$err" >&2; el=$(printf "%s" "$err" | tr "A-Z" "a-z"); case "$el" in *"command not found"*|*": not found"*) exit 127;; *"not running"*) exit 0;; *"permission denied"*|*"operation not permitted"*|*"must be root"*|*"need to be root"*|*"need root"*|*"a password is required"*|*"not authorized"*|*"authorization failed"*) exit 1;; *) exit 0;; esac; }; for s in $names; do echo "service: $s"; firewall-cmd --permanent --info-service "$s" || true; f=/etc/firewalld/services/"$s.xml"; [ -f "$f" ] || f=/usr/lib/firewalld/services/"$s.xml"; if [ -f "$f" ]; then v=$(sed -n '"'"'s:.*<short>\\(.*\\)</short>.*:\\1:p'"'"' "$f"); echo "  short: $v"; v=$(sed -n '"'"'s:.*<description>\\(.*\\)</description>.*:\\1:p'"'"' "$f"); echo "  description: $v"; fi; done'
    ```

    **Returns:**

    ``dict[str, FirewalldService]``

    ::: reemote.modules.firewalld.firewalld.FirewalldService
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
        Built-in and custom definitions appear alike; a custom definition in /etc
          shadows the built-in of the same name, which is exactly what --info-service
          reports. No permanent argument: definitions are permanent-only by design.
        SimulatedHost seam note: the ``firewalld_services`` field stores name -> record; an unseeded
          host reads {}. The ``firewall_reads_denied`` field makes the unprivileged tier answer the denial
          sentinel; the elevated re-read then returns to the seam for the answer. :
          Shell enumerating the service definitions over SSH (one loop -- : the failure
          gate classifies a refused listing, a stopped or : missing daemon and an
          ordinary failure alike; the whole loop is : the privileged read, probed with
          the passwordless ``sudo -n`` : retry and re-read elevated on a denial).

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Services proposal): one shell loop lists
    # the permanent service names and prints each one's --info-service
    # block behind a ``service: <name>`` marker (firewall-cmd has no
    # whole-table detail verb). Built-in and custom definitions appear
    # alike; a custom definition in /etc shadows the built-in of the
    # same name, which is exactly what --info-service reports. No
    # permanent argument: definitions are permanent-only by design.
    #
    # SimulatedHost seam note: the ``firewalld_services`` field stores
    # name -> record; an unseeded host reads {}. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell enumerating the service definitions over SSH (one loop --
    #: the failure gate classifies a refused listing, a stopped or
    #: missing daemon and an ordinary failure alike; the whole loop is
    #: the privileged read, probed with the passwordless ``sudo -n``
    #: retry and re-read elevated on a denial).
    COMMAND = _info_listing_command(
        "--get-services",
        "--info-service",
        "service",
        permanent=True,
        text_kind="services",
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, FirewalldService]:
        """Parse the marker-separated info blocks into records. Pure.

        """
        return {
            name: _service_record(_keyed_fields(lines))
            for name, lines in _info_blocks(output, "service").items()
        }

    @classmethod
    async def process(cls, host: Host) -> dict[str, FirewalldService]:
        services = await cls._read(host, privileged=False)
        if services is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            services = await cls._read(host, privileged=True)
            if services is _DENIED:
                # No escalation tool at all: the definitions are
                # unobservable rather than refused, and read as the empty
                # map an unseeded host answers.
                return cls.parse([])
        return services

    @classmethod
    async def _read(
        cls, host: Host, *, privileged: bool
    ) -> dict[str, FirewalldService] | _ReadDenied:
        state = getattr(host, "firewalld_services", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member lists; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return {
                name: _copy_record(record)  # type: ignore[misc]
                for name, record in state.items()
            }
        # Real transport: the probe runs the whole loop directly or
        # through passwordless sudo -n; a denial surfaces the sentinel
        # for the elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(cls.COMMAND)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, cls.COMMAND)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class _FirewalldServiceDefinition:
    """One permanent firewalld service definition (private probe).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | Name of the firewalld service definition to read. | <em>required</em> |

    Backs the ``service`` operation's idempotence; not part of the public fact surface.
      The table fact stays available for audits, but reading it costs one ``firewall-cmd``
      round-trip per definition -- a modern daemon ships 200+ of them, so the loop runs
      to ~50s per read on a four-core host and an operation that only needs to know
      about *its* service should not pay for all the others.

    **Returns:**

    ``FirewalldService`` | None

    ::: reemote.modules.firewalld.firewalld.FirewalldService
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    # SimulatedHost seam note: the probe reads the SAME
    # ``firewalld_services`` field as the table fact (copy-on-read,
    # ``firewall_reads_denied`` honored on the unprivileged tier), so
    # the seam-seeded operation tests are unchanged; a name absent from
    # the seam reads None.

    @classmethod
    def command(cls, service: str) -> str:
        """The shell querying one definition over SSH.

        Probed with the passwordless ``sudo -n`` retry and re-read elevated on a denial, like
          every other root read here.
        """
        return _service_definition_command(service)

    @classmethod
    def parse(cls, output: Iterable[str], service: str) -> FirewalldService | None:
        """Parse one info block, or None for an absent definition. Pure.

        ``--info-service`` prints the (unindented) name first, then the indented ``key: value`` lines; the
          wrapper gates an absent service to an empty answer, and the name check keeps stray
          output for the wrong definition from parsing as one.
        """
        lines = [line for line in output if line.strip()]
        if not lines or lines[0].strip() != service:
            return None
        fields = _keyed_fields(
            line.strip() for line in lines[1:] if line.startswith((" ", "\t"))
        )
        return _service_record(fields)

    @classmethod
    async def process(cls, host: Host, service: str) -> FirewalldService | None:
        found = await cls._read(host, service, privileged=False)
        if found is _DENIED:
            # Denied as the login user and by passwordless sudo -n:
            # re-read elevated. The run-as user and any password come
            # from the inventory privilege data, never from the probe.
            found = await cls._read(host, service, privileged=True)
            if found is _DENIED:
                # No escalation tool at all: the definition is
                # unobservable rather than refused, and reads as the
                # None an unseeded host answers for a missing name.
                return None
        return found

    @classmethod
    async def _read(
        cls, host: Host, service: str, *, privileged: bool
    ) -> FirewalldService | None | _ReadDenied:
        state = getattr(host, "firewalld_services", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory record, copying it
            # including its member lists; the denial sentinel is
            # answered only on the unprivileged tier, so the elevated
            # re-read falls back to this state (the elevation succeeds
            # offline).
            if _seam_denied(host, privileged):
                return _DENIED
            record = state.get(service)
            return _copy_record(record) if record is not None else None
        # Real transport: the probe queries directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        command = cls.command(service)
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, command)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines(), service)


class FirewalldIpSet(TypedDict):
    """``FirewalldIpSet`` response fields.

    Returned by [`FirewalldIpSets`][reemote.modules.firewalld.firewalld.FirewalldIpSets].

    Attributes:
        type (str): The ipset type (``hash:ip``, ``hash:net``, ``hash:ip,port``, ...), ``""`` when
            the info block carried none.
        options (dict[str, str]): The set options keyed by name (``{"maxelem": "65536", "family": "inet"}``); the
            family (``inet``/``inet6``) is an option on modern daemons, ``{}`` when none
            are set.
        entries (list[str]): The member addresses/networks, exactly as firewall-cmd
            prints them.

    Note: Implementation details
        One ipset container ([`FirewalldIpSets`][reemote.modules.firewalld.firewalld.FirewalldIpSets]' entry). The separate ``family`` field
          lives in ``options`` on modern firewalld (it prints ``family=inet`` there); keeping it in
          the options map avoids a shape that differs across daemon versions.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One ipset container (``FirewalldIpSets``' entry). The proposal's
    # separate ``family`` field lives in ``options`` on modern
    # firewalld (it prints ``family=inet`` there); keeping it in the
    # options map avoids a shape that differs across daemon versions.

    type: str
    options: dict[str, str]
    entries: list[str]


class FirewalldIpSets:
    """Every firewalld ipset container, its options and its member entries.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `permanent` | `bool` | Read or query the permanent configuration (`--permanent`) instead of the runtime configuration. | `False` |

    **Commands:**

    ```bash
    sh -c 'names=$(firewall-cmd <permanent>--get-ipsets) || { err=$(firewall-cmd <permanent>--get-ipsets 2>&1); echo "$err" >&2; el=$(printf "%s" "$err" | tr "A-Z" "a-z"); case "$el" in *"command not found"*|*": not found"*) exit 127;; *"not running"*) exit 0;; *"permission denied"*|*"operation not permitted"*|*"must be root"*|*"need to be root"*|*"need root"*|*"a password is required"*|*"not authorized"*|*"authorization failed"*) exit 1;; *) exit 0;; esac; }; for s in $names; do echo "ipset: $s"; firewall-cmd <permanent>--info-ipset "$s" || true; done'
    ```

    **Returns:**

    ``dict[str, FirewalldIpSet]``

    ::: reemote.modules.firewalld.firewalld.FirewalldIpSet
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
        Critical for rules referencing ``ipset:<name>`` sources: the zone fact shows the
          reference, this fact shows what it resolves to. Distinct from iptables.IpSets,
          which reads the kernel's ipset tables directly: firewalld prefixes and manages
          its own containers.
        SimulatedHost seam note: the ``firewalld_ipsets`` field stores the runtime name -> record
          map and ``firewalld_permanent_ipsets`` the permanent one; an unseeded scope reads {}. The ``firewall_reads_denied``
          field makes the unprivileged tier answer the denial sentinel; the elevated
          re-read then returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Ipsets proposal): the same marker-loop
    # shape as FirewalldServices over --get-ipsets/--info-ipset, with
    # the ``permanent`` argument selecting the configuration (runtime
    # entries can differ from permanent ones -- entries added without
    # --permanent vanish on reload). Critical for rules referencing
    # ``ipset:<name>`` sources: the zone fact shows the reference, this
    # fact shows what it resolves to. Distinct from iptables.IpSets,
    # which reads the kernel's ipset tables directly: firewalld
    # prefixes and manages its own containers.
    #
    # SimulatedHost seam note: the ``firewalld_ipsets`` field stores the
    # runtime name -> record map and ``firewalld_permanent_ipsets`` the
    # permanent one; an unseeded scope reads {}. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template enumerating the ipset containers over SSH
    #: (``<permanent>`` is ``--permanent `` or empty): the whole loop is
    #: the privileged read, probed with the passwordless ``sudo -n``
    #: retry and re-read elevated on a denial; the in-shell failure
    #: gate answers a stopped daemon {} and a missing binary 127.
    COMMAND = _info_listing_command(
        "--get-ipsets", "--info-ipset", "ipset", "<permanent>"
    )

    @classmethod
    def command(cls, permanent: bool = False) -> str:
        """The shell for one configuration scope.

        """
        return _info_listing_command("--get-ipsets", "--info-ipset", "ipset", permanent)

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, FirewalldIpSet]:
        """Parse the marker-separated info blocks into records. Pure.

        """
        ipsets: dict[str, FirewalldIpSet] = {}
        for name, lines in _info_blocks(output, "ipset").items():
            fields = _keyed_fields(lines)
            options: dict[str, str] = {}
            for token in fields.get("options", []):
                key, sep, value = token.partition("=")
                if sep:
                    options[key] = value
            ipsets[name] = FirewalldIpSet(
                type=" ".join(fields.get("type", [])),
                options=options,
                entries=list(fields.get("entries", [])),
            )
        return ipsets

    @classmethod
    async def process(
        cls, host: Host, permanent: bool = False
    ) -> dict[str, FirewalldIpSet]:
        ipsets = await cls._read(host, permanent, privileged=False)
        if ipsets is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            ipsets = await cls._read(host, permanent, privileged=True)
            if ipsets is _DENIED:
                # No escalation tool at all: the containers are
                # unobservable rather than refused, and read as the empty
                # map an unseeded host answers.
                return cls.parse([])
        return ipsets

    @classmethod
    async def _read(
        cls, host: Host, permanent: bool, *, privileged: bool
    ) -> dict[str, FirewalldIpSet] | _ReadDenied:
        seam = "firewalld_permanent_ipsets" if permanent else "firewalld_ipsets"
        state = getattr(host, seam, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its options and entries; the
            # denial sentinel is answered only on the unprivileged tier,
            # so the elevated re-read falls back to this state (the
            # elevation succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return {
                name: _copy_record(record)  # type: ignore[misc]
                for name, record in state.items()
            }
        # Real transport: the probe runs the whole loop directly or
        # through passwordless sudo -n; a denial surfaces the sentinel
        # for the elevated re-read.
        command = cls.command(permanent)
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


class FirewalldPolicy(TypedDict):
    """``FirewalldPolicy`` response fields.

    Returned by [`FirewalldPolicies`][reemote.modules.firewalld.firewalld.FirewalldPolicies].

    Attributes:
        target (str): The policy's default verdict (``CONTINUE``, ``ACCEPT``, ``DROP`` or
            ``REJECT``); ``CONTINUE`` when unset.
        ingress_zones (list[str]): The zones traffic enters the policy from
            (``ANY``/``HOST`` are the special catch-alls).
        egress_zones (list[str]): The zones traffic leaves the policy toward.
        services (list[str]): The service names allowed by the policy.
        ports (list[str]): The port openings the policy allows.
        protocols (list[str]): The protocols the policy allows outright.
        forward_ports (list[str]): The policy's port-forwarding rules.
        masquerade (bool): Whether the policy masquerades matching traffic.
        rich_rules (list[str]): The policy's rich-language rule strings.

    Note: Implementation details
        One policy ([`FirewalldPolicies`][reemote.modules.firewalld.firewalld.FirewalldPolicies]' entry). Policies are the modern firewalld primitive for
          filtering traffic *between* zones (or from/to the host itself), increasingly
          replacing direct zone rules; the object model mirrors a zone's membership
          fields plus the ingress/egress zone pair that gives the policy its direction.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One policy (``FirewalldPolicies``' entry). Policies are the
    # modern firewalld primitive for filtering traffic *between* zones
    # (or from/to the host itself), increasingly replacing direct zone
    # rules; the object model mirrors a zone's membership fields plus
    # the ingress/egress zone pair that gives the policy its direction.

    target: str
    ingress_zones: list[str]
    egress_zones: list[str]
    services: list[str]
    ports: list[str]
    protocols: list[str]
    forward_ports: list[str]
    masquerade: bool
    rich_rules: list[str]


class FirewalldPolicies:
    """Every firewalld policy and its ingress/egress zone pairing.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `permanent` | `bool` | Read or query the permanent configuration (`--permanent`) instead of the runtime configuration. | `False` |

    **Commands:**

    ```bash
    sh -c 'names=$(firewall-cmd <permanent>--get-policies) || { err=$(firewall-cmd <permanent>--get-policies 2>&1); echo "$err" >&2; el=$(printf "%s" "$err" | tr "A-Z" "a-z"); case "$el" in *"command not found"*|*": not found"*) exit 127;; *"not running"*) exit 0;; *"permission denied"*|*"operation not permitted"*|*"must be root"*|*"need to be root"*|*"need root"*|*"a password is required"*|*"not authorized"*|*"authorization failed"*) exit 1;; *) exit 0;; esac; }; for s in $names; do echo "policy: $s"; firewall-cmd <permanent>--info-policy "$s" || true; done'
    ```

    **Returns:**

    ``dict[str, FirewalldPolicy]``

    ::: reemote.modules.firewalld.firewalld.FirewalldPolicy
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
        Version gating falls out of the failure gate for free: a daemon older than 0.9
          does not know --get-policies, the gate exits 0 on its unrecognized-option
          message, the name list stays empty and the fact reads {} -- no capability
          probe needed, and no elevation either (an unknown option is not a denial).
          Policy *management* operations are deliberately absent; the rich-rule and zone operations cover the common cases.
        SimulatedHost seam note: the ``firewalld_policies`` field stores the runtime name -> record
          map and ``firewalld_permanent_policies`` the permanent one; an unseeded scope reads {}. The ``firewall_reads_denied``
          field makes the unprivileged tier answer the denial sentinel; the elevated
          re-read then returns to the seam for the answer.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # A reemote original (the Policies proposal): the marker-loop shape
    # over --get-policies/--info-policy, with the ``permanent`` argument
    # selecting the configuration. Version gating falls out of the
    # failure gate for free: a daemon older than 0.9 does not know
    # --get-policies, the gate exits 0 on its unrecognized-option
    # message, the name list stays empty and the fact reads {} -- no
    # capability probe needed, and no elevation either (an unknown
    # option is not a denial).
    # Policy *management* operations are deliberately absent (the
    # proposal lists visibility only); the rich-rule and zone
    # operations cover the common cases.
    #
    # SimulatedHost seam note: the ``firewalld_policies`` field stores
    # the runtime name -> record map and ``firewalld_permanent_policies``
    # the permanent one; an unseeded scope reads {}. The
    # ``firewall_reads_denied`` field makes the unprivileged tier
    # answer the denial sentinel; the elevated re-read then returns to
    # the seam for the answer.

    #: Shell template enumerating the policies over SSH
    #: (``<permanent>`` is ``--permanent `` or empty): the whole loop is
    #: the privileged read, probed with the passwordless ``sudo -n``
    #: retry and re-read elevated on a denial; the in-shell failure
    #: gate answers a stopped daemon or an old daemon {} and a missing
    #: binary 127.
    COMMAND = _info_listing_command(
        "--get-policies", "--info-policy", "policy", "<permanent>"
    )

    @classmethod
    def command(cls, permanent: bool = False) -> str:
        """The shell for one configuration scope.

        """
        return _info_listing_command(
            "--get-policies", "--info-policy", "policy", permanent
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, FirewalldPolicy]:
        """Parse the marker-separated info blocks into records. Pure.

        """
        policies: dict[str, FirewalldPolicy] = {}
        for name, lines in _info_blocks(output, "policy").items():
            fields = _keyed_fields(lines)
            policies[name] = FirewalldPolicy(
                target=" ".join(fields.get("target", [])) or "CONTINUE",
                ingress_zones=list(fields.get("ingress-zones", [])),
                egress_zones=list(fields.get("egress-zones", [])),
                services=list(fields.get("services", [])),
                ports=list(fields.get("ports", [])),
                protocols=list(fields.get("protocols", [])),
                forward_ports=list(fields.get("forward-ports", [])),
                masquerade=_yes(fields.get("masquerade", [])),
                rich_rules=list(fields.get("rich rules", [])),
            )
        return policies

    @classmethod
    async def process(
        cls, host: Host, permanent: bool = False
    ) -> dict[str, FirewalldPolicy]:
        policies = await cls._read(host, permanent, privileged=False)
        if policies is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            policies = await cls._read(host, permanent, privileged=True)
            if policies is _DENIED:
                # No escalation tool at all: the policies are unobservable
                # rather than refused, and read as the empty map an
                # unseeded host answers.
                return cls.parse([])
        return policies

    @classmethod
    async def _read(
        cls, host: Host, permanent: bool, *, privileged: bool
    ) -> dict[str, FirewalldPolicy] | _ReadDenied:
        seam = "firewalld_permanent_policies" if permanent else "firewalld_policies"
        state = getattr(host, seam, None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member lists; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return {
                name: _copy_record(record)  # type: ignore[misc]
                for name, record in state.items()
            }
        # Real transport: the probe runs the whole loop directly or
        # through passwordless sudo -n; a denial surfaces the sentinel
        # for the elevated re-read.
        command = cls.command(permanent)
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


class _FirewalldLockdown:
    """Whether firewalld lockdown mode is enabled (private probe).

    Backs the ``lockdown`` operation's idempotence; not part of the public fact surface.

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    # --query-lockdown prints yes/no and exits 1 for the legitimate
    # ``no``; _query_command gates that answer in-shell (and the
    # stopped daemon's refusal) so only a denial nonzero-exits the
    # probe and a missing binary exits 127. Lockdown is a runtime
    # switch here; the boot-time setting is firewalld.conf's
    # Lockdown= key.

    #: Shell querying the lockdown state over SSH: the yes/no answer
    #: is gated in-shell, a denial nonzero-exits the ``sudo -n``
    #: retry tier (a denied login re-reads elevated).
    COMMAND = _query_command("--query-lockdown")

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """True only for an explicit ``yes`` line. Pure and total.

        """
        return any(line.strip() == "yes" for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        lockdown = await cls._read(host, privileged=False)
        if lockdown is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            lockdown = await cls._read(host, privileged=True)
            if lockdown is _DENIED:
                # No escalation tool at all: the switch is unobservable
                # rather than refused, and reads as the off an unseeded
                # host answers.
                return cls.parse([])
        return lockdown

    @classmethod
    async def _read(cls, host: Host, *, privileged: bool) -> bool | _ReadDenied:
        state = getattr(host, "firewalld_lockdown", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member lists; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return bool(state)
        # Real transport: the probe queries directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(cls.COMMAND)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, cls.COMMAND)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


class _FirewalldPanicMode:
    """Whether firewalld panic mode is enabled (private probe).

    Backs the ``panic`` operation's idempotence; not part of the public fact surface.

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    # --query-panic prints yes/no and exits 1 for the legitimate
    # ``no``; _query_command gates that answer in-shell (and the
    # stopped daemon's refusal) so only a denial nonzero-exits the
    # probe and a missing binary exits 127. Panic mode drops ALL
    # network traffic, including the SSH session a deploy rides -- the
    # operation's docstring warns accordingly.

    #: Shell querying the panic state over SSH: the yes/no answer is
    #: gated in-shell, a denial nonzero-exits the ``sudo -n`` retry
    #: tier (a denied login re-reads elevated).
    COMMAND = _query_command("--query-panic")

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """True only for an explicit ``yes`` line. Pure and total.

        """
        return any(line.strip() == "yes" for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        panic = await cls._read(host, privileged=False)
        if panic is _DENIED:
            # Denied as the login user and by passwordless sudo -n: re-read
            # elevated. The run-as user and any password come from the
            # inventory privilege data, never from the fact.
            panic = await cls._read(host, privileged=True)
            if panic is _DENIED:
                # No escalation tool at all: the switch is unobservable
                # rather than refused, and reads as the off an unseeded
                # host answers.
                return cls.parse([])
        return panic

    @classmethod
    async def _read(cls, host: Host, *, privileged: bool) -> bool | _ReadDenied:
        state = getattr(host, "firewalld_panic_mode", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly,
            # copying each record including its member lists; the denial
            # sentinel is answered only on the unprivileged tier, so the
            # elevated re-read falls back to this state (the elevation
            # succeeds offline).
            if _seam_denied(host, privileged):
                return _DENIED
            return bool(state)
        # Real transport: the probe queries directly or through
        # passwordless sudo -n; a denial surfaces the sentinel for the
        # elevated re-read.
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(cls.COMMAND)
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, cls.COMMAND)
            if stdout is _DENIED:
                return _DENIED
        return cls.parse(stdout.splitlines())


# --- Operations ----------------------------------------------------------------


# --- firewalld.zone --------------------------------------------------------------


@dataclass(frozen=True)
class FirewalldZoneCommand(Command):
    """``firewall-cmd --permanent --new-zone|--delete-zone``: zone existence.

    The descriptor [`firewalld.zone`][reemote.modules.firewalld.firewalld.zone] yields for existence changes. Zone creation and deletion
      are permanent-only by firewall-cmd's design (both verbs reject a runtime
      invocation); the runtime copy appears after ``--reload``. The zone name is
      ``shlex``-quoted.

    Yielded by [`zone`][reemote.modules.firewalld.firewalld.zone] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``present``.
    """

    zone: str
    present: bool = True

    def shell(self) -> str:
        action = "--new-zone" if self.present else "--delete-zone"
        return f"firewall-cmd --permanent {action}={shlex.quote(self.zone)}"


@dataclass(frozen=True)
class FirewalldZoneTargetCommand(Command):
    """``firewall-cmd [--permanent] --zone --set-target``: one zone's verdict.

    The descriptor [`firewalld.zone`][reemote.modules.firewalld.firewalld.zone] yields for target changes, once per configuration scope
      that differs. The zone name and the validated target word are ``shlex``-quoted.

    Yielded by [`zone`][reemote.modules.firewalld.firewalld.zone] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``target``, ``permanent``.
    """

    zone: str
    target: str
    permanent: bool = True

    def shell(self) -> str:
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} --set-target={shlex.quote(self.target)}"
        )


@dataclass(frozen=True)
class FirewalldZoneTextCommand(Command):
    """``firewall-cmd [--permanent] --zone --set-short|--set-description``.

    The descriptor [`firewalld.zone`][reemote.modules.firewalld.firewalld.zone] yields for display-text changes; ``kind`` selects ``short`` or
      ``description``. The zone name and the text are ``shlex``-quoted.

    Yielded by [`zone`][reemote.modules.firewalld.firewalld.zone] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``kind``, ``text``, ``permanent``.
    """

    zone: str
    kind: str
    text: str
    permanent: bool = True

    def shell(self) -> str:
        option = "--set-short" if self.kind == "short" else "--set-description"
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} {option}={shlex.quote(self.text)}"
        )


async def zone(
    ctx: OpContext,
    zone: str,
    present: bool = True,
    target: str | None = None,
    short: str | None = None,
    description: str | None = None,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, delete or update a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The name of the zone to manage.
        present (bool, optional): Whether the zone should exist. Defaults to True.
        target (str | None, optional): The zone's default verdict (``default``, ``ACCEPT``,
            ``DROP`` or ``REJECT``); None leaves the current target alone. Defaults to None.
        short (str | None, optional): The zone's short display name; None leaves it
            alone. Defaults to None.
        description (str | None, optional): The zone's description text; None leaves
            it alone. Defaults to None.
        permanent (bool, optional): Whether to manage the zone's properties in the
            permanent configuration. Existence and properties are both permanent-only --
            firewall-cmd has no runtime zone create/delete verb and rejects a runtime
            ``--set-target``/``--set-short``/``--set-description`` -- so ``permanent=False`` leaves the properties unmanaged (the
            runtime copy inherits them on the next [`firewalld.reload`][reemote.modules.firewalld.firewalld.reload]). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld zone commands.

    Descriptor types yielded on changes: ``FirewalldZoneCommand``, ``FirewalldZoneTargetCommand``, ``FirewalldZoneTextCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Create a custom zone with a DROP target (firewall-cmd needs root -> sudo=True);
        # the runtime copy appears only after a firewalld.reload
        yield op(
            firewalld.zone,
            name="Create the app zone",
            zone="app",
            target="DROP",
            sudo=True,
        )

        # Update the zone's display text; None properties are left alone
        yield op(
            firewalld.zone,
            name="Describe the app zone",
            zone="app",
            short="Application zone",
            description="Zone for the application listeners",
            sudo=True,
        )

        # Delete the zone (permanent-only; runtime lingers until reload)
        yield op(
            firewalld.zone,
            name="Remove the app zone",
            zone="app",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`FirewalldZones`][reemote.modules.firewalld.firewalld.FirewalldZones].
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``FirewalldZoneCommand`` then ``FirewalldZoneTargetCommand`` then ``FirewalldZoneTextCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # A reemote original (the zone proposal): idempotent on the
    # FirewalldZones fact in both scopes. Existence is permanent-only
    # (--new-zone/--delete-zone reject runtime invocations); a deleted
    # zone's runtime copy lingers until firewalld.reload, and a created
    # zone's runtime copy appears only after it -- the operation says
    # so in its reasons rather than yielding a runtime command that
    # would certainly fail. Properties (target/short/description) are
    # PERMANENT-ONLY too: --set-target/--set-short/--set-description all
    # reject a runtime invocation ("Option can be used only with
    # --permanent"), so they are managed in the permanent scope alone and
    # the runtime copy inherits them on the next firewalld.reload. A None
    # property is unmanaged, never reset. The target word is validated statically
    # (ValueError), independent of the fact read. Rules *inside* the
    # zone are the membership operations' job (port, zone_service,
    # ...), not this one's. The commands need root: flag the request
    # ``sudo=True``. ``**kwargs`` absorbs
    # any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    if target is not None and target not in _ZONE_TARGETS:
        raise ValueError(
            f"target must be one of {', '.join(_ZONE_TARGETS)} (got {target!r})"
        )
    perm_zones = await ctx.facts.get(FirewalldZones, permanent=True)
    reasons: list[str] = []

    if not present:
        if zone in perm_zones:
            ctx.changed = True
            reasons.append(f"zone {zone} will be deleted (permanent)")
            yield FirewalldZoneCommand(zone=zone, present=False)
        else:
            reasons.append(f"zone {zone} does not exist (permanent)")
        ctx.reason = "; ".join(reasons)
        return

    if zone not in perm_zones:
        ctx.changed = True
        reasons.append(f"zone {zone} will be created (permanent)")
        yield FirewalldZoneCommand(zone=zone, present=True)
    else:
        reasons.append(f"zone {zone} exists (permanent)")

    for kind, desired in (
        ("target", target),
        ("short", short),
        ("description", description),
    ):
        if desired is None:
            continue
        # target/short/description are permanent-only firewall-cmd options
        # (--set-target/--set-short/--set-description reject a runtime
        # invocation with "Option can be used only with --permanent"), so
        # like the existence verbs they are managed in the permanent scope
        # alone; the runtime copy inherits them on the next
        # firewalld.reload. permanent=False leaves them unmanaged rather
        # than yielding a runtime command that would certainly fail.
        if not permanent:
            reasons.append(f"zone {zone} {kind} is permanent-only (permanent=False skips it)")
            continue
        # A zone being created carries the defaults the create produces.
        perm_current = perm_zones.get(zone, {}).get(kind, "default" if kind == "target" else "")
        if perm_current != desired:
            ctx.changed = True
            reasons.append(f"zone {zone} {kind} will be set to {desired} (permanent)")
            if kind == "target":
                yield FirewalldZoneTargetCommand(zone=zone, target=desired, permanent=True)
            else:
                yield FirewalldZoneTextCommand(
                    zone=zone, kind=kind, text=desired, permanent=True
                )
        else:
            reasons.append(f"zone {zone} {kind} already {desired} (permanent)")

    ctx.reason = "; ".join(reasons)


# --- firewalld zone membership (zone_service/port/interface/source/...) -----------


@dataclass(frozen=True)
class FirewalldZoneEntryCommand(Command):
    """``firewall-cmd [--permanent] --zone --add-<kind>|--remove-<kind>``.

    The one descriptor the zone-membership operations share (``zone_service``, ``port``,
      ``interface``, ``source``, ``rich_rule``, ``protocol``, ``icmp_block``, ``forward_port``): ``kind`` is the firewall-cmd
      option noun (``service``, ``port``, ``interface``, ``source``, ``rich-rule``, ``protocol``, ``icmp-block``,
      ``forward-port``) and ``present`` toggles add vs remove. ``interface`` is the one render special
      case: present uses ``--change-interface`` (which rebinds an interface already bound to another
      zone) instead of ``--add-interface`` (which errors on a bound interface). Zone and value are
      ``shlex``-quoted -- rich rules carry spaces and quotes of their own and survive as
      one argument.

    Yielded by ``_manage_zone_member`` when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``kind``, ``value``, ``present``, ``permanent``.
    """

    zone: str
    kind: str
    value: str
    present: bool = True
    permanent: bool = True

    def shell(self) -> str:
        if self.present and self.kind == "interface":
            option = f"--change-interface={shlex.quote(self.value)}"
        else:
            verb = "add" if self.present else "remove"
            option = f"--{verb}-{self.kind}={shlex.quote(self.value)}"
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} {option}"
        )


async def _zone_scopes(
    ctx: OpContext, permanent: bool
) -> list[tuple[bool, dict[str, FirewalldZone]]]:
    """The managed configuration scopes, permanent first.

    permanent=True manages both scopes (the permanent change is yielded first so a
      failed runtime command still leaves it persisted); permanent=False is
      runtime-only. The scope list is a pure function of the parameter, so both phases
      read the same facts in the same order.

    Args:
        ctx (OpContext): Execution context for the operation.
        permanent (bool): The ``permanent`` parameter.
    """
    scopes: list[tuple[bool, dict[str, FirewalldZone]]] = []
    if permanent:
        scopes.append((True, await ctx.facts.get(FirewalldZones, permanent=True)))
    scopes.append((False, await ctx.facts.get(FirewalldZones)))
    return scopes


async def _manage_zone_member(
    ctx: OpContext,
    zone: str,
    kind: str,
    value: str,
    present: bool,
    permanent: bool,
    label: str,
    reasons: list[str],
) -> AsyncGenerator[FirewalldZoneEntryCommand]:
    """Yield the membership changes one value needs, per scope.

    A scope whose fact shows no such zone is skipped with an explicit reason (the
      module header's contract): create the zone with [`firewalld.zone`][reemote.modules.firewalld.firewalld.zone] first, and reload to
      materialize it at runtime. The caller sets ``ctx.changed`` per yielded descriptor and
      joins the reasons.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The ``zone`` parameter.
        kind (str): The ``kind`` parameter.
        value (str): The ``value`` parameter.
        present (bool): The ``present`` parameter.
        permanent (bool): The ``permanent`` parameter.
        label (str): The ``label`` parameter.
        reasons (list[str]): The ``reasons`` parameter.

    **Commands yielded:**

    Descriptor types yielded on changes: ``FirewalldZoneEntryCommand``.
    """
    field = _ZONE_MEMBER_FIELDS[kind]
    for perm, zones in await _zone_scopes(ctx, permanent):
        scope = "permanent" if perm else "runtime"
        record = zones.get(zone)
        if record is None:
            reasons.append(f"zone {zone} not found in {scope} configuration")
            continue
        members = record[field]  # type: ignore[literal-required]
        if present and value not in members:
            reasons.append(f"{label} {value} will be added to zone {zone} ({scope})")
            yield FirewalldZoneEntryCommand(
                zone=zone, kind=kind, value=value, present=True, permanent=perm
            )
        elif not present and value in members:
            reasons.append(f"{label} {value} will be removed from zone {zone} ({scope})")
            yield FirewalldZoneEntryCommand(
                zone=zone, kind=kind, value=value, present=False, permanent=perm
            )
        elif present:
            reasons.append(f"{label} {value} already in zone {zone} ({scope})")
        else:
            reasons.append(f"{label} {value} not in zone {zone} ({scope})")


async def zone_service(
    ctx: OpContext,
    zone: str,
    service: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable a service in a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the service in.
        service (str): The service name (``http``, ``ssh``, a custom definition from
            [`firewalld.service`][reemote.modules.firewalld.firewalld.service], ...).
        present (bool, optional): Whether the service should be enabled in the zone.
            Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld zone service commands.

    Examples:

        ```python
        from reemote import op, firewalld

        # Enable the http service in the public zone (both scopes,
        # -> firewall-cmd --permanent --zone=public --add-service=http, then
        # the runtime equivalent)
        yield op(
            firewalld.zone_service,
            name="Serve HTTP in the public zone",
            zone="public",
            service="http",
            sudo=True,
        )

        # Disable it again
        yield op(
            firewalld.zone_service,
            name="Stop serving HTTP",
            zone="public",
            service="http",
            present=False,
            sudo=True,
        )

        # Ephemeral runtime-only change -- gone on the next reload
        yield op(
            firewalld.zone_service,
            name="Open SSH just for now",
            zone="public",
            service="ssh",
            permanent=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the Proposal's service-in-zone semantics;
    # the Discussion's definition management is the separate
    # ``service`` operation): idempotent on the FirewalldZones fact's
    # services list, dual-apply per scope. Attaching a service by name
    # instead of raw port rules is the firewalld idiom -- the ports it
    # opens travel with the definition. The commands need root: flag
    # the request ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "service", service, present, permanent, "service", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def port(
    ctx: OpContext,
    zone: str,
    port: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Open or close a port (or port range) in a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the port in.
        port (str): The port opening, ``<port>/<protocol>`` or ``<start>-<end>/<protocol>`` (``8080/tcp``, ``5000-5100/udp``); the
            protocol is tcp, udp, sctp or dccp.
        present (bool, optional): Whether the port should be open. Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld port commands.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, firewalld

        # Open a single port (port ranges are equally valid: 5000-5100/udp)
        yield op(
            firewalld.port,
            name="Open the app port",
            zone="public",
            port="8080/tcp",
            sudo=True,
        )

        # Close it again
        yield op(
            firewalld.port,
            name="Close the app port",
            zone="public",
            port="8080/tcp",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the port proposal): idempotent on the
    # FirewalldZones fact's ports list, dual-apply per scope. The
    # port/protocol shape and the 65535 upper bound are validated
    # statically (ValueError) before any fact read, so a malformed
    # opening fails in prepare, not at apply. The commands need root:
    # flag the request ``sudo=True``.
    if not _PORT_RE.match(port) or any(
        int(number) > 65535 for number in port.split("/")[0].split("-")
    ):
        raise ValueError(
            f"port must be <port>[-<port>]/<tcp|udp|sctp|dccp> "
            f"with numbers up to 65535 (got {port!r})"
        )
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "port", port, present, permanent, "port", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def interface(
    ctx: OpContext,
    zone: str,
    interface: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Bind or unbind a network interface to/from a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to bind the interface to.
        interface (str): The interface name (``eth0``, ``enp3s0``, ...).
        present (bool, optional): Whether the interface should be bound to the zone.
            Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld interface commands.

    Examples:

        ```python
        from reemote import op, firewalld

        # Bind an interface to the zone -- present=True renders
        # --change-interface, so an interface already bound to another
        # zone is rebound rather than rejected
        yield op(
            firewalld.interface,
            name="Bind eth0 to the internal zone",
            zone="internal",
            interface="eth0",
            sudo=True,
        )

        # Unbind it from the zone
        yield op(
            firewalld.interface,
            name="Release eth0",
            zone="internal",
            interface="eth0",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the interface proposal): idempotent on the
    # FirewalldZones fact's interfaces list, dual-apply per scope.
    # present=True renders --change-interface, not --add-interface:
    # change rebinds an interface already bound to another zone (an
    # interface belongs to exactly one zone), while add would error --
    # the NetworkManager nuance the proposal flags is firewalld's own
    # to reconcile. present=False removes the binding only from the
    # named zone. The commands need root: flag the request
    # ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "interface", interface, present, permanent, "interface", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def source(
    ctx: OpContext,
    zone: str,
    source: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Bind or unbind a source address to/from a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to bind the source to.
        source (str): The source to bind: an IP, a CIDR subnet, a MAC address or an
            ``ipset:<name>`` reference.
        present (bool, optional): Whether the source should be bound to the zone.
            Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld source commands.

    Examples:

        ```python
        from reemote import op, firewalld

        # Route traffic from a subnet into the trusted zone regardless
        # of interface
        yield op(
            firewalld.source,
            name="Trust the office subnet",
            zone="trusted",
            source="192.168.1.0/24",
            sudo=True,
        )

        # Drop a source binding again (IPs, CIDRs, MACs and
        # ipset:<name> references all pass through verbatim)
        yield op(
            firewalld.source,
            name="Unbind the blocked ipset",
            zone="drop",
            source="ipset:badguys",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the source proposal): idempotent on the
    # FirewalldZones fact's sources list, dual-apply per scope. Source
    # bindings route traffic from specific subnets/hosts to a zone's
    # policy regardless of interface -- the zone-drifting use case.
    # The string is passed through verbatim (no address parsing):
    # firewall-cmd validates the shape at apply time. The commands
    # need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "source", source, present, permanent, "source", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def rich_rule(
    ctx: OpContext,
    zone: str,
    rule: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a rich-language rule is present or absent in a zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the rule in.
        rule (str): The complete rich rule string (``rule family="ipv4" source address="10.0.0.5/32" port port="5432" protocol="tcp" accept``), exactly as firewall-cmd
            prints it.
        present (bool, optional): Whether the rule should exist in the zone.
            Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld rich rule commands.

    Examples:

        ```python
        from reemote import op, firewalld

        # Ensure a rich rule (the string is compared exactly as
        # firewall-cmd prints it -- never parsed or rewritten)
        yield op(
            firewalld.rich_rule,
            name="Accept Postgres only from the app host",
            zone="public",
            rule='rule family="ipv4" source address="10.0.0.5/32" port port="5432" protocol="tcp" accept',
            sudo=True,
        )

        # Remove a rule again
        yield op(
            firewalld.rich_rule,
            name="Drop telnet from anywhere",
            zone="public",
            rule='rule family="ipv4" port port="23" protocol="tcp" drop',
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the rich_rule proposal): idempotent on the
    # FirewalldZones fact's rich_rules list by EXACT string membership
    # -- the rule is never parsed or rewritten (the proposal's explicit
    # design point), so two rules differing only in attribute order
    # are different rules, and the string must match what
    # ``--list-rich-rules`` prints for the comparison to no-op. The
    # whole rule survives shlex quoting as one shell argument. The
    # commands need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "rich-rule", rule, present, permanent, "rich rule", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def protocol(
    ctx: OpContext,
    zone: str,
    protocol: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Allow or disallow an IP protocol outright in a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the protocol in.
        protocol (str): The protocol name (``ah``, ``esp``, ``gre``, ... --
            anything in /etc/protocols).
        present (bool, optional): Whether the protocol should be allowed. Defaults
            to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld protocol commands.

    Examples:

        ```python
        from reemote import op, firewalld

        # Allow an IP protocol outright (every port of it) -- the
        # IPsec use case port rules cannot express
        yield op(
            firewalld.protocol,
            name="Allow ESP in the trusted zone",
            zone="trusted",
            protocol="esp",
            sudo=True,
        )

        # Disallow it again
        yield op(
            firewalld.protocol,
            name="Block GRE",
            zone="public",
            protocol="gre",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the full-surface decision): idempotent on
    # the FirewalldZones fact's protocols list, dual-apply per scope.
    # A protocol rule accepts every port of the protocol -- the
    # IPsec (ah/esp) use case port rules cannot express. The name is
    # passed through verbatim; firewall-cmd validates it at apply
    # time. The commands need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "protocol", protocol, present, permanent, "protocol", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


async def icmp_block(
    ctx: OpContext,
    zone: str,
    icmp_type: str,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Block or unblock an ICMP type in a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the ICMP block in.
        icmp_type (str): The ICMP type name (``echo-request``, ``router-advertisement``, ... -- ``firewall-cmd --get-icmptypes`` lists
            them).
        present (bool, optional): Whether the type should be blocked. Defaults to
            True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld ICMP block commands.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the full-surface decision): idempotent on
    # the FirewalldZones fact's icmp_blocks list, dual-apply per scope.
    # The parameter is ``icmp_type`` because ``type`` would shadow the
    # builtin and ``name`` is op()'s reserved plan-label
    # meta-parameter. ``icmp_block_inversion`` separately manages whether
    # the list is a block list or an allow list. The commands need root:
    # flag the request ``sudo=True``.
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "icmp-block", icmp_type, present, permanent, "icmp-block", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


# --- firewalld.icmp_block_inversion ---------------------------------------------


@dataclass(frozen=True)
class FirewalldIcmpBlockInversionCommand(Command):
    """``--add-icmp-block-inversion``/``--remove-icmp-block-inversion``.

    The descriptor [`firewalld.icmp_block_inversion`][reemote.modules.firewalld.firewalld.icmp_block_inversion] yields, once per configuration scope that differs. The zone
      name is ``shlex``-quoted.

    Yielded by [`icmp_block_inversion`][reemote.modules.firewalld.firewalld.icmp_block_inversion] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``enabled``, ``permanent``.
    """

    zone: str
    enabled: bool = True
    permanent: bool = True

    def shell(self) -> str:
        action = (
            "--add-icmp-block-inversion"
            if self.enabled
            else "--remove-icmp-block-inversion"
        )
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} {action}"
        )


async def icmp_block_inversion(
    ctx: OpContext,
    zone: str,
    enabled: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable inversion of a zone's ICMP block list.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone whose ICMP filtering to manage.
        enabled (bool, optional): When True, the ICMP block list becomes an allow
            list: every type is blocked except those listed. False restores the normal
            block-list interpretation. Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated ICMP-block-inversion commands.

    Descriptor types yielded on changes: ``FirewalldIcmpBlockInversionCommand``.

    Examples:

        ```python
        from reemote import op, firewalld

        # Block every ICMP type except the zone's listed icmp_blocks entries
        yield op(
            firewalld.icmp_block_inversion,
            name="Allow only selected ICMP types in drop",
            zone="drop",
            enabled=True,
            sudo=True,
        )

        # Restore the normal interpretation (block only the listed types)
        yield op(
            firewalld.icmp_block_inversion,
            name="Restore normal ICMP blocking",
            zone="drop",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``FirewalldIcmpBlockInversionCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Idempotent on FirewalldZones.icmp_block_inversion per scope, with the
    # same permanent-first dual-apply contract as the membership operations.
    # This operation changes only the interpretation of the existing list;
    # pair it with icmp_block to manage that list's entries. The commands
    # need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    word = "enabled" if enabled else "disabled"
    for perm, zones in await _zone_scopes(ctx, permanent):
        scope = "permanent" if perm else "runtime"
        record = zones.get(zone)
        if record is None:
            reasons.append(f"zone {zone} not found in {scope} configuration")
            continue
        if record["icmp_block_inversion"] != enabled:
            ctx.changed = True
            reasons.append(
                f"icmp-block-inversion will be {word} on zone {zone} ({scope})"
            )
            yield FirewalldIcmpBlockInversionCommand(
                zone=zone, enabled=enabled, permanent=perm
            )
        else:
            reasons.append(
                f"icmp-block-inversion already {word} on zone {zone} ({scope})"
            )
    ctx.reason = "; ".join(reasons)


# --- firewalld.forward_port ---------------------------------------------------------


async def forward_port(
    ctx: OpContext,
    zone: str,
    port: str,
    protocol: str,
    to_port: str | None = None,
    to_addr: str | None = None,
    present: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Forward a port to another port and/or address in a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage the forwarding rule in.
        port (str): The source port to forward (``80``).
        protocol (str): The transport protocol (tcp, udp, sctp or dccp).
        to_port (str | None, optional): The destination port (``8080``); None
            forwards to the same port. Defaults to None.
        to_addr (str | None, optional): The destination address; None forwards to
            the local machine. Defaults to None.
        present (bool, optional): Whether the rule should exist. Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld forward port commands.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, firewalld

        # Forward local port 80 to 8080 (at least one of to_port/to_addr
        # is required)
        yield op(
            firewalld.forward_port,
            name="Forward HTTP to the app port",
            zone="public",
            port="80",
            protocol="tcp",
            to_port="8080",
            sudo=True,
        )

        # Forward to another machine -- the return path needs masquerade
        # enabled on the zone (firewalld.masquerade); this operation does
        # not enable it implicitly
        yield op(
            firewalld.forward_port,
            name="Forward PostgreSQL to the DB host",
            zone="public",
            port="5432",
            protocol="tcp",
            to_port="5432",
            to_addr="10.0.0.5",
            sudo=True,
        )
        ```

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # A reemote original (the Proposal's port_forward): idempotent on
    # the FirewalldZones fact's forward_ports list, dual-apply per
    # scope. The rule is compared as the exact
    # ``port=<p>:proto=<pr>[:toport=<tp>][:toaddr=<ta>]`` string
    # firewall-cmd prints, built from the typed arguments; at least
    # one of to_port/to_addr is required (a forward to neither is a
    # no-op rule firewall-cmd rejects). Forwarding to another address
    # needs masquerade enabled on the zone (``firewalld.masquerade``)
    # for the return path -- the operation does not enable it
    # implicitly. The commands need root: flag the request
    # ``sudo=True``.
    if not port.isdigit() or int(port) > 65535:
        raise ValueError(f"port must be a single port number up to 65535 (got {port!r})")
    if protocol not in ("tcp", "udp", "sctp", "dccp"):
        raise ValueError(f"protocol must be tcp, udp, sctp or dccp (got {protocol!r})")
    if to_port is not None and (not to_port.isdigit() or int(to_port) > 65535):
        raise ValueError(f"to_port must be a port number up to 65535 (got {to_port!r})")
    if to_port is None and to_addr is None:
        raise ValueError("forward_port needs at least one of to_port or to_addr")
    value = f"port={port}:proto={protocol}"
    if to_port is not None:
        value += f":toport={to_port}"
    if to_addr is not None:
        value += f":toaddr={to_addr}"
    reasons: list[str] = []
    async for cmd in _manage_zone_member(
        ctx, zone, "forward-port", value, present, permanent, "forward-port", reasons
    ):
        ctx.changed = True
        yield cmd
    ctx.reason = "; ".join(reasons)


# --- firewalld.forward -------------------------------------------------------------------


@dataclass(frozen=True)
class FirewalldForwardCommand(Command):
    """``firewall-cmd [--permanent] --zone --add-forward|--remove-forward``.

    The descriptor [`firewalld.forward`][reemote.modules.firewalld.firewalld.forward] yields, once per configuration scope that differs. The zone
      name is ``shlex``-quoted.

    Yielded by [`forward`][reemote.modules.firewalld.firewalld.forward] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``enabled``, ``permanent``.
    """

    zone: str
    enabled: bool = True
    permanent: bool = True

    def shell(self) -> str:
        action = "--add-forward" if self.enabled else "--remove-forward"
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} {action}"
        )


async def forward(
    ctx: OpContext,
    zone: str,
    enabled: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable forwarding between interfaces within a zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone whose intra-zone forwarding to manage.
        enabled (bool, optional): Whether traffic may be forwarded between
            interfaces bound to this zone. Defaults to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated intra-zone forwarding commands.

    Descriptor types yielded on changes: ``FirewalldForwardCommand``.

    Examples:

        ```python
        from reemote import op, firewalld

        # Let the internal zone route between its bound interfaces
        yield op(
            firewalld.forward,
            name="Enable intra-zone forwarding",
            zone="internal",
            enabled=True,
            sudo=True,
        )

        # Stop forwarding between interfaces in the zone
        yield op(
            firewalld.forward,
            name="Disable intra-zone forwarding",
            zone="internal",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``FirewalldForwardCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Idempotent on FirewalldZones.forward per scope, permanent first. This
    # is firewalld's intra-zone forwarding switch (available since 0.9.0),
    # not forward_port: it controls routing between interfaces in the same
    # zone without changing the zone's explicit allow/block rules. The
    # commands need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    word = "enabled" if enabled else "disabled"
    for perm, zones in await _zone_scopes(ctx, permanent):
        scope = "permanent" if perm else "runtime"
        record = zones.get(zone)
        if record is None:
            reasons.append(f"zone {zone} not found in {scope} configuration")
            continue
        if record["forward"] != enabled:
            ctx.changed = True
            reasons.append(f"forward will be {word} on zone {zone} ({scope})")
            yield FirewalldForwardCommand(zone=zone, enabled=enabled, permanent=perm)
        else:
            reasons.append(f"forward already {word} on zone {zone} ({scope})")
    ctx.reason = "; ".join(reasons)


# --- firewalld.masquerade ----------------------------------------------------------


@dataclass(frozen=True)
class FirewalldMasqueradeCommand(Command):
    """``firewall-cmd [--permanent] --zone --add-masquerade|--remove-masquerade``.

    The descriptor [`firewalld.masquerade`][reemote.modules.firewalld.firewalld.masquerade] yields, once per configuration scope that differs. The zone
      name is ``shlex``-quoted.

    Yielded by [`masquerade`][reemote.modules.firewalld.firewalld.masquerade] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``, ``enabled``, ``permanent``.
    """

    zone: str
    enabled: bool = True
    permanent: bool = True

    def shell(self) -> str:
        action = "--add-masquerade" if self.enabled else "--remove-masquerade"
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--zone={shlex.quote(self.zone)} {action}"
        )


async def masquerade(
    ctx: OpContext,
    zone: str,
    enabled: bool = True,
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable masquerading (source NAT) on a firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone to manage masquerading on.
        enabled (bool, optional): Whether masquerading should be enabled. Defaults
            to True.
        permanent (bool, optional): Whether the change also applies to the permanent
            configuration (False is runtime-only). Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld masquerade commands.

    Descriptor types yielded on changes: ``FirewalldMasqueradeCommand``.

    Examples:

        ```python
        from reemote import op, firewalld

        # Enable source NAT on the zone -- the gateway use case, and the
        # return-path prerequisite for forward_port rules with a to_addr
        yield op(
            firewalld.masquerade,
            name="Masquerade the public zone",
            zone="public",
            sudo=True,
        )

        # Disable it again
        yield op(
            firewalld.masquerade,
            name="Stop masquerading",
            zone="public",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``FirewalldMasqueradeCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the masquerade proposal): idempotent on the
    # FirewalldZones fact's masquerade boolean, dual-apply per scope.
    # Masquerade rewrites the source address of forwarded traffic to
    # the outgoing interface's address -- the NAT gateway use case,
    # and the return-path prerequisite for forward_port rules with a
    # to_addr. The commands need root: flag the request ``sudo=True``.
    reasons: list[str] = []
    word = "enabled" if enabled else "disabled"
    for perm, zones in await _zone_scopes(ctx, permanent):
        scope = "permanent" if perm else "runtime"
        record = zones.get(zone)
        if record is None:
            reasons.append(f"zone {zone} not found in {scope} configuration")
            continue
        if record["masquerade"] != enabled:
            ctx.changed = True
            reasons.append(f"masquerade will be {word} on zone {zone} ({scope})")
            yield FirewalldMasqueradeCommand(zone=zone, enabled=enabled, permanent=perm)
        else:
            reasons.append(f"masquerade already {word} on zone {zone} ({scope})")
    ctx.reason = "; ".join(reasons)


# --- firewalld.service -------------------------------------------------------------


@dataclass(frozen=True)
class FirewalldServiceCommand(Command):
    """``firewall-cmd --permanent --new-service|--delete-service``.

    The descriptor [`firewalld.service`][reemote.modules.firewalld.firewalld.service] yields for definition existence. Service definitions are
      permanent-only by firewall-cmd's design; the daemon loads them at startup/reload.
      The service name is ``shlex``-quoted.

    Yielded by [`service`][reemote.modules.firewalld.firewalld.service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``service``, ``present``.
    """

    service: str
    present: bool = True

    def shell(self) -> str:
        action = "--new-service" if self.present else "--delete-service"
        return f"firewall-cmd --permanent {action}={shlex.quote(self.service)}"


@dataclass(frozen=True)
class FirewalldServiceEntryCommand(Command):
    """``firewall-cmd --permanent --service --add-<kind>|--remove-<kind>``.

    The descriptor [`firewalld.service`][reemote.modules.firewalld.firewalld.service] yields for membership changes inside a definition; ``kind``
      is ``port``, ``source-port``, ``protocol`` or ``module``. Service and value are ``shlex``-quoted.

    Yielded by [`service`][reemote.modules.firewalld.firewalld.service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``service``, ``kind``, ``value``, ``present``.
    """

    service: str
    kind: str
    value: str
    present: bool = True

    def shell(self) -> str:
        verb = "add" if self.present else "remove"
        return (
            f"firewall-cmd --permanent --service={shlex.quote(self.service)} "
            f"--{verb}-{self.kind}={shlex.quote(self.value)}"
        )


@dataclass(frozen=True)
class FirewalldServiceTextCommand(Command):
    """``firewall-cmd --permanent --service --set-short|--set-description``.

    The descriptor [`firewalld.service`][reemote.modules.firewalld.firewalld.service] yields for display-text changes; ``kind`` selects ``short`` or
      ``description``. Service and text are ``shlex``-quoted.

    Yielded by [`service`][reemote.modules.firewalld.firewalld.service] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``service``, ``kind``, ``text``.
    """

    service: str
    kind: str
    text: str

    def shell(self) -> str:
        option = "--set-short" if self.kind == "short" else "--set-description"
        return (
            f"firewall-cmd --permanent --service={shlex.quote(self.service)} "
            f"{option}={shlex.quote(self.text)}"
        )


# The definition membership kinds mapped to their FirewalldService
# fields (the service-side sibling of _ZONE_MEMBER_FIELDS).
_SERVICE_MEMBER_FIELDS = {
    "port": "ports",
    "source-port": "source_ports",
    "protocol": "protocols",
    "module": "modules",
}


async def service(
    ctx: OpContext,
    service: str,
    present: bool = True,
    ports: tuple[str, ...] = (),
    source_ports: tuple[str, ...] = (),
    protocols: tuple[str, ...] = (),
    modules: tuple[str, ...] = (),
    short: str | None = None,
    description: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage a custom firewalld service definition (a port/protocol bundle).

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str): The name of the service definition to manage (``my-app``);
            attach it to zones with ``zone_service``.
        present (bool, optional): Whether the definition should exist. Defaults to
            True.
        ports (tuple[str, ...], optional): The destination port openings the
            definition bundles (``8080/tcp``). Membership is additive -- entries not listed
            are left alone. Defaults to ().
        source_ports (tuple[str, ...], optional): The source port openings to
            bundle, additive. Defaults to ().
        protocols (tuple[str, ...], optional): The protocols to allow outright,
            additive. Defaults to ().
        modules (tuple[str, ...], optional): The connection-tracking helper modules
            to load (``nf_conntrack_ftp``), additive. Defaults to ().
        short (str | None, optional): The definition's short display name; None
            leaves it alone. Defaults to None.
        description (str | None, optional): The definition's description text; None
            leaves it alone. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld service definition commands.

    Descriptor types yielded on changes: ``FirewalldServiceCommand``, ``FirewalldServiceTextCommand``, ``FirewalldServiceEntryCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Create a custom service definition bundling ports (definitions
        # are permanent-only; attach it to zones with firewalld.zone_service)
        yield op(
            firewalld.service,
            name="Define the my-app service",
            service="my-app",
            ports=("8080/tcp", "8443/tcp"),
            short="My Application",
            description="Listeners for the my-app stack",
            sudo=True,
        )

        # Delete the definition (a built-in service cannot be deleted --
        # shadow it with a custom definition of the same name instead)
        yield op(
            firewalld.service,
            name="Remove the my-app service",
            service="my-app",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_FirewalldServiceDefinition``.
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``FirewalldServiceCommand`` then ``FirewalldServiceTextCommand`` then ``FirewalldServiceEntryCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # A reemote original (the Discussion's service semantics -- the
    # Proposal's attach-to-zone meaning is ``zone_service``):
    # idempotent on the ``_FirewalldServiceDefinition`` private probe,
    # not the ``FirewalldServices`` table -- a modern daemon ships
    # 200+ definitions and the table loop costs one CLI round-trip per
    # definition (~50s a read), which is what pushed this operation's
    # examples past the sweep budget (issue #115). Definitions are
    # permanent-only (--new-service and every --service subcommand
    # require --permanent), so there is no permanent flag and no
    # runtime scope; a changed definition reaches the runtime after
    # firewalld.reload. present=True creates a missing definition and
    # adds the missing members (sorted, so plan and apply report
    # identically -- the iptables.ipset additive precedent);
    # present=False deletes the definition. Deleting a *built-in*
    # definition fails at apply time (firewall-cmd protects /usr/lib);
    # shadowing one with a custom definition of the same name is the
    # supported customization path. The commands need root: flag the
    # request ``sudo=True``.
    current = await ctx.facts.get(_FirewalldServiceDefinition, service)
    reasons: list[str] = []

    if not present:
        if current is not None:
            ctx.changed = True
            reasons.append(f"service {service} will be deleted")
            yield FirewalldServiceCommand(service=service, present=False)
        else:
            reasons.append(f"service {service} does not exist")
        ctx.reason = "; ".join(reasons)
        return

    if current is None:
        ctx.changed = True
        reasons.append(f"service {service} will be created")
        yield FirewalldServiceCommand(service=service, present=True)
        current = FirewalldService(
            short="",
            description="",
            ports=[],
            source_ports=[],
            protocols=[],
            modules=[],
            destination={},
        )
    else:
        reasons.append(f"service {service} exists")

    for kind, values in (
        ("port", ports),
        ("source-port", source_ports),
        ("protocol", protocols),
        ("module", modules),
    ):
        field = _SERVICE_MEMBER_FIELDS[kind]
        adding = sorted(set(values) - set(current[field]))  # type: ignore[literal-required]
        if adding:
            ctx.changed = True
            reasons.append(
                f"service {service} {kind}s will be added: {', '.join(adding)}"
            )
            for value in adding:
                yield FirewalldServiceEntryCommand(
                    service=service, kind=kind, value=value, present=True
                )
        elif values:
            reasons.append(f"service {service} {kind}s already present")

    for kind, desired in (("short", short), ("description", description)):
        if desired is None:
            continue
        if current[kind] != desired:  # type: ignore[literal-required]
            ctx.changed = True
            reasons.append(f"service {service} {kind} will be set to {desired}")
            yield FirewalldServiceTextCommand(service=service, kind=kind, text=desired)
        else:
            reasons.append(f"service {service} {kind} already {desired}")

    ctx.reason = "; ".join(reasons)


# --- firewalld.ipset ---------------------------------------------------------------


@dataclass(frozen=True)
class FirewalldIpsetCommand(Command):
    """``firewall-cmd --permanent --new-ipset|--delete-ipset``: set existence.

    The descriptor [`firewalld.ipset`][reemote.modules.firewalld.firewalld.ipset] yields for existence changes. Ipset creation is
      permanent-only by firewall-cmd's design; ``options`` carries ``key=value`` creation options
      (``maxelem``, ``family``, ``timeout``, ...) applied at creation only. Name, type and options
      are ``shlex``-quoted.

    Yielded by [`ipset`][reemote.modules.firewalld.firewalld.ipset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``ipset_name``, ``ipset_type``, ``options``, ``present``.
    """

    ipset_name: str
    ipset_type: str = "hash:ip"
    options: tuple[str, ...] = ()
    present: bool = True

    def shell(self) -> str:
        if not self.present:
            return f"firewall-cmd --permanent --delete-ipset={shlex.quote(self.ipset_name)}"
        parts = [
            "firewall-cmd",
            "--permanent",
            f"--new-ipset={shlex.quote(self.ipset_name)}",
            f"--type={shlex.quote(self.ipset_type)}",
        ]
        parts.extend(f"--option={shlex.quote(option)}" for option in self.options)
        return " ".join(parts)


@dataclass(frozen=True)
class FirewalldIpsetEntryCommand(Command):
    """``firewall-cmd [--permanent] --ipset --add-entry|--remove-entry``.

    The descriptor [`firewalld.ipset`][reemote.modules.firewalld.firewalld.ipset] yields for membership changes, once per configuration scope
      that differs. Name and entry are ``shlex``-quoted.

    Yielded by [`ipset`][reemote.modules.firewalld.firewalld.ipset] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``ipset_name``, ``entry``, ``present``, ``permanent``.
    """

    ipset_name: str
    entry: str
    present: bool = True
    permanent: bool = True

    def shell(self) -> str:
        verb = "add" if self.present else "remove"
        return (
            f"firewall-cmd {_permanent_flag(self.permanent)}"
            f"--ipset={shlex.quote(self.ipset_name)} "
            f"--{verb}-entry={shlex.quote(self.entry)}"
        )


async def ipset(
    ctx: OpContext,
    ipset_name: str,
    present: bool = True,
    ipset_type: str = "hash:ip",
    entries: tuple[str, ...] = (),
    options: tuple[str, ...] = (),
    permanent: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage a firewalld ipset container and its member entries.

    Args:
        ctx (OpContext): Execution context for the operation.
        ipset_name (str): The name of the ipset to manage (referenced from zone
            sources as ``ipset:<name>``).
        present (bool, optional): Whether the ipset (and the listed entries) should
            exist. Defaults to True.
        ipset_type (str, optional): The set type used when creating it (``hash:ip``,
            ``hash:net``, ``hash:ip,port``, ...). An existing set of a different type raises ``ValueError``
            rather than silently recreating it. Defaults to 'hash:ip'.
        entries (tuple[str, ...], optional): The member addresses or networks to add
            (``present=True``) or remove (``present=False``); with ``present=False`` and no entries the whole
            definition is deleted. Membership is additive -- entries not listed are left
            alone. Defaults to ().
        options (tuple[str, ...], optional): ``key=value`` creation options (``family=inet``,
            ``maxelem=65536``, ...), applied at creation only -- changing an existing set's
            options needs a destroy/recreate. Defaults to ().
        permanent (bool, optional): Whether the entry changes also apply to the
            permanent configuration (False is runtime-only; existence is always
            permanent -- firewall-cmd has no runtime ipset create/delete verb). Defaults
            to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld ipset commands.

    Descriptor types yielded on changes: ``FirewalldIpsetCommand``, ``FirewalldIpsetEntryCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Create an ipset of networks with creation options and seed its
        # entries (reference it from a zone with source="ipset:office",
        # or from rich rules)
        yield op(
            firewalld.ipset,
            name="Collect the office networks",
            ipset_name="office",
            ipset_type="hash:net",
            entries=("192.168.1.0/24", "10.8.0.0/16"),
            options=("family=inet",),
            sudo=True,
        )

        # Remove selected entries only (membership changes are additive --
        # unlisted entries are left alone)
        yield op(
            firewalld.ipset,
            name="Drop the VPN range",
            ipset_name="office",
            entries=("10.8.0.0/16",),
            present=False,
            sudo=True,
        )

        # With no entries listed, present=False deletes the whole set
        yield op(
            firewalld.ipset,
            name="Delete the office ipset",
            ipset_name="office",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`FirewalldIpSets`][reemote.modules.firewalld.firewalld.FirewalldIpSets].
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``FirewalldIpsetCommand`` then ``FirewalldIpsetEntryCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # A reemote original (the ipset proposal): idempotent on the
    # FirewalldIpSets fact in both scopes, the firewalld-managed
    # sibling of iptables.ipset (which drives the kernel tables
    # directly). Existence is permanent-only (--new-ipset/--delete-ipset
    # require --permanent); a created set's runtime copy appears after
    # firewalld.reload, which some versions also require before a zone
    # rule can reference it -- the operation skips runtime entry
    # changes for a set the runtime fact does not show, with a reason.
    # An existing set of a different type raises ValueError (the
    # iptables.ipset precedent): recreating it would silently drop
    # members and break referencing rules. The parameter is
    # ``ipset_name`` because ``op()`` consumes ``name`` as the
    # plan-label meta-parameter. The commands need root: flag the
    # request ``sudo=True``.
    perm_sets = await ctx.facts.get(FirewalldIpSets, permanent=True)
    run_sets = await ctx.facts.get(FirewalldIpSets)
    reasons: list[str] = []

    if not present:
        if entries:
            if permanent:
                perm_members = set(perm_sets.get(ipset_name, {}).get("entries", []))
                removing = sorted(set(entries) & perm_members)
                if removing:
                    ctx.changed = True
                    reasons.append(
                        f"ipset {ipset_name} entries will be removed: {', '.join(removing)} "
                        "(permanent)"
                    )
                    for entry in removing:
                        yield FirewalldIpsetEntryCommand(
                            ipset_name=ipset_name, entry=entry, present=False, permanent=True
                        )
                else:
                    reasons.append(
                        f"ipset {ipset_name} holds none of the listed entries (permanent)"
                    )
            if ipset_name in run_sets:
                run_members = set(run_sets[ipset_name]["entries"])
                removing = sorted(set(entries) & run_members)
                if removing:
                    ctx.changed = True
                    reasons.append(
                        f"ipset {ipset_name} entries will be removed: {', '.join(removing)} "
                        "(runtime)"
                    )
                    for entry in removing:
                        yield FirewalldIpsetEntryCommand(
                            ipset_name=ipset_name, entry=entry, present=False, permanent=False
                        )
                else:
                    reasons.append(
                        f"ipset {ipset_name} holds none of the listed entries (runtime)"
                    )
            else:
                reasons.append(f"ipset {ipset_name} not found in runtime configuration")
        elif ipset_name in perm_sets:
            ctx.changed = True
            reasons.append(f"ipset {ipset_name} will be deleted (permanent)")
            yield FirewalldIpsetCommand(ipset_name=ipset_name, present=False)
        else:
            reasons.append(f"ipset {ipset_name} does not exist (permanent)")
        ctx.reason = "; ".join(reasons)
        return

    if ipset_name not in perm_sets:
        ctx.changed = True
        reasons.append(f"ipset {ipset_name} will be created ({ipset_type}, permanent)")
        yield FirewalldIpsetCommand(
            ipset_name=ipset_name, ipset_type=ipset_type, options=options, present=True
        )
        perm_members = set()
    else:
        current = perm_sets[ipset_name]
        if current["type"] != ipset_type:
            raise ValueError(
                f"ipset {ipset_name} exists with type {current['type']!r}, "
                f"not {ipset_type!r}; delete it first to change its type"
            )
        reasons.append(f"ipset {ipset_name} exists (permanent)")
        perm_members = set(current["entries"])

    if permanent:
        adding = sorted(set(entries) - perm_members)
        if adding:
            ctx.changed = True
            reasons.append(
                f"ipset {ipset_name} entries will be added: {', '.join(adding)} (permanent)"
            )
            for entry in adding:
                yield FirewalldIpsetEntryCommand(
                    ipset_name=ipset_name, entry=entry, present=True, permanent=True
                )
        elif entries:
            reasons.append(f"ipset {ipset_name} entries already present (permanent)")

    if ipset_name in run_sets:
        run_members = set(run_sets[ipset_name]["entries"])
        adding = sorted(set(entries) - run_members)
        if adding:
            ctx.changed = True
            reasons.append(
                f"ipset {ipset_name} entries will be added: {', '.join(adding)} (runtime)"
            )
            for entry in adding:
                yield FirewalldIpsetEntryCommand(
                    ipset_name=ipset_name, entry=entry, present=True, permanent=False
                )
        elif entries:
            reasons.append(f"ipset {ipset_name} entries already present (runtime)")
    elif entries:
        reasons.append(f"ipset {ipset_name} not found in runtime configuration")

    ctx.reason = "; ".join(reasons)


# --- firewalld.default_zone / lockdown / panic / reload -----------------------------


@dataclass(frozen=True)
class FirewalldDefaultZoneCommand(Command):
    """``firewall-cmd --set-default-zone``: the global default zone.

    The descriptor [`firewalld.default_zone`][reemote.modules.firewalld.firewalld.default_zone] yields. The verb applies immediately and persists -- there
      is no permanent/runtime split for the default zone. The zone name is
      ``shlex``-quoted.

    Yielded by [`default_zone`][reemote.modules.firewalld.firewalld.default_zone] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``zone``.
    """

    zone: str

    def shell(self) -> str:
        return f"firewall-cmd --set-default-zone={shlex.quote(self.zone)}"


async def default_zone(
    ctx: OpContext,
    zone: str,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Set the global default firewalld zone.

    Args:
        ctx (OpContext): Execution context for the operation.
        zone (str): The zone unbound connections and interfaces should land in. It
            must already exist -- firewall-cmd rejects an unknown zone at apply time.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld default zone commands.

    Descriptor types yielded on changes: ``FirewalldDefaultZoneCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Set the zone unbound connections and interfaces land in -- the
        # verb applies immediately AND persists, so there is no
        # permanent/runtime split
        yield op(
            firewalld.default_zone,
            name="Default everything to public",
            zone="public",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`FirewalldDefaultZone`][reemote.modules.firewalld.firewalld.FirewalldDefaultZone].
        Descriptors are constructed in code order (``FirewalldDefaultZoneCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the default_zone proposal, the standalone
    # half of the Proposal's config): idempotent on the
    # FirewalldDefaultZone fact. --set-default-zone is inherently
    # dual-scope (it applies immediately and persists), so there is no
    # permanent flag. Zone existence is deliberately NOT validated
    # against the fact (the iptables.policy precedent): the fact may
    # answer after the deployment planned, and an unknown zone fails
    # at apply time with CommandError. Only the empty string is a
    # static ValueError. The command needs root: flag the request
    # ``sudo=True``.
    if not zone:
        raise ValueError("zone must not be empty")
    current = await ctx.facts.get(FirewalldDefaultZone)
    if current != zone:
        ctx.changed = True
        ctx.reason = f"default zone will be set to {zone}"
        yield FirewalldDefaultZoneCommand(zone=zone)
    else:
        ctx.reason = f"default zone is already {zone}"


@dataclass(frozen=True)
class FirewalldLockdownCommand(Command):
    """``firewall-cmd --lockdown-on|--lockdown-off``: the lockdown switch.

    The descriptor [`firewalld.lockdown`][reemote.modules.firewalld.firewalld.lockdown] yields. Lockdown is a runtime switch here; the boot-time
      setting is firewalld.conf's Lockdown= key (a files.edit recipe).

    Yielded by [`lockdown`][reemote.modules.firewalld.firewalld.lockdown] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``enabled``.
    """

    enabled: bool = True

    def shell(self) -> str:
        return "firewall-cmd --lockdown-on" if self.enabled else "firewall-cmd --lockdown-off"


async def lockdown(
    ctx: OpContext,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable firewalld lockdown mode.

    Args:
        ctx (OpContext): Execution context for the operation.
        enabled (bool, optional): Whether lockdown should be enabled. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld lockdown commands.

    Descriptor types yielded on changes: ``FirewalldLockdownCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Enable lockdown last -- with it on, an unwhitelisted
        # firewall-cmd (including later steps of the same deploy) is
        # refused
        yield op(
            firewalld.lockdown,
            name="Lock down the firewall",
            sudo=True,
        )

        # Disable it again
        yield op(
            firewalld.lockdown,
            name="Lift the lockdown",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_FirewalldLockdown``.
        Descriptors are constructed in code order (``FirewalldLockdownCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the lockdown half of the Proposal's config):
    # idempotent on the private _FirewalldLockdown probe
    # (--query-lockdown). Lockdown restricts firewall configuration
    # changes to applications whitelisted in
    # /etc/firewalld/lockdown-whitelist.xml -- with it on, an
    # unwhitelisted firewall-cmd (including later steps of the same
    # deploy) is refused, so enable it last. Runtime-only: the
    # permanent setting is firewalld.conf's Lockdown= key, a files.edit
    # recipe the docs point at. The command needs root: flag the
    # request ``sudo=True``.
    current = await ctx.facts.get(_FirewalldLockdown)
    word = "enabled" if enabled else "disabled"
    if current != enabled:
        ctx.changed = True
        ctx.reason = f"lockdown will be {word}"
        yield FirewalldLockdownCommand(enabled=enabled)
    else:
        ctx.reason = f"lockdown already {word}"


@dataclass(frozen=True)
class FirewalldPanicCommand(Command):
    """``firewall-cmd --panic-on|--panic-off``: the panic switch.

    The descriptor [`firewalld.panic`][reemote.modules.firewalld.firewalld.panic] yields. Panic mode is runtime-only by design (it never
      persists -- a reboot clears it).

    Yielded by [`panic`][reemote.modules.firewalld.firewalld.panic] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``enabled``.
    """

    enabled: bool = True

    def shell(self) -> str:
        return "firewall-cmd --panic-on" if self.enabled else "firewall-cmd --panic-off"


async def panic(
    ctx: OpContext,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable or disable firewalld panic mode (drop ALL network traffic).

    Args:
        ctx (OpContext): Execution context for the operation.
        enabled (bool, optional): Whether panic mode should be enabled. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated firewalld panic commands.

    Descriptor types yielded on changes: ``FirewalldPanicCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, firewalld

        # Leave panic mode after an incident -- enabling it drops ALL
        # traffic including this SSH session, so the safe direction is
        # the one to deploy; only console/out-of-band access (or a
        # reboot) turns it off remotely
        yield op(
            firewalld.panic,
            name="Leave panic mode",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_FirewalldPanicMode``.
        Descriptors are constructed in code order (``FirewalldPanicCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the full-surface decision): idempotent on
    # the private _FirewalldPanicMode probe (--query-panic). Panic mode
    # drops every packet, INCLUDING the SSH session the deploy rides:
    # enabling it severs the connection, so the apply log may end in a
    # transport error even though the command succeeded, and only
    # console/out-of-band access (or a reboot -- panic never persists)
    # can turn it off remotely. The example therefore demonstrates the
    # disable direction on real hosts. Runtime-only by design. The
    # command needs root: flag the request ``sudo=True``.
    current = await ctx.facts.get(_FirewalldPanicMode)
    word = "enabled" if enabled else "disabled"
    if current != enabled:
        ctx.changed = True
        ctx.reason = f"panic mode will be {word}"
        yield FirewalldPanicCommand(enabled=enabled)
    else:
        ctx.reason = f"panic mode already {word}"


@dataclass(frozen=True)
class FirewalldReloadCommand(Command):
    """``firewall-cmd --reload|--complete-reload|--runtime-to-permanent``.

    The descriptor [`firewalld.reload`][reemote.modules.firewalld.firewalld.reload] yields. ``mode`` selects the verb: ``reload`` applies permanent
      to runtime keeping state, ``complete_reload`` does the same dropping all connection state,
      ``runtime_to_permanent`` saves the live configuration to disk.

    Yielded by [`reload`][reemote.modules.firewalld.firewalld.reload] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``mode``.
    """

    mode: str = "reload"

    def shell(self) -> str:
        option = {
            "reload": "--reload",
            "complete_reload": "--complete-reload",
            "runtime_to_permanent": "--runtime-to-permanent",
        }[self.mode]
        return f"firewall-cmd {option}"


async def reload(
    ctx: OpContext,
    mode: str = "reload",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reload the firewall, or save the runtime configuration to permanent.

    Args:
        ctx (OpContext): Execution context for the operation.
        mode (str, optional): ``reload`` applies the permanent configuration to runtime
            (keeping connection state), ``complete_reload`` does the same dropping all state,
            ``runtime_to_permanent`` saves the runtime configuration to disk. Defaults to 'reload'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The firewall-cmd reload command, always (the operation is stateless).

    Descriptor types yielded on changes: ``FirewalldReloadCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, firewalld

        # Apply the permanent configuration to the runtime (keeping
        # connection state) -- the handler after permanent-only zone,
        # service or ipset existence changes; the operation is stateless
        # and always reports a change
        yield op(firewalld.reload, name="Reload the firewall", sudo=True)

        # Save the runtime configuration to disk instead
        yield op(
            firewalld.reload,
            name="Persist the live firewall",
            mode="runtime_to_permanent",
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``FirewalldReloadCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (the reload proposal): deliberately STATELESS
    # (the selinux.restorecon / apt.update precedent) -- no fact can
    # cheaply answer "runtime and permanent are in sync" (the zones
    # facts could be diffed, but a reload also re-reads service/ipset
    # definitions and direct rules, so a diff would under-report), so
    # every request yields and reports a change. The dual-apply
    # operations do not need it for their own changes; it is the
    # handler after permanent-only edits (zone/service/ipset existence)
    # and the escape hatch for drift. complete_reload drops connection
    # tracking state -- established connections may break. The mode is
    # validated statically (ValueError). The command needs root: flag
    # the request ``sudo=True``.
    if mode not in ("reload", "complete_reload", "runtime_to_permanent"):
        raise ValueError(
            f"mode must be reload, complete_reload or runtime_to_permanent (got {mode!r})"
        )
    ctx.changed = True
    ctx.reason = f"firewalld {mode} will run"
    yield FirewalldReloadCommand(mode=mode)


__all__ = [
    "FirewalldDefaultZone",
    "FirewalldDefaultZoneCommand",
    "FirewalldForwardCommand",
    "FirewalldIcmpBlockInversionCommand",
    "FirewalldIpSet",
    "FirewalldIpSets",
    "FirewalldIpsetCommand",
    "FirewalldIpsetEntryCommand",
    "FirewalldLockdownCommand",
    "FirewalldMasqueradeCommand",
    "FirewalldPanicCommand",
    "FirewalldPolicies",
    "FirewalldPolicy",
    "FirewalldReloadCommand",
    "FirewalldService",
    "FirewalldServiceCommand",
    "FirewalldServiceEntryCommand",
    "FirewalldServiceTextCommand",
    "FirewalldServices",
    "FirewalldStatus",
    "FirewalldStatusInfo",
    "FirewalldZone",
    "FirewalldZoneCommand",
    "FirewalldZoneEntryCommand",
    "FirewalldZoneTargetCommand",
    "FirewalldZoneTextCommand",
    "FirewalldZones",
    "default_zone",
    "forward",
    "forward_port",
    "icmp_block",
    "icmp_block_inversion",
    "interface",
    "ipset",
    "lockdown",
    "masquerade",
    "panic",
    "port",
    "protocol",
    "reload",
    "rich_rule",
    "service",
    "source",
    "zone",
    "zone_service",
]