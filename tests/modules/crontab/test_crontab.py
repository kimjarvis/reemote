# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the crontab module: helpers, seams and integration.

Covers the ``reemote.modules.crontab.crontab`` surfaces the YAML fixture suite
cannot model: the private schedule/table and cron-file helpers
(``_schedule_value``, ``_desired_fields``, ``_render``, ``_parse_line``,
``_fields_differ``, ``_find_entry``, ``_edit_crontab``,
``_parse_cron_file_line``, ``_render_cron_file``, ``_cron_file_path``,
``_find_cron_file_entry`` and ``_edit_cron_file``); ``Crontab.parse``'s
trailing-newline rejoin; the ``SimulatedHost`` seams (the raw fact reads and
their flag-addressed stores, the ``CrontabEntries``/``CronFile``/
``CronFileEntries``/``CronFiles`` reads through them and ``FactCache``
caching); the descriptor structural and quoting contracts (the non-shell spool
transfer, the ``sh -c`` install/remove shells and the spool-path derivation);
``cron_file``'s install ownership repair; ``**kwargs`` absorption; the
``send_command`` seam mutators; the end-to-end plan/apply/dry-run/lockstep and
determinism guards; and the exports.

The fixture harness covers the fact output shapes plus operation command
lists, reasons and validation failures under ``tests/fixtures/modules/crontab/``.
"""

import hashlib
from collections.abc import Generator

import pytest

from reemote.core import (
    FactCache,
    OpContext,
    OperationRequest,
    op,
)
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import crontab
from reemote.modules.crontab.crontab import (
    CronFile,
    CronFileEntries,
    CronFileEntry,
    CronFileInstallCommand,
    CronFileRemoveCommand,
    CronFiles,
    CronFileUploadCommand,
    Crontab,
    CrontabEntries,
    CrontabEntry,
    CrontabInstallCommand,
    CrontabUploadCommand,
    _cron_file_path,
    _cron_file_spool_path,
    _desired_fields,
    _edit_cron_file,
    _edit_crontab,
    _fields_differ,
    _find_cron_file_entry,
    _find_entry,
    _parse_cron_file_line,
    _parse_line,
    _render,
    _render_cron_file,
    _schedule_value,
    _spool_path,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
]

# The deterministic spool the operation uploads to for a given managed entry;
# computed with the module's own helper so a test never hardcodes the digest.
_SPOOL = _spool_path("this_is_a_command", None)
_SPOOL_DIR = _SPOOL.rsplit("/", 1)[0]
_NAMED_SPOOL = _spool_path("this_is_a_command", "a-name")


async def materialize(host: Host, request: OperationRequest):
    """Run an operation against a fresh cache; return ``(ctx, commands)``.

    Mirrors ``reemote.drivers.materialize``, escalation flags included: an
    ``op(..., sudo=True)`` under test reads the same table the driver would have
    it install into.
    """
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Helpers -------------------------------------------------------------------


def test_schedule_value_defaults_and_comma_join():
    # An unset field is "*"; a scalar keeps its spelling; a list comma-joins.
    assert _schedule_value(None) == "*"
    assert _schedule_value("") == "*"
    assert _schedule_value(5) == "5"
    assert _schedule_value("*/5") == "*/5"
    assert _schedule_value([1, 2, 3]) == "1,2,3"


def test_desired_fields_special_time_overrides_the_five_fields():
    fields = _desired_fields(0, 1, None, None, 0, "@reboot")
    assert fields == {
        "special_time": "@reboot",
        "minute": None,
        "hour": None,
        "day_of_month": None,
        "month": None,
        "day_of_week": None,
    }
    # Without a nickname every unset field is "*".
    fields = _desired_fields(0, 1, None, None, None, None)
    assert fields["special_time"] is None
    assert fields["minute"] == "0"
    assert fields["hour"] == "1"
    assert fields["day_of_month"] == "*"
    assert fields["month"] == "*"
    assert fields["day_of_week"] == "*"


def test_render_schedule_and_special_time_lines():
    fields = _desired_fields(0, 1, None, None, 0, None)
    assert _render(fields, "/bin/tar cf /tmp/etc.tar /etc") == (
        "0 1 * * 0 /bin/tar cf /tmp/etc.tar /etc"
    )
    fields = _desired_fields(None, None, None, None, None, "@reboot")
    assert _render(fields, "/usr/bin/mkdir /var/run/x") == (
        "@reboot /usr/bin/mkdir /var/run/x"
    )


def test_parse_line_skips_comments_blanks_and_env():
    assert _parse_line("") is None
    assert _parse_line("   ") is None
    assert _parse_line("# a comment") is None
    assert _parse_line("MAILTO=root") is None  # env, not a schedule entry
    assert _parse_line("* * * * *") is None  # five fields, no command
    parsed = _parse_line("*/5 * * * * /usr/bin/ping 127.0.0.1")
    assert parsed == {
        "special_time": None,
        "minute": "*/5",
        "hour": "*",
        "day_of_month": "*",
        "month": "*",
        "day_of_week": "*",
        "command": "/usr/bin/ping 127.0.0.1",
    }
    special = _parse_line("@reboot /usr/bin/mkdir /var/run/x")
    assert special["special_time"] == "@reboot"
    assert special["command"] == "/usr/bin/mkdir /var/run/x"


def test_fields_differ_compares_digits_as_ints():
    existing = _parse_line("05 1 * * 0 cmd")
    desired = _desired_fields(5, 1, None, None, 0, None)
    # A differently zero-padded but equivalent minute is not a change.
    assert not _fields_differ(existing, desired)
    desired = _desired_fields(6, 1, None, None, 0, None)
    assert _fields_differ(existing, desired)


def test_find_entry_by_command_and_by_name_marker():
    lines = [
        "# reemote-name=backup_etc",
        "0 1 * * 0 /bin/tar cf /tmp/etc.tar /etc",
        "* * * * * this_is_a_command",
    ]
    # Identity by command (no cron_name).
    found = _find_entry(lines, "this_is_a_command", None)
    assert found is not None
    idx, comment_idx, _parsed = found
    assert idx == 2
    assert comment_idx is None
    # Identity by marker comment (with cron_name).
    found = _find_entry(lines, "/bin/tar cf /tmp/etc.tar /etc", "backup_etc")
    assert found is not None
    idx, comment_idx, _parsed = found
    assert idx == 1
    assert comment_idx == 0
    # With a cron_name the marker comment -- not the command -- is the identity,
    # so the backup_etc entry is found regardless of the command asked for.
    found = _find_entry(lines, "this_is_a_command", "backup_etc")
    assert found is not None
    assert found[0] == 1
    assert found[1] == 0


def test_edit_crontab_adds_to_an_empty_table():
    # pyinfra ``add`` parity: an empty crontab gains the default-schedule line.
    text, changed, reason = _edit_crontab(
        "",
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert changed
    assert text == "* * * * * this_is_a_command\n"
    assert reason == "crontab entry this_is_a_command absent, will add"


def test_edit_crontab_add_is_idempotent():
    # pyinfra ``add_existing`` parity: an entry already in state is a no-op.
    existing = "* * * * * this_is_a_command\n"
    text, changed, reason = _edit_crontab(
        existing,
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert not changed
    assert text == existing
    assert reason == "crontab entry this_is_a_command already up to date"


def test_edit_crontab_adds_a_named_entry_with_a_blank_line():
    # pyinfra ``add_named`` parity: the new entry gains a preceding blank line,
    # a reemote marker comment, and the schedule line -- unrelated lines kept.
    existing = "* * * * * apt update\n"
    text, changed, _reason = _edit_crontab(
        existing,
        command="this_is_a_command",
        present=True,
        cron_name="a-name",
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert changed
    assert text == (
        "* * * * * apt update\n"
        "\n"
        "# reemote-name=a-name\n"
        "* * * * * this_is_a_command\n"
    )


def test_edit_crontab_adds_a_special_time_entry():
    # pyinfra ``add_special_time`` parity: the nickname replaces the fields.
    text, changed, _reason = _edit_crontab(
        "",
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields(None, None, None, None, None, "@reboot"),
    )
    assert changed
    assert text == "@reboot this_is_a_command\n"


def test_edit_crontab_updates_a_differing_schedule():
    # pyinfra ``edit`` parity: the line is replaced in place, others preserved.
    existing = "0 1 * * 0 apt update\n* * * * * this_is_a_command\n"
    text, changed, reason = _edit_crontab(
        existing,
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields("*/5", None, None, None, None, None),
    )
    assert changed
    assert reason == "crontab entry this_is_a_command schedule differs, will update"
    assert text == "0 1 * * 0 apt update\n*/5 * * * * this_is_a_command\n"


def test_edit_crontab_change_to_and_from_special_time():
    # pyinfra ``change_to_special_time`` / ``change_from_special_time`` parity:
    # a schedule entry becomes a nickname line and vice-versa.
    text, changed, _ = _edit_crontab(
        "* * * * * this_is_a_command\n",
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields(None, None, None, None, None, "@reboot"),
    )
    assert changed
    assert text == "@reboot this_is_a_command\n"
    text, changed, _ = _edit_crontab(
        "@reboot this_is_a_command\n",
        command="this_is_a_command",
        present=True,
        cron_name=None,
        desired=_desired_fields(0, None, None, None, None, None),
    )
    assert changed
    assert text == "0 * * * * this_is_a_command\n"


def test_edit_crontab_removes_the_entry_and_its_marker():
    # pyinfra ``remove`` parity: the entry line and its name comment go.
    existing = (
        "* * * * * apt update\n"
        "\n"
        "# reemote-name=a-name\n"
        "* * * * * this_is_a_command\n"
    )
    text, changed, reason = _edit_crontab(
        existing,
        command="this_is_a_command",
        present=False,
        cron_name="a-name",
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert changed
    assert reason == "crontab entry this_is_a_command present, will remove"
    assert text == "* * * * * apt update\n\n"


def test_edit_crontab_remove_normalizes_whitespace_only_table():
    # Removing the last entry can leave the blank separator lines the add
    # inserted; an otherwise empty table serializes back to the empty string.
    text, changed, _ = _edit_crontab(
        "\n# reemote-name=a-name\n* * * * * this_is_a_command\n",
        command="this_is_a_command",
        present=False,
        cron_name="a-name",
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert changed
    assert text == ""


def test_edit_crontab_remove_is_idempotent():
    text, changed, reason = _edit_crontab(
        "* * * * * apt update\n",
        command="this_is_a_command",
        present=False,
        cron_name=None,
        desired=_desired_fields(None, None, None, None, None, None),
    )
    assert not changed
    assert text == "* * * * * apt update\n"
    assert reason == "crontab entry this_is_a_command already absent"


# --- Crontab fact --------------------------------------------------------------


def test_crontab_parse_rejoins_with_one_trailing_newline():
    assert Crontab.parse([]) == ""
    assert Crontab.parse(["* * * * * cmd"]) == "* * * * * cmd\n"
    assert Crontab.parse(["a", "b"]) == "a\nb\n"


async def test_crontab_reads_the_simulated_seam():
    host = SimulatedHost(name="h", crontab_text="*/5 * * * * /usr/bin/ping\n")
    assert await Crontab.process(host) == "*/5 * * * * /usr/bin/ping\n"
    # A user with no crontab reads as the empty string, not a fallback shell.
    assert await Crontab.process(SimulatedHost(name="h")) == ""


async def test_crontab_read_picks_the_store_the_flags_address():
    # Two identities, two stores: the flagged read answers from the elevated
    # table, the plain read from the login user's -- so an idempotence compare
    # never edits one table on the strength of another's contents (issue #86).
    host = SimulatedHost(
        name="h",
        crontab_text="* * * * * login_user_entry\n",
        elevated_crontab_text="0 1 * * 0 root_entry\n",
    )
    assert await Crontab.process(host, sudo=True) == "0 1 * * 0 root_entry\n"
    assert await Crontab.process(host) == "* * * * * login_user_entry\n"
    # Each default is "" -- a fresh host has no table for either identity.
    plain = SimulatedHost(name="h")
    assert await Crontab.process(plain, sudo=True) == ""
    assert await Crontab.process(plain) == ""


# --- CrontabEntries fact ---------------------------------------------------------


async def test_crontab_entries_reads_the_seam_through_the_raw_fact():
    # No second seam: the whole-table ``crontab_text`` store serves both
    # facts, so a simulated install reads back structured immediately --
    # and the shell is never reached (a bare Host would raise on connect).
    host = SimulatedHost(
        name="h",
        crontab_text="# reemote-name=backup_etc\n0 1 * * 0 /bin/tar cf /tmp/etc.tar /etc\n",
    )
    assert await CrontabEntries.process(host) == [
        {
            "command": "/bin/tar cf /tmp/etc.tar /etc",
            "env": "",
            "minute": 0,
            "hour": 1,
            "day_of_month": "*",
            "month": "*",
            "day_of_week": 0,
            "special_time": "",
            "comments": ["# reemote-name=backup_etc"],
        }
    ]
    # The default seam (no crontab) reads as [], not a fallback shell.
    assert await CrontabEntries.process(SimulatedHost(name="h")) == []


async def test_crontab_entries_reads_the_matching_seam_for_the_flags():
    # No second transport path and no second seam: the structured fact delegates
    # to ``Crontab``, identity included.
    seam_host = SimulatedHost(
        name="h", crontab_text="* * * * * login\n", elevated_crontab_text="@daily root\n"
    )
    assert [e["command"] for e in await CrontabEntries.process(seam_host, sudo=True)] == [
        "root"
    ]
    assert [e["command"] for e in await CrontabEntries.process(seam_host)] == ["login"]


async def test_crontab_entries_is_cached_by_the_fact_cache():
    host = SimulatedHost(name="h", crontab_text="* * * * * this_is_a_command\n")
    facts = FactCache(host, phase="test")
    first = await facts.get(CrontabEntries)
    host.crontab_text = "* * * * * this_is_a_command\n* * * * * /usr/bin/ping\n"
    # The second read is the cached first result, not a re-gather; each read
    # re-parses fresh dicts, so mutating one entry never leaks into a later
    # parse of the same seam text.
    assert await facts.get(CrontabEntries) is first
    first[0]["command"] = "mutated"
    assert await CrontabEntries.process(host) == [
        {
            "command": "this_is_a_command",
            "env": "",
            "minute": "*",
            "hour": "*",
            "day_of_month": "*",
            "month": "*",
            "day_of_week": "*",
            "special_time": "",
            "comments": [],
        },
        {
            "command": "/usr/bin/ping",
            "env": "",
            "minute": "*",
            "hour": "*",
            "day_of_month": "*",
            "month": "*",
            "day_of_week": "*",
            "special_time": "",
            "comments": [],
        },
    ]


# --- Descriptors ---------------------------------------------------------------


def test_crontab_upload_command_is_a_non_shell_transfer():
    cmd = CrontabUploadCommand(content="* * * * * cmd\n", dest=_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <crontab> -> {_SPOOL}"
    assert command_shell(cmd) == str(cmd)
    # The content is a plain hashable str, stable across phases.
    assert hash(cmd) == hash(CrontabUploadCommand(content="* * * * * cmd\n", dest=_SPOOL))


def test_crontab_install_command_wraps_the_chain_in_sh():
    cmd = CrontabInstallCommand(spool=_SPOOL)
    assert cmd.shell() == f"sh -c 'crontab {_SPOOL} && rm -rf {_SPOOL_DIR}'"
    # sudo elevates the WHOLE chain, spool cleanup included.
    assert command_shell(cmd, sudo=True) == f"sudo {cmd.shell()}"


def test_crontab_install_command_quotes_a_pathological_spool():
    cmd = CrontabInstallCommand(spool="/tmp/my spool/crontab")
    assert cmd.shell() == (
        "sh -c 'crontab '\"'\"'/tmp/my spool/crontab'\"'\"' && "
        "rm -rf '\"'\"'/tmp/my spool'\"'\"''"
    )


def test_spool_path_is_entry_derived_and_lives_in_a_subdir():
    # Same entry -> same spool across both phases; a cron_name keys it apart,
    # so two identical commands under different names never clobber one upload.
    assert _spool_path("this_is_a_command", None) == _SPOOL
    assert _spool_path("this_is_a_command", None) == _SPOOL
    assert _spool_path("this_is_a_command", "a-name") == _NAMED_SPOOL
    assert _NAMED_SPOOL != _SPOOL
    digest = hashlib.sha1(b"\0this_is_a_command").hexdigest()[:16]
    assert _SPOOL == f"/tmp/reemote-crontab-{digest}/crontab"


# --- crontab operation ---------------------------------------------------------


async def test_operation_absorbs_unknown_kwargs():
    # ``**kwargs`` swallows a stray pyinfra global argument (op() already
    # strips name/sudo/su); the decision is unaffected.
    host = SimulatedHost(name="h")
    ctx, _commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command", extra_global="ignored")
    )
    assert ctx.changed


# --- Simulated seam ------------------------------------------------------------


async def test_send_command_mutates_the_crontab_text_seam():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command")
    )
    for cmd in commands:
        await send_command(host, cmd)
    assert host.crontab_text == "* * * * * this_is_a_command\n"
    assert _SPOOL not in host.remote_files
    # A repeat now reads the installed table back through the fact -> no-op.
    ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command")
    )
    assert not ctx.changed
    assert commands == []


async def test_send_command_mutates_the_elevated_seam_the_read_used():
    # The issue #86 round trip offline: an elevated request that finds its own
    # table empty installs into that table, leaving the login user's entries
    # where they are -- so the second pass converges and no entry migrates.
    host = SimulatedHost(name="h", crontab_text="* * * * * login_user_entry\n")
    ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command", sudo=True)
    )
    assert ctx.changed
    assert ctx.reason == "crontab entry this_is_a_command absent, will add"
    for cmd in commands:
        await send_command(host, cmd, sudo=True)
    assert host.elevated_crontab_text == "* * * * * this_is_a_command\n"
    assert host.crontab_text == "* * * * * login_user_entry\n"
    assert _SPOOL not in host.remote_files
    # The second pass reads back the table it wrote: converged.
    ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command", sudo=True)
    )
    assert not ctx.changed
    assert ctx.reason == "crontab entry this_is_a_command already up to date"
    assert commands == []
    # The login user's unprivileged request still sees only their own table.
    ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command")
    )
    assert ctx.changed


async def test_send_command_elevated_removal_targets_the_elevated_table():
    # ``present=False`` needs the same symmetry: an elevated removal compares
    # against, and rewrites, the elevated table.
    host = SimulatedHost(
        name="h",
        crontab_text="* * * * * login_user_entry\n",
        elevated_crontab_text="* * * * * this_is_a_command\n",
    )
    ctx, commands = await materialize(
        host, op(crontab.crontab, command="this_is_a_command", present=False, sudo=True)
    )
    assert ctx.changed
    for cmd in commands:
        await send_command(host, cmd, sudo=True)
    assert host.elevated_crontab_text == ""
    assert host.crontab_text == "* * * * * login_user_entry\n"


# --- End-to-end: plan / apply / dry / lockstep / determinism -------------------


def schedule_backup(host: Host) -> Generator[OperationRequest]:
    """The example deploy: install a weekly /etc backup cron, elevated."""
    yield op(
        crontab.crontab,
        name="Backup /etc weekly",
        command="/bin/tar cf /tmp/etc_bup.tar /etc",
        cron_name="backup_etc",
        day_of_week=0,
        hour=1,
        minute=0,
        sudo=True,
    )


def empty_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with no crontab yet."""
    return SimulatedHost.from_inventory(entry)


async def test_runs_across_hosts_in_lockstep():
    spool = _spool_path("/bin/tar cf /tmp/etc_bup.tar /etc", "backup_etc")
    plans, report, hosts = await run(
        INVENTORY, schedule_backup, host_factory=empty_factory
    )
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert "Backup /etc weekly" in format_plan(plans)
    assert report is not None
    assert [e.name for e in report.log] == ["Backup /etc weekly"] * 2
    log = format_log(report, show_commands=True)
    # The transfer is unprivileged (no sudo); the install elevates.
    assert log.count(f"scp <crontab> -> {spool}") == 2
    assert log.count(f"$ sudo sh -c 'crontab {spool} && rm -rf ") == 2
    for host in hosts:
        # The request is elevated, so both the read and the install addressed
        # root's table -- the login user's ``crontab_text`` stays untouched
        # (issue #86: an elevated install that wrote the same table an
        # unprivileged read had edited is what let entries migrate between
        # identities).
        assert host.elevated_crontab_text == (
            "# reemote-name=backup_etc\n"
            "0 1 * * 0 /bin/tar cf /tmp/etc_bup.tar /etc\n"
        )
        assert host.crontab_text == ""
        assert spool not in host.remote_files
    # A fresh prepare against the now-converged hosts plans no change.
    for host in hosts:
        _runtimes, plans2 = await run_prepare([host], schedule_backup)
        assert [p.changed for p in plans2[host.name]] == [False]


async def test_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, schedule_backup, host_factory=empty_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.crontab_text == ""
        assert host.remote_files == {}


def branching_on_live_state(host: Host) -> Generator[OperationRequest]:
    """An illegal deploy: the second request branches on state the first writes."""
    yield op(crontab.crontab, name="First", command="this_is_a_command", sudo=True)
    if "this_is_a_command" in host.elevated_crontab_text:
        yield op(crontab.crontab, name="Second", command="/usr/bin/ping", sudo=True)


async def test_branching_on_live_state_raises_determinism_error():
    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], branching_on_live_state)
    assert [p.request.name for p in plans["h"]] == ["First"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- System cron files ---------------------------------------------------------


_SYSTEM_SPOOL = _cron_file_spool_path("/etc/cron.d/backup")


def test_parse_cron_file_line_requires_and_extracts_user():
    parsed = _parse_cron_file_line("05 1 * * 0 root /bin/job --force")
    assert parsed == {
        "special_time": None,
        "minute": "05",
        "hour": "1",
        "day_of_month": "*",
        "month": "*",
        "day_of_week": "0",
        "user": "root",
        "command": "/bin/job --force",
    }
    special = _parse_cron_file_line("@daily app /bin/app --maintain")
    assert special["special_time"] == "@daily"
    assert special["user"] == "app"
    assert special["command"] == "/bin/app --maintain"
    assert _parse_cron_file_line("* * * * * /bin/missing-user") is None
    assert _parse_cron_file_line("@daily /bin/missing-user") is None
    assert _parse_cron_file_line("MAILTO=root") is None


def test_render_cron_file_places_user_before_command():
    fields = _desired_fields(0, 2, None, None, None, None)
    assert _render_cron_file(fields, "root", "/bin/job") == (
        "0 2 * * * root /bin/job"
    )
    fields = _desired_fields(None, None, None, None, None, "@reboot")
    assert _render_cron_file(fields, "app", "/bin/app") == "@reboot app /bin/app"


def test_cron_file_path_resolves_relative_names():
    assert _cron_file_path("backup") == "/etc/cron.d/backup"
    assert _cron_file_path("/var/spool/cron/backend") == "/var/spool/cron/backend"
    with pytest.raises(ValueError):
        _cron_file_path("")


def test_find_cron_file_entry_distinguishes_users():
    lines = [
        "* * * * * root /bin/job",
        "* * * * * app /bin/job",
        "# reemote-name=nightly",
        "@daily root /bin/old",
    ]
    assert _find_cron_file_entry(lines, "/bin/job", None, "root")[0] == 0
    assert _find_cron_file_entry(lines, "/bin/job", None, "app")[0] == 1
    named = _find_cron_file_entry(lines, "/bin/new", "nightly", "app")
    assert named is not None
    assert named[0] == 3
    assert named[1] == 2


def test_edit_cron_file_add_update_and_remove_preserves_other_lines():
    existing = (
        "# managed by hand\n"
        "MAILTO=root\n"
        "* * * * * app /bin/other\n"
    )
    desired = _desired_fields(0, 2, None, None, None, None)
    text, changed, _ = _edit_cron_file(
        existing,
        command="/bin/job",
        user="root",
        present=True,
        cron_name="backup",
        desired=desired,
    )
    assert changed
    assert text == (
        existing
        + "\n# reemote-name=backup\n0 2 * * * root /bin/job\n"
    )
    # The same command for another user is a distinct entry.
    assert _find_cron_file_entry(text.splitlines(), "/bin/job", None, "app") is None
    # Updating the named entry changes both schedule and user in place.
    desired = _desired_fields(30, 3, None, None, None, None)
    text, changed, reason = _edit_cron_file(
        text,
        command="/bin/new",
        user="app",
        present=True,
        cron_name="backup",
        desired=desired,
    )
    assert changed
    assert reason.endswith("differs, will update")
    assert "30 3 * * * app /bin/new\n" in text
    assert "MAILTO=root\n" in text
    # Removing the last line removes the file; unrelated content keeps it.
    only_entry = "# reemote-name=backup\n0 2 * * * root /bin/job\n"
    text, changed, _ = _edit_cron_file(
        only_entry,
        command="/bin/job",
        user="root",
        present=False,
        cron_name="backup",
        desired=desired,
    )
    assert changed
    assert text is None
    text, changed, _ = _edit_cron_file(
        "MAILTO=root\n0 2 * * * root /bin/job\n",
        command="/bin/job",
        user="root",
        present=False,
        cron_name=None,
        desired=desired,
    )
    assert changed
    assert text == "MAILTO=root\n"
    # Blank separator lines alone do not keep an otherwise empty file.
    text, changed, _ = _edit_cron_file(
        "\n0 2 * * * root /bin/job\n",
        command="/bin/job",
        user="root",
        present=False,
        cron_name=None,
        desired=desired,
    )
    assert changed
    assert text is None


async def test_cron_file_fact_reads_the_remote_files_seam():
    path = "/etc/cron.d/backup"
    assert await CronFile.process(SimulatedHost(name="h"), path) is None
    assert await CronFile.process(SimulatedHost(name="h", remote_files={path: b""}), path) == ""
    text = "0 2 * * * root /bin/job\n"
    host = SimulatedHost(name="h", remote_files={path: text.encode()})
    assert await CronFile.process(host, path) == text


async def test_cron_file_entries_reads_through_raw_fact():
    path = "/etc/cron.d/backup"
    host = SimulatedHost(
        name="h", remote_files={path: b"0 2 * * * root /bin/job\n"}
    )
    entries = await CronFileEntries.process(host, path)
    assert entries[0]["user"] == "root"
    assert entries[0]["command"] == "/bin/job"
    assert await CronFileEntries.process(SimulatedHost(name="h"), path) == []


async def test_cron_files_projects_only_direct_non_hidden_regular_files():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/cron.d/b": b"@daily app /bin/b\n",
            "/etc/cron.d/a": b"0 2 * * * root /bin/a\n",
            "/etc/cron.d/nested/c": b"0 2 * * * root /bin/c\n",
            "/etc/cron.d/.hidden": b"0 2 * * * root /bin/hidden\n",
            "/tmp/other": b"ignored",
        },
    )
    files = await CronFiles.process(host)
    assert list(files) == ["/etc/cron.d/a", "/etc/cron.d/b"]


def test_cron_file_descriptors_render_and_hash():
    upload = CronFileUploadCommand(content="0 2 * * * root /bin/job\n", dest=_SYSTEM_SPOOL)
    install = CronFileInstallCommand(spool=_SYSTEM_SPOOL, dest="/etc/cron.d/backup")
    remove = CronFileRemoveCommand(path="/etc/cron.d/backup")
    assert str(upload) == f"scp <cron.d file> -> {_SYSTEM_SPOOL}"
    assert hash(upload) == hash(
        CronFileUploadCommand(content=upload.content, dest=_SYSTEM_SPOOL)
    )
    spool_dir = _SYSTEM_SPOOL.rsplit("/", 1)[0]
    assert install.shell() == (
        f"sh -c 'mkdir -p /etc/cron.d && cp -- {_SYSTEM_SPOOL} /etc/cron.d/backup && "
        f"chown root:root /etc/cron.d/backup && chmod 0644 /etc/cron.d/backup && "
        f"rm -rf {spool_dir}'"
    )
    assert remove.shell() == "rm -f -- /etc/cron.d/backup"
    assert _cron_file_spool_path("/etc/cron.d/backup") == _SYSTEM_SPOOL
    assert _cron_file_spool_path("/etc/cron.d/other") != _SYSTEM_SPOOL


async def test_cron_file_operation_round_trips_through_the_install_seam():
    host = SimulatedHost(name="h")
    request = op(
        crontab.cron_file,
        path="backup",
        command="/bin/job",
        user="root",
        minute=0,
        hour=2,
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.remote_files["/etc/cron.d/backup"] == b"0 2 * * * root /bin/job\n"
    assert _SYSTEM_SPOOL not in host.remote_files
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []


async def test_cron_file_install_repairs_existing_ownership():
    path = "/etc/cron.d/backup"
    host = SimulatedHost(
        name="h",
        remote_files={path: b"0 2 * * * root /bin/old\n", _SYSTEM_SPOOL: b"new"},
        existing_files={path},
        file_stats={
            path: {"user": "app", "group": "app", "mode": 600, "size": 25}
        },
    )
    await send_command(
        host,
        CronFileInstallCommand(spool=_SYSTEM_SPOOL, dest=path),
        sudo=True,
    )
    assert host.remote_files[path] == b"new"
    assert host.file_stats[path]["user"] == "root"
    assert host.file_stats[path]["group"] == "root"
    assert host.file_stats[path]["mode"] == 644


async def test_cron_file_remove_round_trips_through_the_seam():
    path = "/etc/cron.d/backup"
    host = SimulatedHost(
        name="h", remote_files={path: b"0 2 * * * root /bin/job\n"}
    )
    request = op(
        crontab.cron_file,
        path=path,
        command="/bin/job",
        user="root",
        present=False,
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    await send_command(host, commands[0], sudo=True)
    assert path not in host.remote_files
    assert path not in host.existing_files
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []


def schedule_system_backup(host: Host) -> Generator[OperationRequest]:
    yield op(
        crontab.cron_file,
        name="System backup",
        path="backup",
        command="/bin/job",
        user="root",
        minute=0,
        hour=2,
        sudo=True,
    )


async def test_cron_file_end_to_end_plan_apply_and_convergence():
    plans, report, hosts = await run(
        INVENTORY, schedule_system_backup, host_factory=empty_factory
    )
    assert [p.changed for p in plans["web1"]] == [True]
    assert report is not None
    for host in hosts:
        assert host.remote_files["/etc/cron.d/backup"] == b"0 2 * * * root /bin/job\n"
        assert host.file_stats["/etc/cron.d/backup"]["mode"] == 644
    _runtimes, plans = await run_prepare(hosts, schedule_system_backup)
    assert [p.changed for p in plans["web1"]] == [False]


# --- Exports -------------------------------------------------------------------


def test_crontab_exports():
    import inspect

    import reemote

    # The fact and descriptors are exported from the namespace and the top level.
    for symbol in (
        CronFile,
        CronFileEntries,
        CronFiles,
        CronFileUploadCommand,
        CronFileInstallCommand,
        CronFileRemoveCommand,
        Crontab,
        CrontabEntries,
        CrontabUploadCommand,
        CrontabInstallCommand,
    ):
        assert getattr(crontab, symbol.__name__) is symbol
        assert getattr(reemote, symbol.__name__) is symbol
    # The entry shape rides along on the namespace (its docs home), like the
    # other modules' entry TypedDicts.
    assert crontab.CrontabEntry is CrontabEntry
    assert crontab.CronFileEntry is CronFileEntry
    # The operation is reached through the namespace; the ``crontab`` name in
    # the top-level ``__all__`` is the namespace package, not the operation.
    assert inspect.isasyncgenfunction(crontab.crontab)
    assert inspect.isasyncgenfunction(crontab.cron_file)
    assert "cron_file" in crontab.__all__
    assert "crontab" in crontab.__all__
    assert "crontab" in reemote.__all__
    assert reemote.crontab is crontab
