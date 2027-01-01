# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``crontab`` module: facts and operations in one source.
#
# This namespace is the canonical home for everything crontab. ``Crontab``
# reads the invoking user's whole table and ``CrontabEntries`` parses it into
# structured entries; ``crontab`` manages one entry in that table. ``CronFile``,
# ``CronFileEntries`` and ``CronFiles`` provide raw and structured reads of
# system cron files, including the required user column, while ``cron_file``
# manages one entry in such a file. Both operations key entries by command (and
# user for system files) or by a ``cron_name`` marker comment.
#
# Like the ``sysctl`` namespace, writes follow the spool-and-install pattern:
# read the current text through a fact, apply a pure control-side keyed edit
# that preserves unrelated lines, scp-spool the result to a deterministic
# ``/tmp`` path, then install it with an elevated ``sh -c`` and remove the spool.
#
# Like every namespace this one imports nothing from its siblings. User-table facts read
# the ``crontab_text``/``elevated_crontab_text`` SimulatedHost stores; system-file facts
# read the shared ``remote_files`` store. The two user-table stores keep elevated and
# login-user reads faithful to their real identities (), while the shared file store
# makes a simulated system-file install visible immediately through every companion
# fact.

import hashlib
import io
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

#: Marker comment prefix naming an entry (pyinfra's ``# pyinfra-name=`` is
#: reemote's own ``# reemote-name=``), used as the ``cron_name`` identity.
NAME_MARKER = "# reemote-name="


def _try_int(value: str | int) -> int | str:
    """``int()`` that returns its input unchanged on failure.

    Args:
        value (str | int): The ``value`` parameter.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _comma_sep(value: Any) -> Any:
    """Join a list/tuple schedule field with commas; leave a scalar alone.

    accept an int, a cron string or a list of either; a list becomes the
      comma-separated cron field.

    Args:
        value (Any): The ``value`` parameter.
    """
    if isinstance(value, (list, tuple)):
        return ",".join(f"{v}" for v in value)
    return value


def _schedule_value(value: Any) -> str:
    """One schedule field as its file spelling, ``*`` for an unset field.

    Args:
        value (Any): The ``value`` parameter.
    """
    if value is None or value == "":
        return "*"
    return str(_comma_sep(value))


def _desired_fields(
    minute: Any,
    hour: Any,
    day_of_month: Any,
    month: Any,
    day_of_week: Any,
    special_time: str | None,
) -> dict[str, str | None]:
    """Normalize the desired schedule into the comparison shape.

    With ``special_time`` set the five fields are ``None``; otherwise every unset field defaults
      to ``*``.

    Args:
        minute (Any): The ``minute`` parameter.
        hour (Any): The ``hour`` parameter.
        day_of_month (Any): The ``day_of_month`` parameter.
        month (Any): The ``month`` parameter.
        day_of_week (Any): The ``day_of_week`` parameter.
        special_time (str | None): The ``special_time`` parameter.
    """
    if special_time:
        return {
            "special_time": str(special_time),
            "minute": None,
            "hour": None,
            "day_of_month": None,
            "month": None,
            "day_of_week": None,
        }
    return {
        "special_time": None,
        "minute": _schedule_value(minute),
        "hour": _schedule_value(hour),
        "day_of_month": _schedule_value(day_of_month),
        "month": _schedule_value(month),
        "day_of_week": _schedule_value(day_of_week),
    }


def _render(fields: dict[str, str | None], command: str) -> str:
    """Render one crontab schedule line (without any name-comment prefix).

    Args:
        fields (dict[str, str | None]): The ``fields`` parameter.
        command (str): The ``command`` parameter.
    """
    if fields["special_time"]:
        return f"{fields['special_time']} {command}"
    return (
        f"{fields['minute']} {fields['hour']} {fields['day_of_month']} "
        f"{fields['month']} {fields['day_of_week']} {command}"
    )


def _parse_line(line: str) -> dict[str, str | None] | None:
    """Parse one crontab line into its schedule fields, or None.

    Blank lines, comments and env assignments (``NAME=value`` with no fifth field) are not
      schedule entries and return None -- the operation preserves them untouched. A
      ``@``-prefixed line is a special-time entry; anything else needs the five
      schedule fields plus a command.

    Args:
        line (str): The ``line`` parameter.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if stripped.startswith("@"):
        parts = stripped.split(None, 1)
        if len(parts) < 2:
            return None
        return {
            "special_time": parts[0],
            "minute": None,
            "hour": None,
            "day_of_month": None,
            "month": None,
            "day_of_week": None,
            "command": parts[1],
        }
    parts = stripped.split(None, 5)
    if len(parts) < 6:
        return None
    minute, hour, day_of_month, month, day_of_week, command = parts
    return {
        "special_time": None,
        "minute": minute,
        "hour": hour,
        "day_of_month": day_of_month,
        "month": month,
        "day_of_week": day_of_week,
        "command": command,
    }


def _parse_cron_file_line(line: str) -> dict[str, str | None] | None:
    """Parse one system-cron line, including its required user field.

    System cron files use the same five schedule fields as a user crontab, followed by
      a user and then the command. Special-time entries likewise carry ``@nickname user command``.
      Environment assignments and malformed lines return None, exactly like the
      user-crontab parser.

    Args:
        line (str): The ``line`` parameter.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or ENV_REGEX.match(stripped):
        return None
    if stripped.startswith("@"):
        parts = stripped.split(None, 2)
        if len(parts) < 3:
            return None
        special_time, user, command = parts
        return {
            "special_time": special_time,
            "minute": None,
            "hour": None,
            "day_of_month": None,
            "month": None,
            "day_of_week": None,
            "user": user,
            "command": command,
        }
    parts = stripped.split(None, 6)
    if len(parts) < 7:
        return None
    minute, hour, day_of_month, month, day_of_week, user, command = parts
    return {
        "special_time": None,
        "minute": minute,
        "hour": hour,
        "day_of_month": day_of_month,
        "month": month,
        "day_of_week": day_of_week,
        "user": user,
        "command": command,
    }


def _fields_differ(existing: dict[str, str | None], desired: dict[str, str | None]) -> bool:
    """Whether an entry's schedule differs from the desired one.

    Fields compare through ``_try_int`` (so a stored ``5`` equals a desired
      ``05``/``5``) and the special-time nickname compares as text.

    Args:
        existing (dict[str, str | None]): The ``existing`` parameter.
        desired (dict[str, str | None]): The ``desired`` parameter.
    """
    for key in ("special_time", "minute", "hour", "day_of_month", "month", "day_of_week"):
        existing_value = existing.get(key)
        desired_value = desired.get(key)
        left = _try_int(existing_value) if existing_value is not None else None
        right = _try_int(desired_value) if desired_value is not None else None
        if left != right:
            return True
    return False


def _find_entry(
    lines: list[str], command: str, cron_name: str | None
) -> tuple[int, int | None, dict[str, str | None]] | None:
    """Locate the entry this operation manages, or None when it is absent.

    With a ``cron_name`` the entry is matched by its marker comment (a line ``NAME_MARKER + cron_name``
      preceding it); without one, by the exact command. Returns the entry line index,
      the index of its marker comment (None when it has one), and the parsed fields.

    Args:
        lines (list[str]): The ``lines`` parameter.
        command (str): The ``command`` parameter.
        cron_name (str | None): The ``cron_name`` parameter.
    """
    name_comment = f"{NAME_MARKER}{cron_name}" if cron_name is not None else None
    pending: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            pending.append((idx, stripped))
            continue
        parsed = _parse_line(line)
        if parsed is not None:
            if name_comment is not None:
                match = next((ci for ci, text in pending if text == name_comment), None)
                if match is not None:
                    return idx, match, parsed
            elif parsed["command"] == command:
                return idx, None, parsed
        pending = []
    return None


def _join(lines: list[str]) -> str:
    """Rejoin entry lines, ending in exactly one trailing newline (or empty).

    Args:
        lines (list[str]): The ``lines`` parameter.
    """
    return "\n".join(lines) + "\n" if lines else ""


# crontab(5) environment line: ``NAME[ ]=[ ]value`` -- the name may be a bare
# identifier or a quoted one, and pyinfra's parser (which this mirrors)
# accepts optional spaces around ``=`` and lowercase names, so an env line is
# told apart from a schedule line by this shape, not by a name whitelist.
ENV_REGEX = re.compile(
    r"""
    ^\s*
    (
        "[^"]*"                         # "quoted name"
      | '[^']*'                         # 'quoted name'
      | [A-Za-z_][A-Za-z0-9_]*          # bare identifier
    )
    \s*=
    """,
    re.VERBOSE,
)


def _edit_crontab(
    text: str,
    *,
    command: str,
    present: bool,
    cron_name: str | None,
    desired: dict[str, str | None],
) -> tuple[str, bool, str]:
    """Add, update or remove one entry in the crontab ``text``.

    The pure, control-side transform the operation runs: it returns ``(new_text, changed, reason)``. Every
      unrelated line (blank lines, comments, other entries and env assignments) is
      preserved, the same keyed-edit guarantee as ``sysctl._edit_conf``. When the entry is already in
      the desired state the text is returned unchanged with ``changed`` False, so the
      operation is idempotent.

    Args:
        text (str): The ``text`` parameter.
        command (str): The ``command`` parameter.
        present (bool): The ``present`` parameter.
        cron_name (str | None): The ``cron_name`` parameter.
        desired (dict[str, str | None]): The ``desired`` parameter.
    """
    lines = text.splitlines()
    found = _find_entry(lines, command, cron_name)

    if not present:
        if found is None:
            return text, False, f"crontab entry {command} already absent"
        idx, comment_idx, _parsed = found
        for i in sorted({idx, comment_idx} - {None}, reverse=True):
            del lines[i]
        new_text = _join(lines)
        # Blank separator lines left behind when the last entry is removed are
        # not table content: an otherwise empty table serializes to "".
        return (
            new_text if new_text.strip() else "",
            True,
            f"crontab entry {command} present, will remove",
        )

    line_text = _render(desired, command)
    if found is None:
        if lines and lines[-1].strip():
            lines.append("")
        if cron_name is not None:
            lines.append(f"{NAME_MARKER}{cron_name}")
        lines.append(line_text)
        return _join(lines), True, f"crontab entry {command} absent, will add"

    idx, comment_idx, parsed = found
    command_differs = parsed["command"] != command
    comment_differs = (comment_idx is not None) != (cron_name is not None)
    if not (_fields_differ(parsed, desired) or command_differs or comment_differs):
        return text, False, f"crontab entry {command} already up to date"

    lines[idx] = line_text
    if cron_name is not None and comment_idx is None:
        lines.insert(idx, f"{NAME_MARKER}{cron_name}")
    elif cron_name is None and comment_idx is not None:
        del lines[comment_idx]
    return _join(lines), True, f"crontab entry {command} schedule differs, will update"


# --- Facts -------------------------------------------------------------------


class Crontab:
    """The raw text of the invoking user's crontab (``""`` when they have none).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    crontab -l 2>/dev/null || true
    sudo crontab -l 2>/dev/null || true    # flagged sudo/su/doas
    ```

    **Returns:**

    ``str``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The single read of the namespace. ``2>/dev/null || true`` swallows both a missing crontab
          (``crontab -l`` exits 1 and prints to stderr) and a missing binary, so an empty table
          reads as ``""``.
        Which table that is follows the *caller's* identity, so the read takes the
          request's escalation flags: an elevated request installs into root's table
          with ``sudo crontab <spool>`` and must therefore read root's table, the same ``run_shell_privileged`` channel
          the firewall, ufw and [`files.FileContents`][reemote.modules.files.files.FileContents] elevated reads ride. The flags are not a ``user=``
          parameter in disguise -- the run-as user still comes only from the inventory
          ``privilege`` data. Because ``sudo`` execs its command directly, the trailing ``2>/dev/null || true``
          stays in the *login* shell and only ``crontab -l`` is elevated, which is exactly the
          split wanted here (the [`files.FileContents`][reemote.modules.files.files.FileContents] self-wrap is needed for a compound whose
          payload must run elevated; this one's payload is a single simple command).
        The ``crontab_text``/``elevated_crontab_text`` SimulatedHost seams are those two whole-table stores: the
          matching fact reads one, the ``crontab`` operation's install mutator writes the
          one its request elevates to, so a simulated install reads back immediately and
          a repeat is a no-op -- offline as well as over SSH.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # The single read of the namespace, mirroring ``sysctl.SysctlFile``'s
    # raw-text model (rather than pyinfra's structured ``CrontabFile``): the
    # operation parses the text itself, so an unpreservable reformat is
    # impossible and env/comment lines round-trip untouched. ``2>/dev/null ||
    # true`` swallows both a missing crontab (``crontab -l`` exits 1 and prints
    # to stderr) and a missing binary, so an empty table reads as ``""``.
    #
    # Which table that is follows the *caller's* identity, so the read takes the
    # request's escalation flags (issue #86): an elevated request installs into
    # root's table with ``sudo crontab <spool>`` and must therefore read root's
    # table, the same ``run_shell_privileged`` channel the firewall, ufw and
    # ``files.FileContents`` elevated reads ride. The flags are not a ``user=``
    # parameter in disguise -- the run-as user still comes only from the
    # inventory ``privilege`` data. Because ``sudo`` execs its command directly,
    # the trailing ``2>/dev/null || true`` stays in the *login* shell and only
    # ``crontab -l`` is elevated, which is exactly the split wanted here (the
    # ``files.FileContents`` self-wrap is needed for a compound whose payload
    # must run elevated; this one's payload is a single simple command).
    #
    # The ``crontab_text``/``elevated_crontab_text`` SimulatedHost seams are
    # those two whole-table stores: the matching fact reads one, the
    # ``crontab`` operation's install mutator writes the one its request
    # elevates to, so a simulated install reads back immediately and a repeat is
    # a no-op -- offline as well as over SSH.

    #: Shell listing the invoking user's crontab over SSH (empty output for a
    #: user with no crontab, since the exit is swallowed). Wrapped by
    #: ``run_shell_privileged`` when the read is flagged.
    COMMAND = "crontab -l 2>/dev/null || true"

    @classmethod
    def command(cls) -> str:
        """Shell dumping the invoking user's crontab (the empty string if none).

        """
        return cls.COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> str:
        """Join the listed lines back into the whole-table text.

        Pure and testable; a trailing newline is added when there is content.
        """
        lines = list(output)
        return _join(lines)

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        # One identity per flag set: an elevated read answers from (or runs as)
        # the table the matching install will write, never the login user's.
        elevated = sudo or su or doas
        seam = "elevated_crontab_text" if elevated else "crontab_text"
        text = getattr(host, seam, None)
        if text is not None:
            # SimulatedHost seam: the whole-table text as a plain str.
            return text
        # Real transport: the crontab listing over asyncssh, as the identity the
        # request will install as. ``|| true`` keeps the exit at 0, so a user
        # with no crontab still reads ""; a rejected credential therefore
        # surfaces on the install command, which is not swallowed.
        if elevated:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return stdout


class CrontabEntry(TypedDict):
    """``CrontabEntry`` response fields.

    Returned by [`CrontabEntries`][reemote.modules.crontab.crontab.CrontabEntries].

    Attributes:
        command (str): The command the entry runs, rest of the line verbatim;
            ``""`` for an environment line.
        env (str): The whole ``NAME=value`` line verbatim (spaces around ``=`` included)
            for an environment line; ``""`` otherwise.
        minute (str | int): The minute field, digits int-normalized (``0`` not
            ``"00"``); ``""`` for a special-time entry or an environment line.
        hour (str | int): The hour field, digits int-normalized; ``""`` for a
            special-time entry or an environment line.
        day_of_month (str | int): The day-of-month field, digits int-normalized;
            ``""`` for a special-time entry or an environment line.
        month (str | int): The month field, digits int-normalized; ``""`` for a
            special-time entry or an environment line.
        day_of_week (str | int): The day-of-week field, digits int-normalized;
            ``""`` for a special-time entry or an environment line.
        special_time (str): The ``@``-prefixed nickname (``"@reboot"``, ``"@daily"``, ...)
            for a special-time entry; ``""`` otherwise.
        comments (list[str]): The comment (and blank) lines immediately preceding
            the entry, in file order; ``[]`` when the entry has none.

    Note: Implementation details
        One parsed crontab line -- the shared entry of [`CrontabEntries`][reemote.modules.crontab.crontab.CrontabEntries]. A TypedDict rather
          than a class instance (the ``ApkPackageVersion`` rationale): entries are ordinary dicts, so
          equality against a literal dict works and ``json.dumps`` serializes them directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One parsed crontab line -- the shared entry of ``CrontabEntries``. A
    # TypedDict rather than a class instance (the ``ApkPackageVersion``
    # rationale): entries are ordinary dicts, so equality against a literal
    # dict works and ``json.dumps`` serializes them directly. pyinfra's
    # ``CrontabDict`` marks every field ``NotRequired``; the total form here
    # spells an inapplicable field as the empty value (``""`` / ``[]``)
    # instead of omitting the key, so callers never guess which keys a line
    # kind carried.

    command: str
    env: str
    minute: str | int
    hour: str | int
    day_of_month: str | int
    month: str | int
    day_of_week: str | int
    special_time: str
    comments: list[str]


# The total-entry base every line kind starts from: all nine fields at their
# empty value, with the kind's own fields overridden on top.
EMPTY_ENTRY: CrontabEntry = {
    "command": "",
    "env": "",
    "minute": "",
    "hour": "",
    "day_of_month": "",
    "month": "",
    "day_of_week": "",
    "special_time": "",
    "comments": [],
}


class CrontabEntries:
    """The invoking user's crontab, parsed into one entry per line.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    crontab -l 2>/dev/null || true
    sudo crontab -l 2>/dev/null || true    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[CrontabEntry]``

    ::: reemote.modules.crontab.crontab.CrontabEntry
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        An empty or absent crontab reads as ``[]``.

        Transport uses fact composition over sibling reads. ``parse`` works by matching
          rows with ``ENV_REGEX``.
    """

    # Mirrors pyinfra's ``crontab.Crontab`` (whose documented example result
    # its pytests reuse verbatim): every table line becomes one
    # ``CrontabEntry`` -- schedule lines carry the five fields with digits
    # int-normalized through ``_try_int`` (pyinfra's own ``try_int``),
    # ``@nickname`` lines carry ``special_time``, ``NAME=value`` lines carry
    # ``env`` (issue #979's crash fix), and the comment/blank lines
    # immediately preceding an entry ride in its ``comments``. Unlike
    # pyinfra's structured fact this one issues no second command: it reads
    # through the ``Crontab`` raw-text fact -- the
    # ``DefaultIpv4Address``/``NetworkDevices`` composition precedent -- so
    # the same ``crontab_text``/``elevated_crontab_text`` SimulatedHost seams
    # serve both facts and a simulated install reads back structured
    # immediately. pyinfra's ``user=`` argument is deliberately dropped,
    # following the operation: which table is read follows the request's
    # privilege, never a fact parameter -- and the flags therefore forward to
    # the raw-text fact rather than being dropped here (issue #86).
    #
    # A malformed short line (fewer than five fields plus a command, no
    # ``@``/env shape) is skipped where pyinfra's unpack would raise;
    # ``crontab -l`` never prints one, but a hand-edited table can.
    # An empty or absent crontab reads as ``[]``.

    @classmethod
    def parse(cls, text: str) -> list[CrontabEntry]:
        """Parse whole-table text into one entry per schedule line.

        Blank and comment lines accumulate into the next entry's ``comments``; a
          ``@``-prefixed line becomes a special-time entry; a ``NAME=value`` line (``ENV_REGEX``)
          becomes an environment entry; any other line with five fields plus a command
          becomes a schedule entry whose digits are int-normalized. A short, unclassifiable
          line is skipped. Pure and testable.
        """
        entries: list[CrontabEntry] = []
        comments: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                comments.append(stripped)
                continue
            if stripped.startswith("@"):
                parts = stripped.split(None, 1)
                if len(parts) == 2:
                    special_time, command = parts
                    entries.append(
                        {
                            **EMPTY_ENTRY,
                            "command": command,
                            "special_time": special_time,
                            "comments": comments,
                        }
                    )
            elif ENV_REGEX.match(stripped):
                entries.append(
                    {**EMPTY_ENTRY, "env": stripped, "comments": comments}
                )
            else:
                parts = stripped.split(None, 5)
                if len(parts) == 6:
                    minute, hour, day_of_month, month, day_of_week, command = parts
                    entries.append(
                        {
                            **EMPTY_ENTRY,
                            "command": command,
                            "minute": _try_int(minute),
                            "hour": _try_int(hour),
                            "day_of_month": _try_int(day_of_month),
                            "month": _try_int(month),
                            "day_of_week": _try_int(day_of_week),
                            "comments": comments,
                        }
                    )
            comments = []
        return entries

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> list[CrontabEntry]:
        # Read the whole table through the raw-text fact: its seams and its
        # ``crontab -l 2>/dev/null || true`` transport both serve this fact
        # unchanged, so there is no second command and no second seam here --
        # only the identity, which the flags carry on to ``Crontab``.
        return cls.parse(await load_fact(Crontab, host, sudo=sudo, su=su, doas=doas))


class CronFileEntry(TypedDict):
    """One parsed line from a system cron file such as ``/etc/cron.d``.

    Schedule entries carry the five schedule fields plus the required ``user`` column
      and the command. Special-time entries carry ``special_time`` and the same ``user``/``command``
      pair. Environment entries carry ``env``; comments and blank lines immediately
      preceding an entry are collected in ``comments``. Inapplicable fields use their empty
      value.

    Returned by [`CronFileEntries`][reemote.modules.crontab.crontab.CronFileEntries] and [`CronFiles`][reemote.modules.crontab.crontab.CronFiles].

    Attributes:
        command (str): ``command`` field value.
        env (str): ``env`` field value.
        minute (str | int): ``minute`` field value.
        hour (str | int): ``hour`` field value.
        day_of_month (str | int): The day of month value.
        month (str | int): ``month`` field value.
        day_of_week (str | int): The day of week value.
        special_time (str): The special time value.
        user (str): ``user`` field value.
        comments (list[str]): ``comments`` field value.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    command: str
    env: str
    minute: str | int
    hour: str | int
    day_of_month: str | int
    month: str | int
    day_of_week: str | int
    special_time: str
    user: str
    comments: list[str]


EMPTY_CRON_FILE_ENTRY: CronFileEntry = {
    "command": "",
    "env": "",
    "minute": "",
    "hour": "",
    "day_of_month": "",
    "month": "",
    "day_of_week": "",
    "special_time": "",
    "user": "",
    "comments": [],
}


class CronFile:
    """The raw text of one system cron file, or None when it is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the system cron file to read. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'test -e <path> || exit 0; printf "#reemote-cron-file\\n"; cat -- <path>'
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
        The marker distinguishes an existing empty file ("") from an absent one
          (None). Reads use the shared ``remote_files`` SimulatedHost seam, so an install through
          ``cron_file`` is immediately visible to both this fact and its structured
          companions. A flagged read elevates the whole guarded compound, allowing
          root-only cron files to be inspected as well.

        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates.
    """

    # The marker distinguishes an existing empty file ("") from an absent one
    # (None). Reads use the shared ``remote_files`` SimulatedHost seam, so an
    # install through ``cron_file`` is immediately visible to both this fact and
    # its structured companions. A flagged read elevates the whole guarded
    # compound, allowing root-only cron files to be inspected as well.
    MARKER = "#reemote-cron-file"

    @classmethod
    def command(cls, path: str) -> str:
        """Print the marker and content, exiting zero only for an absent file.

        The compound is self-wrapped in ``sh -c`` because ``sudo`` and ``doas`` execute their
          payload directly rather than through a shell. A bare ``test -e ... && { ...; }`` would elevate only
          the leading ``test`` and leave ``cat`` running as the login user. The explicit
          absence arm keeps an elevated missing-file read successful without hiding a real
          ``cat`` failure.
        """
        quoted = shlex.quote(path)
        inner = (
            f'test -e {quoted} || exit 0; '
            f'printf "{cls.MARKER}\\n"; '
            f"cat -- {quoted}"
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(
        cls, host: Host, path: str, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        command = cls.command(path)
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                command, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(command)
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class CronFileEntries:
    """One system cron file parsed into structured entries with user fields.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the system cron file to parse. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'test -e <path> || exit 0; printf "#reemote-cron-file\\n"; cat -- <path>'
    sudo sh -c <command>    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[CronFileEntry]``

    ::: reemote.modules.crontab.crontab.CronFileEntry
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
        Transport uses fact composition over sibling reads. ``parse`` works by matching
          rows with ``ENV_REGEX``.
    """

    @classmethod
    def parse(cls, text: str) -> list[CronFileEntry]:
        """Parse system-cron text, retaining each entry's required user.

        """
        entries: list[CronFileEntry] = []
        comments: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                comments.append(stripped)
                continue
            parsed = _parse_cron_file_line(line)
            if parsed is not None:
                entries.append(
                    {
                        **EMPTY_CRON_FILE_ENTRY,
                        "command": parsed["command"] or "",
                        "minute": (
                            _try_int(parsed["minute"])
                            if parsed["minute"] is not None
                            else ""
                        ),
                        "hour": (
                            _try_int(parsed["hour"])
                            if parsed["hour"] is not None
                            else ""
                        ),
                        "day_of_month": (
                            _try_int(parsed["day_of_month"])
                            if parsed["day_of_month"] is not None
                            else ""
                        ),
                        "month": (
                            _try_int(parsed["month"])
                            if parsed["month"] is not None
                            else ""
                        ),
                        "day_of_week": (
                            _try_int(parsed["day_of_week"])
                            if parsed["day_of_week"] is not None
                            else ""
                        ),
                        "special_time": parsed["special_time"] or "",
                        "user": parsed["user"] or "",
                        "comments": comments,
                    }
                )
            elif ENV_REGEX.match(stripped):
                entries.append(
                    {**EMPTY_CRON_FILE_ENTRY, "env": stripped, "comments": comments}
                )
            comments = []
        return entries

    @classmethod
    async def process(
        cls, host: Host, path: str, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> list[CronFileEntry]:
        text = await load_fact(CronFile, host, path, sudo=sudo, su=su, doas=doas)
        return cls.parse(text or "")


class CronFiles:
    """Every non-hidden regular file directly under ``/etc/cron.d``, parsed by path.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    sh -c 'for f in /etc/cron.d/*; do test -f "$f" || continue; printf "#reemote-cron-files\\000%s\\000" "$f"; cat -- "$f" || exit $?; printf "\\000"; done'
    sudo sh -c <command>    # flagged sudo/su/doas
    ```

    **Returns:**

    ``dict[str, list[CronFileEntry]]``

    ::: reemote.modules.crontab.crontab.CronFileEntry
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
        Transport uses ``run_shell`` when unprivileged and ``run_shell_privileged`` when the request elevates. ``parse`` works by returning ``{}`` when
          input is empty or unmatched.
    """

    MARKER = "#reemote-cron-files"
    _COMMAND = (
        'for f in /etc/cron.d/*; do '
        'test -f "$f" || continue; '
        f'printf "{MARKER}\\000%s\\000" "$f"; '
        'cat -- "$f" || exit $?; '
        'printf "\\000"; done'
    )
    COMMAND = f"sh -c {shlex.quote(_COMMAND)}"

    @classmethod
    def command(cls) -> str:
        """Shell dumping every regular ``/etc/cron.d`` file in NUL-framed records.

        """
        return cls.COMMAND

    @classmethod
    def parse(cls, output: str) -> dict[str, list[CronFileEntry]]:
        """Parse NUL-delimited ``marker, path, content`` records.

        Length-independent NUL framing keeps a file without a trailing newline from
          merging into the next record and prevents marker-like comments in the file itself
          from being mistaken for section headers.
        """
        if not output:
            return {}
        records = output.split("\0")
        if records and records[-1] == "":
            records.pop()
        files: dict[str, list[CronFileEntry]] = {}
        for index in range(0, len(records) - 2, 3):
            marker, path, text = records[index : index + 3]
            if marker == cls.MARKER:
                files[path] = CronFileEntries.parse(text)
        return files

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> dict[str, list[CronFileEntry]]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            root = PurePosixPath("/etc/cron.d")
            return {
                path: CronFileEntries.parse(remote_files[path].decode("utf-8"))
                for path in sorted(remote_files)
                if PurePosixPath(path).parent == root
                and not PurePosixPath(path).name.startswith(".")
            }
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout)


# --- Operations --------------------------------------------------------------


def _spool_path(command: str, cron_name: str | None) -> str:
    """The deterministic ``/tmp`` spool path the crontab operation uploads to.

    Named from the managed entry (``cron_name`` when set, else the command) so the name is
      identical across the two deploy phases (a per-materialization temp name would
      diverge and trip the determinism guard) while two distinct entries get two
      distinct spools and never clobber one another's upload. The content lands inside a
      sha1-derived ``/tmp`` directory rather than at the top level, and the install
      ``rm -rf``s the whole directory afterwards. The directory stays world-writable
      ``/tmp`` so the *unprivileged* scp can write it -- the trade-off every
      spool-and-install operation makes.

    Args:
        command (str): The ``command`` parameter.
        cron_name (str | None): The ``cron_name`` parameter.
    """
    identity = f"{cron_name if cron_name is not None else ''}\0{command}"
    digest = hashlib.sha1(identity.encode()).hexdigest()[:16]
    return f"/tmp/reemote-crontab-{digest}/crontab"


@dataclass(frozen=True)
class CrontabUploadCommand(TransferCommand):
    """Spool the new crontab text to a ``/tmp`` path on the target.

    The first half of the write direction and a *non-shell* descriptor: it copies the
      content over the connection's scp channel via ``Host.upload_file`` rather than running shell
      text, so it has no ``shell()`` and its loggable form is the ``__str__`` rendering ``command_shell``
      falls back to. Like ``SysctlFileUploadCommand`` the content is the whole-table text the operation
      computed (a plain ``str`` -- hashable and identical across phases), wrapped in a
      fresh ``io.BytesIO`` only at transfer time. The copy rides as the login user (transfers
      are unprivileged, so the request's ``sudo`` does not apply), which is why the spool
      lives in world-writable ``/tmp``.

    Yielded by [`crontab`][reemote.modules.crontab.crontab.crontab] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the whole crontab text the operation installs
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <crontab> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool lives inside a
        # sha1-derived /tmp directory, so mkdir -p it first. Unprivileged: /tmp
        # is world-writable, so the login user can create the directory.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class CrontabInstallCommand(Command):
    """``crontab <spool>``: install the spooled text, then remove the spool dir.

    The second half of the write direction. There is no destination file to write --
      the table lands in the user's crontab database -- so this is a plain ``crontab``
      install rather than the ``cp``+``chmod`` of the sysctl/systemd install descriptors.
      The whole sequence is wrapped in ``sh -c`` so a privileged request elevates the
      install and the spool cleanup together (a bare ``sudo`` prefix would elevate only
      the first command of the ``&&`` chain). ``crontab`` acts on the invoking identity:
      flagged ``sudo=True`` (or run as another user through the inventory ``privilege``) it installs
      that user's crontab, so the operation carries no run-as parameter of its own. All
      paths are shell-quoted.

    Yielded by [`crontab`][reemote.modules.crontab.crontab.crontab] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``.
    """

    spool: str  # where CrontabUploadCommand wrote the content

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = f"crontab {spool} && rm -rf {spool_dir}"
        return f"sh -c {shlex.quote(inner)}"


async def crontab(
    ctx: OpContext,
    command: str,
    present: bool = True,
    cron_name: str | None = None,
    minute: str | int | list[str | int] | None = None,
    hour: str | int | list[str | int] | None = None,
    month: str | int | list[str | int] | None = None,
    day_of_week: str | int | list[str | int] | None = None,
    day_of_month: str | int | list[str | int] | None = None,
    special_time: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add, update or remove one crontab entry.

    The entry is managed in the *invoking* user's table, so the request's privilege
      picks which table: unprivileged edits the login user's crontab, ``sudo=True`` (or
      ``su``/``doas``, with the run-as user from the inventory ``privilege`` section) edits
      that user's. The idempotence read follows the same identity, so an elevated
      request converges against the table it writes.

    Args:
        ctx (OpContext): Execution context for the operation.
        command (str): The command the cron runs; also its identity unless a ``cron_name``
            is given.
        present (bool, optional): Whether the entry should exist. ``False`` removes
            it. Defaults to True.
        cron_name (str | None, optional): Name the entry with a marker comment so
            later changes to ``command`` overwrite the same entry; lets two identical
            commands coexist under different names. Defaults to None.
        minute (str | int | list[str | int] | None, optional): Which minutes to run;
            a list is comma-joined. Defaults to None.
        hour (str | int | list[str | int] | None, optional): Which hours to run; a
            list is comma-joined. Defaults to None.
        month (str | int | list[str | int] | None, optional): Which months to run; a
            list is comma-joined. Defaults to None.
        day_of_week (str | int | list[str | int] | None, optional): Which days of
            the week to run; a list is comma-joined. Defaults to None.
        day_of_month (str | int | list[str | int] | None, optional): Which days of
            the month to run; a list is comma-joined. Defaults to None.
        special_time (str | None, optional): A cron nickname (``@reboot``, ``@daily``, ...)
            used instead of the five schedule fields. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The spool transfer + install when the entry is added, updated or removed; nothing
      when it is already in the desired state.

    Descriptor types yielded on changes: ``CrontabUploadCommand``, ``CrontabInstallCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, crontab

        # Run a backup at 02:00 every day (the entry is keyed by its command;
        # unset schedule fields stay ``*`` -> ``0 2 * * * ...``)
        yield op(
            crontab.crontab,
            name="Nightly backup",
            command="/usr/local/bin/backup.sh",
            minute=0,
            hour=2,
        )

        # Every half hour on weekdays (a sequence of values is comma-joined
        # -> ``0,30 * * * 1,2,3,4,5 ...``)
        yield op(
            crontab.crontab,
            command="/usr/local/bin/sync.sh",
            minute=(0, 30),
            day_of_week=(1, 2, 3, 4, 5),
        )

        # A cron nickname instead of the five fields, named with a marker
        # comment (``# reemote-name=daily-report``) so later changes to the
        # command overwrite the same entry
        yield op(
            crontab.crontab,
            command="/usr/local/bin/report.sh",
            cron_name="daily-report",
            special_time="@daily",
        )

        # Remove an entry (its marker comment, if any, goes with it)
        yield op(
            crontab.crontab,
            command="/usr/local/bin/backup.sh",
            present=False,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`Crontab`][reemote.modules.crontab.crontab.Crontab].
        Descriptors are constructed in code order (``CrontabUploadCommand`` then ``CrontabInstallCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # pyinfra ``crontab.crontab`` parity.
    #
    # ``command``/``present``/``cron_name`` and the five schedule fields plus
    # ``special_time`` map straight across. The idempotence gate is the whole
    # table read through the ``Crontab`` fact and edited in memory: an entry
    # already in the desired state yields nothing, a change yields the spool
    # transfer then the install. ``cron_name`` is stored as a
    # ``# reemote-name=`` marker comment (reemote's own marker, not pyinfra's
    # ``# pyinfra-name=``).
    #
    # Deliberately dropped from pyinfra:
    #   * ``interpolate_variables`` -- the command is always treated as a
    #     literal (never re-expanded by the shell), because reemote computes
    #     the whole table in Python instead of rendering ``sed`` scripts, so
    #     there is no second shell pass to interpolate into.
    #   * ``user`` -- which table to edit follows the request's privilege
    #     (the inventory run-as / ``sudo``), not an operation parameter.
    #
    # The command does not touch a root-owned file; ``crontab`` writes the
    # invoking user's own table, so ``sudo`` is only needed to manage another
    # user's crontab. The spool transfer itself is always unprivileged. Because
    # the *table* is chosen by the request's privilege, the idempotence read is
    # too (issue #86): the fact is fetched with the context's resolved flags, so
    # an elevated request compares against the table its install will write.
    # ``**kwargs`` absorbs pyinfra's global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    current = await ctx.facts.get(Crontab, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)
    desired = _desired_fields(
        minute, hour, day_of_month, month, day_of_week, special_time
    )
    new_text, changed, reason = _edit_crontab(
        current, command=command, present=present, cron_name=cron_name, desired=desired
    )
    ctx.changed = changed
    ctx.reason = reason
    if changed:
        spool = _spool_path(command, cron_name)
        yield CrontabUploadCommand(content=new_text, dest=spool)
        yield CrontabInstallCommand(spool=spool)


def _cron_file_path(path: str) -> str:
    """Resolve a relative cron-file name under ``/etc/cron.d``.

    Args:
        path (str): The ``path`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not path:
        raise ValueError("cron file path must not be empty")
    return path if path.startswith("/") else f"/etc/cron.d/{path}"


def _render_cron_file(
    fields: dict[str, str | None], user: str, command: str
) -> str:
    """Render one system-cron line, including its required user column.

    Args:
        fields (dict[str, str | None]): The ``fields`` parameter.
        user (str): The ``user`` parameter.
        command (str): The ``command`` parameter.
    """
    if fields["special_time"]:
        return f"{fields['special_time']} {user} {command}"
    return (
        f"{fields['minute']} {fields['hour']} {fields['day_of_month']} "
        f"{fields['month']} {fields['day_of_week']} {user} {command}"
    )


def _find_cron_file_entry(
    lines: list[str], command: str, cron_name: str | None, user: str
) -> tuple[int, int | None, dict[str, str | None]] | None:
    """Locate a system-cron entry by marker or by command and user.

    Args:
        lines (list[str]): The ``lines`` parameter.
        command (str): The ``command`` parameter.
        cron_name (str | None): The ``cron_name`` parameter.
        user (str): The ``user`` parameter.
    """
    name_comment = f"{NAME_MARKER}{cron_name}" if cron_name is not None else None
    pending: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            pending.append((idx, stripped))
            continue
        parsed = _parse_cron_file_line(line)
        if parsed is not None:
            if name_comment is not None:
                match = next((ci for ci, text in pending if text == name_comment), None)
                if match is not None:
                    return idx, match, parsed
            elif parsed["command"] == command and parsed["user"] == user:
                return idx, None, parsed
        pending = []
    return None


def _edit_cron_file(
    text: str | None,
    *,
    command: str,
    user: str,
    present: bool,
    cron_name: str | None,
    desired: dict[str, str | None],
) -> tuple[str | None, bool, str]:
    """Add, update or remove one system-cron entry, preserving other lines.

    Args:
        text (str | None): The ``text`` parameter.
        command (str): The ``command`` parameter.
        user (str): The ``user`` parameter.
        present (bool): The ``present`` parameter.
        cron_name (str | None): The ``cron_name`` parameter.
        desired (dict[str, str | None]): The ``desired`` parameter.
    """
    lines = (text or "").splitlines()
    found = _find_cron_file_entry(lines, command, cron_name, user)
    identity = f"{user} {command}"

    if not present:
        if found is None:
            return text, False, f"cron file entry {identity} already absent"
        idx, comment_idx, _parsed = found
        for i in sorted({idx, comment_idx} - {None}, reverse=True):
            del lines[i]
        new_text = _join(lines)
        # Ansible removes an otherwise empty cron_file after its last entry is
        # removed. Comments/env lines still keep the file, so they are never
        # discarded merely because no active jobs remain; blank separator lines
        # alone are not content and do not keep an otherwise empty file.
        return (
            new_text if new_text.strip() else None,
            True,
            f"cron file entry {identity} present, will remove",
        )

    line_text = _render_cron_file(desired, user, command)
    if found is None:
        if lines and lines[-1].strip():
            lines.append("")
        if cron_name is not None:
            lines.append(f"{NAME_MARKER}{cron_name}")
        lines.append(line_text)
        return _join(lines), True, f"cron file entry {identity} absent, will add"

    idx, comment_idx, parsed = found
    command_differs = parsed["command"] != command
    user_differs = parsed["user"] != user
    comment_differs = (comment_idx is not None) != (cron_name is not None)
    if not (
        _fields_differ(parsed, desired)
        or command_differs
        or user_differs
        or comment_differs
    ):
        return text, False, f"cron file entry {identity} already up to date"

    lines[idx] = line_text
    if cron_name is not None and comment_idx is None:
        lines.insert(idx, f"{NAME_MARKER}{cron_name}")
    elif cron_name is None and comment_idx is not None:
        del lines[comment_idx]
    return _join(lines), True, f"cron file entry {identity} differs, will update"


def _cron_file_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool path for one managed cron file.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-cron-file-{digest}/cron.d"


@dataclass(frozen=True)
class CronFileUploadCommand(TransferCommand):
    """Spool one complete system-cron file to a deterministic ``/tmp`` path.

    Yielded by [`cron_file`][reemote.modules.crontab.crontab.cron_file] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <cron.d file> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class CronFileInstallCommand(Command):
    """Install a spooled system-cron file as root with mode ``0644``.

    Yielded by [`cron_file`][reemote.modules.crontab.crontab.cron_file] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str
    dest: str

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} && cp -- {spool} {dest} && "
            f"chown root:root {dest} && chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class CronFileRemoveCommand(Command):
    """Remove an empty managed system-cron file.

    Yielded by [`cron_file`][reemote.modules.crontab.crontab.cron_file] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f -- {shlex.quote(self.path)}"


async def cron_file(
    ctx: OpContext,
    path: str,
    command: str,
    user: str,
    present: bool = True,
    cron_name: str | None = None,
    minute: str | int | list[str | int] | None = None,
    hour: str | int | list[str | int] | None = None,
    month: str | int | list[str | int] | None = None,
    day_of_week: str | int | list[str | int] | None = None,
    day_of_month: str | int | list[str | int] | None = None,
    special_time: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add, update or remove one entry in a system cron file.

    Manages files such as those under ``/etc/cron.d``. A relative ``path`` is resolved under
      ``/etc/cron.d``; an absolute path may name any system cron file. Unlike a user crontab,
      every schedule line requires a ``user`` field, which is rendered between the
      schedule and command and used together with the command as the entry's identity
      unless ``cron_name`` is supplied.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Absolute cron-file path, or a name under ``/etc/cron.d``.
        command (str): The command the cron runs.
        user (str): Required system-cron user column.
        present (bool, optional): Whether the entry should exist. Defaults to True.
        cron_name (str | None, optional): Marker-comment identity. Defaults to None.
        minute (str | int | list[str | int] | None, optional): Minute field; lists
            are comma-joined. Defaults to None.
        hour (str | int | list[str | int] | None, optional): Hour field. Defaults to
            None.
        month (str | int | list[str | int] | None, optional): Month field. Defaults
            to None.
        day_of_week (str | int | list[str | int] | None, optional): Weekday field.
            Defaults to None.
        day_of_month (str | int | list[str | int] | None, optional): Day-of-month
            field. Defaults to None.
        special_time (str | None, optional): Cron nickname used instead of the five
            schedule fields. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A spool transfer plus elevated install when the file changes, or a removal when
      its last active entry is removed; nothing when in state.

    Descriptor types yielded on changes: ``CronFileUploadCommand``, ``CronFileInstallCommand``, ``CronFileRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, crontab

        # Ensure a root job in /etc/cron.d/backup (the user column is required)
        yield op(
            crontab.cron_file,
            name="Nightly system backup",
            path="backup",
            command="/usr/local/bin/backup.sh",
            user="root",
            minute=0,
            hour=2,
            sudo=True,
        )

        # A special-time entry running as the service account
        yield op(
            crontab.cron_file,
            path="/etc/cron.d/app",
            command="/usr/local/bin/app-maintenance.sh",
            user="app",
            cron_name="app-maintenance",
            special_time="@weekly",
            sudo=True,
        )

        # Remove the entry; an otherwise empty file is removed too
        yield op(
            crontab.cron_file,
            path="backup",
            command="/usr/local/bin/backup.sh",
            user="root",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CronFile`][reemote.modules.crontab.crontab.CronFile].
        Early-return gates skip yielding when ``not changed`` or ``new_text is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``CronFileUploadCommand`` then ``CronFileInstallCommand`` then ``CronFileRemoveCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    dest = _cron_file_path(path)
    if not user or any(char.isspace() for char in user):
        raise ValueError("system cron user must be one non-empty token")
    if not command:
        raise ValueError("system cron command must not be empty")

    current = await ctx.facts.get(
        CronFile, dest, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    desired = _desired_fields(
        minute, hour, day_of_month, month, day_of_week, special_time
    )
    new_text, changed, reason = _edit_cron_file(
        current,
        command=command,
        user=user,
        present=present,
        cron_name=cron_name,
        desired=desired,
    )
    ctx.changed = changed
    ctx.reason = reason
    if not changed:
        return
    if new_text is None:
        yield CronFileRemoveCommand(path=dest)
        return
    spool = _cron_file_spool_path(dest)
    yield CronFileUploadCommand(content=new_text, dest=spool)
    yield CronFileInstallCommand(spool=spool, dest=dest)


__all__ = [
    "CronFile",
    "CronFileEntries",
    "CronFileEntry",
    "CronFileInstallCommand",
    "CronFileRemoveCommand",
    "CronFileUploadCommand",
    "CronFiles",
    "Crontab",
    "CrontabEntries",
    "CrontabEntry",
    "CrontabInstallCommand",
    "CrontabUploadCommand",
    "cron_file",
    "crontab",
]
