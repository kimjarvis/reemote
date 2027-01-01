# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Facts and targeted operations for nftables.
#
# The five proposal facts share one ``nft -j list ruleset`` transport and a pure
# normalizer. Reading needs CAP_NET_ADMIN, so every fact uses the firewall
# family's two-tier read: a passwordless sudo retry, then the inventory-selected
# privileged transport. Mutations are targeted; only an explicit
# ``ruleset(..., flush=True)`` replaces the whole ruleset.

import json
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ...commands import Command
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host, PrivilegeUnavailableError


class _ReadDenied:
    """Sentinel for a root read neither local nor passwordless sudo could make.

    """


_DENIED = _ReadDenied()
_DENIAL_MARKERS = (
    "permission denied",
    "operation not permitted",
    "must be root",
    "need to be root",
    "need root",
    "a password is required",
    "not authorized",
)
_FAMILIES = frozenset({"ip", "ip6", "inet", "arp", "bridge", "netdev"})
# Keywords nft accepts after a bare ``log`` statement, in the order the renderer
# emits them so that any spelling of the same statement compares equal.
_LOG_KEYWORDS = ("prefix", "group", "snaplen", "queue-threshold", "level", "facility")
# Log values nft leaves out of the read-back because they are the statement's own
# default. A wanted rule that spells one of them out asks for what the host already
# reports, so restating the default must not read as a difference.
_LOG_DEFAULTS = {"level": "warn", "group": "0"}
# Units nft may print after a burst count; the count alone is the canonical form.
_BURST_UNITS = frozenset({"packets", "bytes", "seconds"})
# An anonymous set may be written ``{ a, b }`` or ``a,b``, and ``nft -j`` always
# reads back with one space after the comma.
_COMMA_SPACING = re.compile(r"\s*,\s*")
# The burst nft gives a limit that did not state one. It is a constant, not the
# rate: ``limit rate 11/second`` comes back as ``burst 5 packets``.
_LIMIT_DEFAULT_BURST = 5
_PRIORITIES = {
    "raw": -300,
    "mangle": -150,
    "dstnat": -100,
    "filter": 0,
    "security": 50,
    "srcnat": 100,
}


async def _root_read(host: Host, command: str) -> str | _ReadDenied:
    """Run the cheap probe, preserving missing-binary and denial outcomes.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """
    shell = f"{command} || sudo -n {command}"
    result = await host.run_shell_result(shell)
    if result.exit_status != 0:
        combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        target = "\n".join(
            line
            for line in combined.splitlines()
            if not any(
                marker in line
                for marker in ("sudo: not found", "sudo: command not found")
            )
        )
        target_missing = "command not found" in target or ": not found" in target
        if target_missing or (result.exit_status == 127 and target == combined):
            raise CommandNotFoundError(host.name, shell, result.exit_status, result.stderr)
        if target != combined or any(marker in combined for marker in _DENIAL_MARKERS):
            return _DENIED
    return result.stdout or ""


def _empty_ruleset() -> dict[str, Any]:
    """Run the ``nftables._empty_ruleset`` helper.

    Args:
    """
    return {"tables": {}, "chains": {}, "sets": {}, "maps": {}, "rules": []}


def _parse_json(output: Iterable[str]) -> dict[str, Any]:
    """Run the ``nftables._parse_json`` helper.

    Args:
        output (Iterable[str]): The ``output`` parameter.

    Raises:
        TypeError: When an argument has an unsupported type.
    """
    text = "\n".join(output).strip()
    if not text:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise TypeError("nftables JSON must be an object")
    return data


_TIME_UNITS = {
    "": 1,
    "s": 1,
    "sec": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hour": 3600,
    "hours": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "w": 604800,
    "week": 604800,
    "weeks": 604800,
}


def _normalize_timeout(value: Any) -> str:
    """Run the ``nftables._normalize_timeout`` helper.

    Args:
        value (Any): The ``value`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    text = str(value).strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]*)", text)
    if match is None:
        raise ValueError(f"invalid nftables timeout {value!r}")
    amount, unit = match.groups()
    try:
        seconds = float(amount) * _TIME_UNITS[unit.lower()]
    except KeyError:
        raise ValueError(f"invalid nftables timeout {value!r}") from None
    return f"{seconds:g}s"


def _nft_string(value: str) -> str:
    """Render a value as an nft string literal.

    nft re-lexes the transaction text itself and only accepts double-quoted strings,
      so the shell quoting from ``shlex.quote`` is not enough: it leaves ``:``, ``'`` and
      spaces untouched and never protects against a ``"``.

    Args:
        value (str): The ``value`` parameter.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _normalize_element_text(value: str) -> str:
    """Run the ``nftables._normalize_element_text`` helper.

    Args:
        value (str): The ``value`` parameter.
    """
    tokens = shlex.split(value)
    normalized: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "timeout" and index + 1 < len(tokens):
            normalized.extend(("timeout", _normalize_timeout(tokens[index + 1])))
            index += 2
            continue
        if token == "comment" and index + 1 < len(tokens):
            normalized.extend(("comment", _nft_string(tokens[index + 1])))
            index += 2
            continue
        normalized.append(token)
        index += 1
    return " ".join(normalized)


def _element_text(value: Any) -> str:
    """Run the ``nftables._element_text`` helper.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, str):
        return _normalize_element_text(value)
    if isinstance(value, dict) and "val" in value:
        parts = [_json_value(value["val"])]
        if value.get("timeout") is not None:
            parts.extend(("timeout", _normalize_timeout(value["timeout"])))
        if value.get("comment") is not None:
            parts.extend(("comment", _nft_string(str(value["comment"]))))
        return _normalize_element_text(" ".join(parts))
    if isinstance(value, dict):
        # ``nft -j`` reports a prefix element as {"prefix": {...}} and a named
        # set as {"set": [...]}. Those objects have to come back as nft syntax,
        # or the delete this record feeds would carry raw JSON to the lexer.
        return _json_value(value)
    return json.dumps(value, sort_keys=True)


def _normalize_set(value: dict[str, Any]) -> dict[str, Any]:
    """Run the ``nftables._normalize_set`` helper.

    Args:
        value (dict[str, Any]): The ``value`` parameter.
    """
    result = dict(value)
    result["set_type"] = value.get("type", "")
    result["flags"] = list(value.get("flags", []))
    result["elements"] = sorted(_element_text(v) for v in value.get("elem", []))
    return result


def _normalize_chain(value: dict[str, Any]) -> dict[str, Any]:
    """Run the ``nftables._normalize_chain`` helper.

    Args:
        value (dict[str, Any]): The ``value`` parameter.
    """
    result = dict(value)
    if "prio" in value:
        result["priority"] = value["prio"]
    return result


def _parse_ruleset(output: Iterable[str]) -> dict[str, Any]:
    """Normalize ``nft -j list ruleset`` without textual scraping.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    result = _empty_ruleset()
    for item in _parse_json(output).get("nftables", []):
        if not isinstance(item, dict):
            continue
        if "table" in item:
            value = item["table"]
            result["tables"][(value["family"], value["name"])] = dict(value)
        elif "chain" in item:
            value = item["chain"]
            result["chains"][(value["family"], value["table"], value["name"])] = (
                _normalize_chain(value)
            )
        elif "set" in item or "map" in item:
            kind = "maps" if "map" in item else "sets"
            value = item[kind[:-1]]
            result[kind][(value["family"], value["table"], value["name"])] = (
                _normalize_set(value)
            )
        elif "rule" in item:
            result["rules"].append(dict(item["rule"]))
    return result


def _validate_family(family: str) -> None:
    """Run the ``nftables._validate_family`` helper.

    Args:
        family (str): The ``family`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if family not in _FAMILIES:
        raise ValueError(f"unsupported nftables family {family!r}")


def _validate_name(value: str, label: str) -> None:
    """Run the ``nftables._validate_name`` helper.

    Args:
        value (str): The ``value`` parameter.
        label (str): The ``label`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not value or "\x00" in value:
        raise ValueError(f"{label} must be non-empty and contain no NUL")


def _scope(family: str | None, table: str | None) -> tuple[str | None, str | None]:
    """Run the ``nftables._scope`` helper.

    Args:
        family (str | None): The ``family`` parameter.
        table (str | None): The ``table`` parameter.
    """
    if family is not None:
        _validate_family(family)
    return family, table


def _matches(key: tuple[str, ...], family: str | None, table: str | None) -> bool:
    """Run the ``nftables._matches`` helper.

    Args:
        key (tuple[str, ...]): The ``key`` parameter.
        family (str | None): The ``family`` parameter.
        table (str | None): The ``table`` parameter.
    """
    return (family is None or key[0] == family) and (
        table is None or key[1] == table
    )


class _NftablesFact:
    """Shared seam and elevated real-transport implementation.

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``Any``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    COMMAND = "nft -j list ruleset || sudo -n nft -j list ruleset"
    SEAM = "nftables_ruleset"
    CATEGORY = ""

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
        return _parse_ruleset(output)[cls.CATEGORY]

    @classmethod
    async def _read(cls, host: Host, *, privileged: bool = False) -> Any:
        state = getattr(host, cls.SEAM, None)
        if state is not None:
            if not privileged and getattr(host, "firewall_reads_denied", False):
                return _DENIED
            return deepcopy(state)
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto("nft -j list ruleset")
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            stdout = await _root_read(host, "nft -j list ruleset")
            if stdout is _DENIED:
                return _DENIED
        return _parse_ruleset(stdout.splitlines())

    @classmethod
    async def process(cls, host: Host) -> Any:
        value = await cls._read(host)
        if value is _DENIED:
            value = await cls._read(host, privileged=True)
            if value is _DENIED:
                value = _empty_ruleset()
        return value if cls.CATEGORY == "ruleset" else value[cls.CATEGORY]


class NftablesRuleset(_NftablesFact):
    """The normalized active nftables ruleset.

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``dict[str, Any]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by
          deduplicating entries.
    """

    CATEGORY = "ruleset"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any]:
        return _parse_ruleset(output)


class NftablesTables(_NftablesFact):
    """Active nftables tables keyed by ``(family, name)``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `family` | <code>str &#124; None</code> | Optional address family (`ip`, `ip6`, `inet`, `arp`, `bridge` or `netdev`) to filter the results to; `None` includes every family. | `None` |

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``dict[tuple[str, str], dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    CATEGORY = "tables"

    @classmethod
    async def process(
        cls, host: Host, family: str | None = None
    ) -> dict[tuple[str, str], dict[str, Any]]:
        tables = await super().process(host)
        return {
            key: value
            for key, value in tables.items()
            if _matches((*key, ""), *_scope(family, None))
        }


class NftablesChains(_NftablesFact):
    """Active chains keyed by ``(family, table, name)``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `family` | <code>str &#124; None</code> | Optional address family (`ip`, `ip6`, `inet`, `arp`, `bridge` or `netdev`) to filter the results to; `None` includes every family. | `None` |
    | `table` | <code>str &#124; None</code> | Optional table name to filter the results to; `None` includes every table. | `None` |

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``dict[tuple[str, str, str], dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    CATEGORY = "chains"

    @classmethod
    async def process(
        cls, host: Host, family: str | None = None, table: str | None = None
    ) -> dict[tuple[str, str, str], dict[str, Any]]:
        chains = await super().process(host)
        return {
            key: value
            for key, value in chains.items()
            if _matches(key, *_scope(family, table))
        }


class NftablesSets(_NftablesFact):
    """Named sets and maps keyed by ``(family, table, name)``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `family` | <code>str &#124; None</code> | Optional address family (`ip`, `ip6`, `inet`, `arp`, `bridge` or `netdev`) to filter the results to; `None` includes every family. | `None` |
    | `table` | <code>str &#124; None</code> | Optional table name to filter the results to; `None` includes every table. | `None` |

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``dict[tuple[str, str, str], dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads. ``parse`` works by
          deduplicating entries.
    """

    CATEGORY = "sets"

    @classmethod
    async def process(
        cls, host: Host, family: str | None = None, table: str | None = None
    ) -> dict[tuple[str, str, str], dict[str, Any]]:
        state = await cls._read(host)
        if state is _DENIED:
            state = await cls._read(host, privileged=True)
            if state is _DENIED:
                state = _empty_ruleset()
        rows = {**state["sets"], **state["maps"]}
        return {
            key: value
            for key, value in rows.items()
            if _matches(key, *_scope(family, table))
        }


class NftablesRules(_NftablesFact):
    """Rules with their handles, expressions and counters.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `family` | <code>str &#124; None</code> | Optional address family (`ip`, `ip6`, `inet`, `arp`, `bridge` or `netdev`) to filter the results to; `None` includes every family. | `None` |
    | `table` | <code>str &#124; None</code> | Optional table name to filter the results to; `None` includes every table. | `None` |
    | `chain` | <code>str &#124; None</code> | Optional chain name to filter the rules to; `None` includes every chain. | `None` |

    **Commands:**

    ```bash
    nft -j list ruleset || sudo -n nft -j list ruleset
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    CATEGORY = "rules"

    @classmethod
    async def process(
        cls,
        host: Host,
        family: str | None = None,
        table: str | None = None,
        chain: str | None = None,
    ) -> list[dict[str, Any]]:
        rules = await super().process(host)
        family, table = _scope(family, table)
        return [
            rule
            for rule in rules
            if (family is None or rule.get("family") == family)
            and (table is None or rule.get("table") == table)
            and (chain is None or rule.get("chain") == chain)
        ]


# --- Operations --------------------------------------------------------------


def _object_scope(family: str, table: str) -> str:
    """Run the ``nftables._object_scope`` helper.

    Args:
        family (str): The ``family`` parameter.
        table (str): The ``table`` parameter.
    """
    _validate_family(family)
    _validate_name(family, "family")
    _validate_name(table, "table")
    return f"{family} {shlex.quote(table)}"


def _nft_transaction_shell(commands: Iterable[str], *, check: bool = False) -> str:
    """Render one atomic nft transaction, self-wrapped for whole-shell elevation.

    Args:
        commands (Iterable[str]): The ``commands`` parameter.
        check (bool, optional): The ``check`` parameter. Defaults to False.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    lines = tuple(commands)
    if not lines:
        raise ValueError("nftables transaction requires at least one command")
    if any("\n" in line or "\r" in line or "\x00" in line for line in lines):
        raise ValueError("nftables transaction commands must be single-line strings")
    check_flag = "-c " if check else ""
    inner = (
        "printf '%s\\n' "
        + " ".join(shlex.quote(line) for line in lines)
        + f" | nft {check_flag}-f -"
    )
    return f"sh -c {shlex.quote(inner)}"


def _rule_comment(rule: dict[str, Any]) -> str | None:
    # ``nft -j list ruleset`` hoists a rule's comment onto the rule object and
    # leaves it out of ``expr``; the expr-level shape is what a transaction this
    # module wrote reads back through the simulated seam. Both are honoured.
    """Run the ``nftables._rule_comment`` helper.

    Args:
        rule (dict[str, Any]): The ``rule`` parameter.
    """
    top = rule.get("comment")
    if isinstance(top, str):
        return top
    for expression in rule.get("expr", []):
        if isinstance(expression.get("comment"), str):
            return expression["comment"]
        match = expression.get("match")
        if match and match.get("left", {}).get("comment") is not None:
            value = match.get("right")
            if isinstance(value, str):
                return value
    return None


def _json_value(value: Any) -> str:
    """Run the ``nftables._json_value`` helper.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, dict):
        if "set" in value:
            return "{ " + ", ".join(sorted(_json_value(v) for v in value["set"])) + " }"
        if "prefix" in value:
            return f"{_json_value(value['prefix']['addr'])}/{value['prefix']['len']}"
        if "concat" in value:
            return " . ".join(_json_value(v) for v in value["concat"])
        return json.dumps(value, sort_keys=True)
    if isinstance(value, list):
        return ", ".join(_json_value(v) for v in value)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, str):
        return value
    return str(value)


def _expression_text(expression: dict[str, Any]) -> str:
    """Render common nft JSON expressions back to nft syntax for exact matching.

    Args:
        expression (dict[str, Any]): The ``expression`` parameter.
    """
    if "match" in expression:
        match = expression["match"]
        left = match["left"]
        operator = match.get("op", "==")
        payload = left.get("payload", {})
        if payload:
            left_text = " ".join(
                part for part in (payload.get("protocol"), payload.get("field")) if part
            )
        else:
            # ``meta`` keys have their own top-level keyword (``iifname``,
            # ``pktmark``) and are matched with the keyword dropped, while a
            # connection-tracking key only parses with it: ``state established``
            # is not a rule, ``ct state established`` is.
            for namespace in ("meta", "ct", "rt"):
                value = left.get(namespace)
                if isinstance(value, dict) and value.get("key"):
                    key = value["key"]
                    left_text = key if namespace == "meta" else f"{namespace} {key}"
                    break
            else:
                left_text = str(left)
        # ``nft -j`` reports a single-value membership test (``ct state
        # established``) with the ``in`` operator, but re-parsing a rendered
        # ``field value`` yields exactly that match again -- echoing the keyword
        # would leave text nft rejects and re-add the rule on every run.
        comparison_operator = "" if operator in ("==", "in") else f" {operator}"
        return f"{left_text}{comparison_operator} {_json_value(match['right'])}"
    for key in ("accept", "drop", "return", "queue", "jump", "goto", "counter"):
        if key in expression:
            if key == "counter":
                value = expression[key]
                name = value.get("name") if isinstance(value, dict) else None
                return "counter" + (f" name {name}" if name else "")
            if key in ("jump", "goto"):
                return f"{key} {expression[key]['target']}"
            return key
    if "limit" in expression:
        value = expression["limit"]
        if isinstance(value, str):
            return f"limit name {value}"
        rate_unit = value.get("rate_unit", "packets")
        unit = "" if rate_unit in ("packet", "packets") else f" {rate_unit}"
        over = "over " if value.get("inv") else ""
        rendered = f"limit rate {over}{value['rate']}{unit}/{value.get('per', 'second')}"
        # The burst count is restated even when nft defaulted it, so that the
        # canonical form of a limit always carries the same five tokens.
        burst = value.get("burst", _LIMIT_DEFAULT_BURST)
        return f"{rendered} burst {burst} packets"
    if "log" in expression:
        value = expression["log"]
        if isinstance(value, str):
            return f"log prefix {_nft_string(value)}"
        parts = ["log"]
        for keyword in _LOG_KEYWORDS:
            if keyword not in value:
                continue
            rendered = (
                _nft_string(str(value[keyword]))
                if keyword == "prefix"
                else _json_value(value[keyword])
            )
            parts.extend((keyword, rendered))
        return " ".join(parts)
    if "not" in expression:
        return f"not {_expression_text(expression['not'])}"
    if "comment" in expression:
        return f"comment {_nft_string(expression['comment'])}"
    return json.dumps(expression, sort_keys=True)


def _normalize_rule(rule: str, *, ignore_comment: bool = False) -> str:
    """Run the ``nftables._normalize_rule`` helper.

    Args:
        rule (str): The ``rule`` parameter.
        ignore_comment (bool, optional): The ``ignore_comment`` parameter. Defaults to False.
    """
    tokens = shlex.split(rule)
    normalized: list[str] = []
    comments: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "==":
            index += 1
            continue
        if token == "meta" and index + 1 < len(tokens):
            # Read back, nft reports only the key name; the optional keyword is
            # dropped so that ``meta l4proto`` and ``l4proto`` are one match.
            index += 1
            continue
        if token == "comment" and index + 1 < len(tokens):
            if not ignore_comment:
                comments.extend((token, tokens[index + 1]))
            index += 2
            continue
        if token == "log":
            # Log keywords take values, and a quoted prefix has to survive the
            # round trip through nft's own double-quoted spelling.
            statements: dict[str, str] = {}
            index += 1
            while index + 1 < len(tokens) and tokens[index] in _LOG_KEYWORDS:
                statements[tokens[index]] = tokens[index + 1]
                index += 2
            normalized.append("log")
            for keyword in _LOG_KEYWORDS:
                if keyword in statements:
                    value = statements[keyword]
                    if value == _LOG_DEFAULTS.get(keyword):
                        continue
                    normalized.append(
                        _nft_string(value) if keyword == "prefix" else value
                    )
            continue
        if token == "counter":
            normalized.append(token)
            index += 1
            if index < len(tokens) and tokens[index] == "name" and index + 1 < len(tokens):
                normalized.extend(("name", tokens[index + 1]))
                index += 2
            elif index + 3 < len(tokens) and tokens[index : index + 4 : 2] == [
                "packets",
                "bytes",
            ]:
                index += 4
            continue
        if token == "rate" and index + 1 < len(tokens):
            # One canonical spelling for every limit: ``rate <amount>/<period>
            # burst <count> packets``. nft accepts the rate either way round and
            # fills the burst in on read-back, so both sides are expanded first.
            rate = tokens[index + 1]
            following = index + 2
            over = False
            if rate == "over" and following < len(tokens):
                over, rate = True, tokens[following]
                following += 1
            if "/" not in rate and following < len(tokens) and "/" in tokens[following]:
                rate += " " + tokens[following]
                following += 1
            if "/" in rate:
                amount, per = rate.split("/", 1)
                amount = amount.strip().removesuffix(" packets")
            else:
                amount, per = rate, "second"
            if per in ("seconds", "secs"):
                per = "second"
            elif per in ("minutes", "mins"):
                per = "minute"
            elif per in ("hours", "hrs"):
                per = "hour"
            burst = _LIMIT_DEFAULT_BURST
            if following + 1 < len(tokens) and tokens[following] == "burst":
                stated = tokens[following + 1]
                if stated.isdigit():
                    burst = int(stated)
                    following += 2
                    if following < len(tokens) and tokens[following] in _BURST_UNITS:
                        following += 1
            prefix = "over " if over else ""
            normalized.extend(
                ("rate", f"{prefix}{amount}/{per}", "burst", str(burst), "packets")
            )
            index = following
            continue
        normalized.append(token)
        index += 1
    text = " ".join([*normalized, *comments])
    return _COMMA_SPACING.sub(", ", text)


def _rules_equal(
    current: dict[str, Any], requested: str, *, ignore_comment: bool = False
) -> bool:
    """Run the ``nftables._rules_equal`` helper.

    Args:
        current (dict[str, Any]): The ``current`` parameter.
        requested (str): The ``requested`` parameter.
        ignore_comment (bool, optional): The ``ignore_comment`` parameter. Defaults to False.
    """
    return _normalize_rule(
        _rule_text(current), ignore_comment=ignore_comment
    ) == _normalize_rule(requested, ignore_comment=ignore_comment)


def _rule_text(rule: dict[str, Any]) -> str:
    """Run the ``nftables._rule_text`` helper.

    Args:
        rule (dict[str, Any]): The ``rule`` parameter.
    """
    if "_requested" in rule:
        return rule["_requested"]
    text = " ".join(
        _expression_text(expression) for expression in rule.get("expr", [])
    )
    comment = rule.get("comment")
    if isinstance(comment, str):
        text = f"{text} {_quoted_comment(comment)}".strip()
    return text


def _quoted_comment(comment: str) -> str:
    """Run the ``nftables._quoted_comment`` helper.

    Args:
        comment (str): The ``comment`` parameter.
    """
    return f"comment {_nft_string(comment)}"


@dataclass(frozen=True)
class NftablesTableCommand(Command):
    """Command descriptor for [`table`][reemote.modules.nftables.nftables.table].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``family``, ``table``, ``present``.
    """
    family: str = "inet"
    table: str = ""
    present: bool = True

    def shell(self) -> str:
        action = "add" if self.present else "delete"
        return f"nft {action} table {_object_scope(self.family, self.table)}"


@dataclass(frozen=True)
class NftablesChainCommand(Command):
    """Command descriptor for [`chain`][reemote.modules.nftables.nftables.chain].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``family``, ``table``, ``name``, ``present``, ``definition``, ``action``.
    """
    family: str = "inet"
    table: str = ""
    name: str = ""
    present: bool = True
    definition: str | None = None
    action: str = "add"

    def shell(self) -> str:
        scope = _object_scope(self.family, self.table)
        if self.action == "policy":
            if not self.definition:
                raise ValueError("policy command requires a definition")
            return _nft_transaction_shell(
                (f"chain {scope} {shlex.quote(self.name)}{self.definition}",)
            )
        if not self.present:
            return f"nft delete chain {scope} {shlex.quote(self.name)}"
        add = f"add chain {scope} {shlex.quote(self.name)}{self.definition or ''}"
        if self.action == "replace":
            return _nft_transaction_shell(
                (f"delete chain {scope} {shlex.quote(self.name)}", add)
            )
        if self.action != "add":
            raise ValueError(f"unsupported chain action {self.action!r}")
        if self.definition:
            return _nft_transaction_shell((add,))
        return f"nft add chain {scope} {shlex.quote(self.name)}"


@dataclass(frozen=True)
class NftablesSetCommand(Command):
    """Command descriptor for [`set`][reemote.modules.nftables.nftables.set].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``family``, ``table``, ``name``, ``present``, ``definition``, ``action``.
    """
    family: str = "inet"
    table: str = ""
    name: str = ""
    present: bool = True
    definition: str | None = None
    action: str = "add"

    def shell(self) -> str:
        scope = _object_scope(self.family, self.table)
        action = "add" if self.present else "delete"
        if self.action == "replace" and self.present:
            return _nft_transaction_shell(
                (
                    f"delete set {scope} {shlex.quote(self.name)}",
                    f"add set {scope} {shlex.quote(self.name)}{self.definition or ''}",
                )
            )
        if self.action not in ("add", "delete"):
            raise ValueError(f"unsupported set action {self.action!r}")
        if self.definition:
            # The definition carries semicolons, so it must travel through the
            # self-wrapped transaction shell rather than a bare nft command.
            return _nft_transaction_shell(
                (f"{action} set {scope} {shlex.quote(self.name)}{self.definition}",)
            )
        return f"nft {action} set {scope} {shlex.quote(self.name)}"


@dataclass(frozen=True)
class NftablesElementsCommand(Command):
    """Command descriptor for [`set_elements`][reemote.modules.nftables.nftables.set_elements].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``family``, ``table``, ``name``, ``add``, ``delete``.
    """
    family: str = "inet"
    table: str = ""
    name: str = ""
    add: tuple[str, ...] = ()
    delete: tuple[str, ...] = ()

    def shell(self) -> str:
        scope = f"{_object_scope(self.family, self.table)} {shlex.quote(self.name)}"
        commands = []
        for action, values in (("add", self.add), ("delete", self.delete)):
            if values:
                elements = ", ".join(values)
                commands.append(f"nft {action} element {scope} {{ {elements} }}")
        if not commands:
            raise ValueError("elements command requires additions or deletions")
        transaction = tuple(command.removeprefix("nft ") for command in commands)
        return _nft_transaction_shell(transaction)


@dataclass(frozen=True)
class NftablesRuleCommand(Command):
    """Command descriptor for [`rule`][reemote.modules.nftables.nftables.rule].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``family``, ``table``, ``chain``, ``action``, ``rule``, ``handle``, ``comment``,
      ``handles``, ``insert``.
    """
    family: str = "inet"
    table: str = ""
    chain: str = ""
    action: str = "add"
    rule: str = ""
    handle: int | None = None
    comment: str | None = None
    handles: tuple[int, ...] = ()
    insert: bool = False

    def shell(self) -> str:
        scope = f"{_object_scope(self.family, self.table)} {shlex.quote(self.chain)}"
        if self.action == "delete":
            if self.handle is None:
                raise ValueError("deleting a rule requires its handle")
            return f"nft delete rule {scope} handle {self.handle}"
        if self.action not in ("add", "insert", "replace"):
            raise ValueError(f"unsupported rule action {self.action!r}")
        verb = "insert" if self.action == "insert" or self.insert else "add"
        add = f"{verb} rule {scope} {self.rule}"
        if self.action == "replace":
            if not self.handles:
                raise ValueError("replacing a rule requires at least one handle")
            deletes = tuple(
                f"delete rule {scope} handle {handle}" for handle in self.handles
            )
            return _nft_transaction_shell((*deletes, add))
        return _nft_transaction_shell((add,))


@dataclass(frozen=True)
class NftablesRulesetCommand(Command):
    """Command descriptor for [`ruleset`][reemote.modules.nftables.nftables.ruleset].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``ruleset``, ``src``, ``flush``, ``validate``.
    """
    ruleset: str | None = None
    src: str | None = None
    flush: bool = False
    validate: bool = True

    def shell(self) -> str:
        if (self.ruleset is None) == (self.src is None):
            raise ValueError("exactly one of ruleset or src is required")
        text = self.ruleset or ""
        if self.flush:
            text = "flush ruleset\n" + text
        if self.src is not None:
            source = shlex.quote(self.src)
            if self.flush:
                check = "-c " if self.validate else ""
                inner = (
                    "{ printf '%s\\n' 'flush ruleset'; cat "
                    + source
                    + f"; }} | nft {check}-f -"
                )
                return f"sh -c {shlex.quote(inner)}"
            check = "-c " if self.validate else ""
            return f"nft {check}-f {source}"
        check = "-c " if self.validate else ""
        inner = f"printf '%s\\n' {shlex.quote(text)} | nft {check}-f -"
        return f"sh -c {shlex.quote(inner)}"


async def table(
    ctx: OpContext,
    table_name: str,
    family: str = "inet",
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an nftables table exists or is absent.

    Args:
        ctx (OpContext): Execution context for the operation.
        table_name (str): Table name.
        family (str, optional): Address family. Defaults to 'inet'.
        present (bool, optional): Whether the table should exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated nftables table command.

    Descriptor types yielded on changes: ``NftablesTableCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NftablesTables`][reemote.modules.nftables.nftables.NftablesTables].
        Early-return gates skip yielding when ``exists == present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``NftablesTableCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    _object_scope(family, table_name)
    tables = await ctx.facts.get(NftablesTables, family=family)
    key = (family, table_name)
    exists = key in tables
    if exists == present:
        ctx.reason = f"table {family} {table_name} already {'present' if present else 'absent'}"
        return
    ctx.changed = True
    ctx.reason = f"table {family} {table_name} {'present, will remove' if exists else 'absent, will create'}"
    yield NftablesTableCommand(family=family, table=table_name, present=present)


def _priority_value(priority: int | str) -> int | str:
    """Run the ``nftables._priority_value`` helper.

    Args:
        priority (int | str): The ``priority`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if isinstance(priority, int):
        return priority
    try:
        return int(priority)
    except ValueError:
        if priority in _PRIORITIES:
            return _PRIORITIES[priority]
        raise ValueError(f"unsupported nftables priority {priority!r}") from None


def _validate_policy(policy: str | None) -> None:
    """Run the ``nftables._validate_policy`` helper.

    Args:
        policy (str | None): The ``policy`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if policy is not None and policy not in ("accept", "drop"):
        raise ValueError(f"unsupported nftables policy {policy!r}")


def _chain_definition(
    chain_type: str | None,
    hook: str | None,
    priority: int | str | None,
    policy: str | None,
) -> str:
    """Run the ``nftables._chain_definition`` helper.

    Args:
        chain_type (str | None): The ``chain_type`` parameter.
        hook (str | None): The ``hook`` parameter.
        priority (int | str | None): The ``priority`` parameter.
        policy (str | None): The ``policy`` parameter.
    """
    parts = []
    if chain_type is not None:
        parts.append(f"type {shlex.quote(chain_type)}")
    if hook is not None:
        parts.append(f"hook {shlex.quote(hook)}")
    if priority is not None:
        parts.append(f"priority {_priority_value(priority)};")
    if policy is not None:
        _validate_policy(policy)
        parts.append(f"policy {shlex.quote(policy)};")
    if not parts:
        return ""
    return " { " + " ".join(parts) + " }"


def _chain_state(
    current: dict[str, Any],
    chain_type: str | None,
    hook: str | None,
    priority: int | str | None,
    policy: str | None,
) -> bool:
    """Run the ``nftables._chain_state`` helper.

    Args:
        current (dict[str, Any]): The ``current`` parameter.
        chain_type (str | None): The ``chain_type`` parameter.
        hook (str | None): The ``hook`` parameter.
        priority (int | str | None): The ``priority`` parameter.
        policy (str | None): The ``policy`` parameter.
    """
    requested_priority = _priority_value(priority) if priority is not None else None
    current_priority = current.get("priority", current.get("prio"))
    if requested_priority is not None and current_priority is not None:
        try:
            current_priority = int(current_priority)
        except (TypeError, ValueError):
            current_priority = _priority_value(str(current_priority))
    return (
        (chain_type is None or current.get("type") == chain_type)
        and (hook is None or current.get("hook") == hook)
        and (
            requested_priority is None
            or current_priority == requested_priority
        )
        and (policy is None or current.get("policy") == policy)
    )


async def chain(
    ctx: OpContext,
    chain_name: str,
    table: str,
    family: str = "inet",
    chain_type: str | None = None,
    hook: str | None = None,
    priority: int | str | None = None,
    policy: str | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an nftables chain has the requested base-chain settings.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain_name (str): Chain name.
        table (str): Containing table name.
        family (str, optional): Address family. Defaults to 'inet'.
        chain_type (str | None, optional): Chain type, such as "filter". Defaults to
            None.
        hook (str | None, optional): Base-chain hook, such as "input". Defaults to
            None.
        priority (int | str | None, optional): Hook priority or named priority.
            Defaults to None.
        policy (str | None, optional): Base-chain policy. Defaults to None.
        present (bool, optional): Whether the chain should exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated chain command, or one atomic replacement when its binding differs.

    Descriptor types yielded on changes: ``NftablesChainCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NftablesChains`][reemote.modules.nftables.nftables.NftablesChains].
        Early-return gates skip yielding when ``not present`` or ``current is None`` or ``policy is not None and binding_matches and (current.get('policy') != policy)`` or ``_chain_state(current, chain_type, hook, priority, policy)``
          holds, leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``NftablesChainCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    _object_scope(family, table)
    _validate_name(chain_name, "chain_name")
    if (chain_type is None) != (hook is None):
        raise ValueError("chain_type and hook must be supplied together")
    if priority is not None:
        _priority_value(priority)
    _validate_policy(policy)
    definition = _chain_definition(chain_type, hook, priority, policy)
    chains = await ctx.facts.get(NftablesChains, family=family, table=table)
    current = chains.get((family, table, chain_name))
    if not present:
        if current is None:
            ctx.reason = f"chain {chain_name} already absent"
            return
        ctx.changed = True
        ctx.reason = f"chain {chain_name} present, will remove"
        yield NftablesChainCommand(family, table, chain_name, present=False)
        return
    if current is None:
        ctx.changed = True
        ctx.reason = f"chain {chain_name} absent, will create"
        yield NftablesChainCommand(family, table, chain_name, definition=definition)
        return
    current_priority = current.get("priority", current.get("prio"))
    priority_matches = priority is None
    if priority is not None and current_priority is not None:
        try:
            priority_matches = _priority_value(priority) == int(current_priority)
        except (TypeError, ValueError):
            priority_matches = False
    binding_matches = (
        (chain_type is None or current.get("type") == chain_type)
        and (hook is None or current.get("hook") == hook)
        and priority_matches
    )
    if policy is not None and binding_matches and current.get("policy") != policy:
        ctx.changed = True
        ctx.reason = f"chain {chain_name} policy differs, will update"
        yield NftablesChainCommand(
            family,
            table,
            chain_name,
            definition=_chain_definition(None, None, None, policy),
            action="policy",
        )
        return
    if _chain_state(current, chain_type, hook, priority, policy):
        ctx.reason = f"chain {chain_name} already in requested state"
        return
    ctx.changed = True
    ctx.reason = f"chain {chain_name} settings differ, will atomically replace"
    yield NftablesChainCommand(
        family, table, chain_name, definition=definition, action="replace"
    )


def _set_definition(set_type: str, flags: tuple[str, ...], timeout: str | None) -> str:
    # Every clause of an inline set block is its own nft statement, so each one
    # has to be semicolon-terminated or nft stops parsing at the next keyword.
    """Run the ``nftables._set_definition`` helper.

    Args:
        set_type (str): The ``set_type`` parameter.
        flags (tuple[str, ...]): The ``flags`` parameter.
        timeout (str | None): The ``timeout`` parameter.
    """
    parts = [f"type {shlex.quote(set_type)};"]
    if flags:
        parts.append("flags " + ", ".join(shlex.quote(flag) for flag in flags) + ";")
    if timeout is not None:
        parts.append(f"timeout {shlex.quote(timeout)};")
    return " { " + " ".join(parts) + " }"


async def set(
    ctx: OpContext,
    set_name: str,
    table: str,
    family: str = "inet",
    set_type: str = "ipv4_addr",
    flags: tuple[str, ...] = (),
    timeout: str | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a named nftables set exists with the requested definition.

    Args:
        ctx (OpContext): Execution context for the operation.
        set_name (str): Set name.
        table (str): Containing table name.
        family (str, optional): Address family. Defaults to 'inet'.
        set_type (str, optional): Element type, such as "ipv4_addr". Defaults to
            'ipv4_addr'.
        flags (tuple[str, ...], optional): Set flags, such as ("interval",).
            Defaults to ().
        timeout (str | None, optional): Default element timeout. Defaults to None.
        present (bool, optional): Whether the set should exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated set command, or one atomic replacement when its definition differs.

    Descriptor types yielded on changes: ``NftablesSetCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NftablesSets`][reemote.modules.nftables.nftables.NftablesSets].
        Early-return gates skip yielding when ``not present`` or ``current is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``NftablesSetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    _object_scope(family, table)
    _validate_name(set_name, "set_name")
    _validate_name(set_type, "set_type")
    definition = _set_definition(set_type, tuple(flags), timeout)
    sets = await ctx.facts.get(NftablesSets, family=family, table=table)
    current = sets.get((family, table, set_name))
    if not present:
        if current is None:
            ctx.reason = f"set {set_name} already absent"
            return
        ctx.changed = True
        ctx.reason = f"set {set_name} present, will remove"
        yield NftablesSetCommand(family, table, set_name, present=False)
        return
    if current is not None and (
        current.get("_definition") == definition
        or (
            current.get("set_type") == set_type
            and current.get("flags", []) == list(flags)
            and str(current.get("timeout")) == str(timeout)
        )
    ):
        ctx.reason = f"set {set_name} already in requested state"
        return
    if current is not None:
        ctx.changed = True
        ctx.reason = f"set {set_name} definition differs, will atomically replace"
        yield NftablesSetCommand(
            family, table, set_name, definition=definition, action="replace"
        )
    else:
        ctx.changed = True
        ctx.reason = f"set {set_name} absent, will create"
        yield NftablesSetCommand(family, table, set_name, definition=definition)


async def set_elements(
    ctx: OpContext,
    set_name: str,
    table: str,
    elements: tuple[str, ...],
    family: str = "inet",
    exclusive: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure the requested elements belong to an nftables set.

    Args:
        ctx (OpContext): Execution context for the operation.
        set_name (str): Existing set name.
        table (str): Containing table name.
        elements (tuple[str, ...]): Element expressions.
        family (str, optional): Address family. Defaults to 'inet'.
        exclusive (bool, optional): Remove elements not requested. Defaults to
            False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    One atomic batched add/delete element transaction when membership differs.

    Descriptor types yielded on changes: ``NftablesElementsCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NftablesSets`][reemote.modules.nftables.nftables.NftablesSets].
        Early-return gates skip yielding when ``not additions and (not deletions)`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``NftablesElementsCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    _object_scope(family, table)
    _validate_name(set_name, "set_name")
    for element in elements:
        if not element.strip():
            raise ValueError("elements must be non-empty nft expressions")
        if any(marker in element for marker in ("\x00", "\n", "\r")):
            raise ValueError("elements must be single-line nft expressions")
    requested = {_normalize_element_text(element): element for element in elements}
    wanted = {*requested}
    sets = await ctx.facts.get(NftablesSets, family=family, table=table)
    current = sets.get((family, table, set_name))
    if current is None:
        additions = tuple(sorted(requested.values()))
        deletions: tuple[str, ...] = ()
    else:
        existing = {_element_text(element): element for element in current.get("elements", [])}
        additions = tuple(sorted(requested[value] for value in wanted - {*existing}))
        deletions = tuple(sorted(existing[value] for value in {*existing} - wanted)) if exclusive else ()
    if not additions and not deletions:
        ctx.reason = f"set {set_name} already has the requested elements"
        return
    ctx.changed = True
    ctx.reason = f"set {set_name} membership differs, will add {len(additions)} and delete {len(deletions)}"
    yield NftablesElementsCommand(family, table, set_name, additions, deletions)


async def rule(
    ctx: OpContext,
    chain: str,
    table: str,
    rule: str,
    family: str = "inet",
    comment: str | None = None,
    position: str = "append",
    handle: int | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a rule is present or absent in an nftables chain.

    Args:
        ctx (OpContext): Execution context for the operation.
        chain (str): Chain name.
        table (str): Containing table name.
        rule (str): nft rule expression, without the leading ``nft`` command.
        family (str, optional): Address family. Defaults to 'inet'.
        comment (str | None, optional): Ownership comment used for matching.
            Defaults to None.
        position (str, optional): "append" or "insert". Defaults to 'append'.
        handle (int | None, optional): Delete only this handle when absent. Defaults
            to None.
        present (bool, optional): Whether the rule should exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Rule mutation; a changed rule is atomically replaced.

    Descriptor types yielded on changes: ``NftablesRuleCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NftablesRules`][reemote.modules.nftables.nftables.NftablesRules].
        Early-return gates skip yielding when ``not present`` or ``len(matched) == 1 and _rules_equal(matched[0], full_rule, ignore_comment=comment is not None)`` or ``matched`` or ``not matched``
          holds, leaving ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``rule already absent``; ``rule already present``;
          ``rule absent or changed, will reconcile``), and ``ctx.changed`` tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``NftablesRuleCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    _object_scope(family, table)
    _validate_name(chain, "chain")
    if position not in ("append", "insert"):
        raise ValueError('position must be "append" or "insert"')
    if not rule.strip():
        raise ValueError("rule must be non-empty")
    rules = await ctx.facts.get(NftablesRules, family=family, table=table, chain=chain)
    if comment is not None:
        matched = [item for item in rules if _rule_comment(item) == comment]
        full_rule = rule if _quoted_comment(comment) in rule else f"{rule} {_quoted_comment(comment)}"
    else:
        matched = [
            item
            for item in rules
            if _rules_equal(item, rule, ignore_comment=comment is not None)
        ]
        full_rule = rule
    if handle is not None:
        matched = [item for item in matched if item.get("handle") == handle]
    if not present:
        if not matched:
            ctx.reason = "rule already absent"
            return
        ctx.changed = True
        ctx.reason = f"{len(matched)} matching rule(s) present, will remove"
        for item in matched:
            yield NftablesRuleCommand(
                family, table, chain, "delete", handle=int(item["handle"])
            )
        return
    if len(matched) == 1 and _rules_equal(
        matched[0], full_rule, ignore_comment=comment is not None
    ):
        ctx.reason = "rule already present"
        return
    ctx.changed = True
    ctx.reason = "rule absent or changed, will reconcile"
    action = "insert" if position == "insert" else "add"
    if matched:
        yield NftablesRuleCommand(
            family,
            table,
            chain,
            "replace",
            full_rule,
            comment=comment,
            handles=tuple(int(item["handle"]) for item in matched),
            insert=position == "insert",
        )
        return
    yield NftablesRuleCommand(family, table, chain, action, full_rule, comment=comment)


async def ruleset(
    ctx: OpContext,
    ruleset: str | None = None,
    src: str | None = None,
    flush: bool = False,
    validate: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Validate and atomically load a complete nftables ruleset.

    Args:
        ctx (OpContext): Execution context for the operation.
        ruleset (str | None, optional): Inline ruleset text. Defaults to None.
        src (str | None, optional): Host-side ruleset path. Defaults to None.
        flush (bool, optional): Prepend ``flush ruleset``. Defaults to False.
        validate (bool, optional): Use ``nft -c`` before loading. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    flush ruleset
    nft -c
    ```

    Validation and/or atomic load command, always.

    Descriptor types yielded on changes: ``NftablesRulesetCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``will atomically load the requested ruleset``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``NftablesRulesetCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """
    if (ruleset is None) == (src is None):
        raise ValueError("exactly one of ruleset or src is required")
    if src is not None:
        _validate_name(src, "src")
    ctx.changed = True
    ctx.reason = "will atomically load the requested ruleset"
    if validate:
        yield NftablesRulesetCommand(ruleset, src, flush, True)
    yield NftablesRulesetCommand(ruleset, src, flush, False)


__all__ = [
    "NftablesChainCommand",
    "NftablesChains",
    "NftablesElementsCommand",
    "NftablesRuleCommand",
    "NftablesRules",
    "NftablesRuleset",
    "NftablesRulesetCommand",
    "NftablesSetCommand",
    "NftablesSets",
    "NftablesTableCommand",
    "chain",
    "rule",
    "ruleset",
    "set",
    "set_elements",
    "table",
]
