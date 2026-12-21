# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for Ruff facts, operations, descriptors, and simulation."""

import json
import shlex
import tomllib
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, OperationError, OperationRequest, op
from reemote.drivers import (
    command_shell,
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import ruff
from reemote.modules.files.files import (
    ChmodCommand,
    FileCommand,
    InstallCommand,
    InstallSpoolCommand,
)
from reemote.modules.ruff.ruff import (
    RuffCheckIssues,
    RuffFormatCommand,
    RuffFormatDiff,
    RuffInstallCommand,
    RuffIssue,
    RuffLintCommand,
    RuffPath,
    RuffVersion,
    _has_applicable_fix,
    _toml_dumps,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Return fixed shell output and status while recording the command."""

    def __init__(self, stdout: str = "", *, exit_status: int = 0, stderr: str = ""):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self.last_shell: str | None = None

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.last_shell = shell
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


def materialize(host: Host, request: OperationRequest):
    async def prepare():
        ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
        commands = [command async for command in request.func(ctx, **request.kwargs)]
        return ctx, commands

    return prepare()


def issue(
    code: str = "F401",
    *,
    applicability: str | None = "safe",
    filename: str = "/srv/app/main.py",
    row: int = 1,
    column: int = 1,
) -> dict:
    fix = None
    if applicability is not None:
        fix = {
            "applicability": applicability,
            "message": "Remove the unused import",
            "edits": [],
        }
    return {
        "code": code,
        "message": "`os` imported but unused",
        "filename": filename,
        "location": {"row": row, "column": column},
        "end_location": {"row": row, "column": column + 2},
        "fix": fix,
        "name": "unused-import",
        "severity": "diagnostic",
        "url": f"https://docs.astral.sh/ruff/rules/{code.lower()}",
        "noqa_row": row,
    }


# --- Facts -------------------------------------------------------------------


def test_ruff_version_and_path_commands_are_guarded():
    assert RuffVersion.COMMAND == (
        "command -v ruff >/dev/null 2>&1 || exit 0; ruff --version"
    )
    assert RuffPath.COMMAND == "command -v ruff 2>/dev/null || true"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("ruff 0.17.2\n", "0.17.2"),
        ("ruff 0.8.2 (abc 2025-01-01)\n", "0.8.2"),
        ("0.8.2\n", "0.8.2"),
        ("\n", None),
        ("ruff\n", None),
    ],
)
def test_ruff_version_parse(output, expected):
    assert RuffVersion.parse(output.splitlines()) == expected


async def test_ruff_version_real_transport_and_seam():
    host = CannedShellHost("ruff 0.17.2\n")
    assert await RuffVersion.process(host) == "0.17.2"
    assert host.last_shell == RuffVersion.COMMAND
    assert await RuffVersion.process(CannedShellHost("")) is None
    assert await RuffVersion.process(SimulatedHost(name="h")) is None
    assert (
        await RuffVersion.process(SimulatedHost(name="h", ruff_version="0.8.2"))
        == "0.8.2"
    )


def test_ruff_path_parse_skips_blank_lines():
    assert RuffPath.parse(["\n", " /root/.local/bin/ruff \n"]) == (
        "/root/.local/bin/ruff"
    )
    assert RuffPath.parse([]) is None


async def test_ruff_path_real_transport_and_seam():
    host = CannedShellHost("/root/.local/bin/ruff\n")
    assert await RuffPath.process(host) == "/root/.local/bin/ruff"
    assert host.last_shell == RuffPath.COMMAND
    assert await RuffPath.process(CannedShellHost("")) is None
    assert await RuffPath.process(SimulatedHost(name="h")) is None
    assert (
        await RuffPath.process(
            SimulatedHost(name="h", ruff_path="/root/.local/bin/ruff")
        )
        == "/root/.local/bin/ruff"
    )


def test_ruff_check_issues_command_renders_options_and_quotes_paths():
    assert RuffCheckIssues.command() == "ruff check --output-format json ."
    command = RuffCheckIssues.command(
        ("src", "/tmp/a b;c"),
        select=("E", "F"),
        ignore=("E501",),
        config="/tmp/ruff config.toml",
        cwd="/srv/my app",
    )
    assert command == (
        f"cd {shlex.quote('/srv/my app')} && ruff check --output-format json "
        "--select E,F --ignore E501 "
        f"--config {shlex.quote('/tmp/ruff config.toml')} "
        f"src {shlex.quote('/tmp/a b;c')}"
    )
    assert shlex.quote("/tmp/a b;c") in command


async def test_ruff_check_issues_parses_json_with_exit_one():
    output = json.dumps([issue()])
    host = CannedShellHost(output, exit_status=1)
    assert await RuffCheckIssues.process(host) == [issue()]
    assert host.last_shell == RuffCheckIssues.command()


async def test_ruff_check_issues_parses_clean_json_with_exit_zero():
    host = CannedShellHost("[]")
    assert await RuffCheckIssues.process(host) == []


@pytest.mark.parametrize("output", ["", "not json", "{}", '[{"code": "F401"}, 3]'])
def test_ruff_check_issues_parse_is_total(output):
    expected = [{"code": "F401"}] if output.startswith('[{"code"') else []
    assert RuffCheckIssues.parse([output]) == expected


async def test_ruff_check_issues_missing_binary_raises():
    host = CannedShellHost("", exit_status=127, stderr="ruff: not found")
    with pytest.raises(CommandNotFoundError):
        await RuffCheckIssues.process(host)


async def test_ruff_check_issues_seam_copies_nested_diagnostics():
    host = SimulatedHost(name="h", ruff_check_issues=[issue()])
    answer = await RuffCheckIssues.process(host)
    answer[0]["location"]["row"] = 99
    answer[0]["fix"]["edits"].append({"content": "tampered"})
    assert host.ruff_check_issues == [issue()]
    assert await RuffCheckIssues.process(SimulatedHost(name="h")) == []


def test_ruff_format_diff_command_renders_options_and_quotes_paths():
    assert RuffFormatDiff.command() == "ruff format --check --diff ."
    assert RuffFormatDiff.command(
        ("src",), config="/tmp/ruff.toml", cwd="/srv/app"
    ) == "cd /srv/app && ruff format --check --diff --config /tmp/ruff.toml src"


async def test_ruff_format_diff_real_transport_with_exit_one():
    diff = "--- main.py\n+++ main.py\n@@ -1 +1 @@\n-x=1\n+x = 1\n"
    host = CannedShellHost(diff, exit_status=1)
    assert await RuffFormatDiff.process(host) == diff.rstrip("\n")
    assert host.last_shell == RuffFormatDiff.command()
    assert await RuffFormatDiff.process(CannedShellHost("", exit_status=1)) == ""


async def test_ruff_format_diff_seam_and_missing_binary():
    host = SimulatedHost(name="h", ruff_format_diff="a diff")
    assert await RuffFormatDiff.process(host) == "a diff"
    assert await RuffFormatDiff.process(SimulatedHost(name="h")) == ""
    with pytest.raises(CommandNotFoundError):
        await RuffFormatDiff.process(CannedShellHost("", exit_status=127))


# --- Installation -----------------------------------------------------------


@pytest.mark.parametrize(
    ("installer", "version", "present", "expected"),
    [
        ("uv", "0.8.2", True, "uv tool install --force ruff==0.8.2"),
        ("uv", None, True, "uv tool install --force ruff"),
        ("pipx", "0.8.2", True, "pipx install --force ruff==0.8.2"),
        ("pip", "0.8.2", True, "pip install --upgrade ruff==0.8.2"),
        ("uv", None, False, "uv tool uninstall ruff"),
        ("pipx", None, False, "pipx uninstall ruff"),
        ("pip", None, False, "pip uninstall -y ruff"),
    ],
)
def test_ruff_install_command_rendering(installer, version, present, expected):
    command = RuffInstallCommand(installer=installer, version=version, present=present)
    assert command.shell() == expected
    assert command_shell(command, sudo=True) == f"sudo {expected}"


def test_ruff_install_command_quotes_version_token():
    command = RuffInstallCommand(
        installer="uv", version="0.8.2; touch /tmp/bad", present=True
    )
    assert command.shell() == (
        "uv tool install --force 'ruff==0.8.2; touch /tmp/bad'"
    )


async def test_ruff_installed_missing_then_present():
    host = SimulatedHost(name="h")
    request = OperationRequest(ruff.installed, kwargs={"version": "0.8.2"})
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert ctx.reason == "ruff is not installed, will install it"
    assert commands == [RuffInstallCommand("uv", "0.8.2", True)]

    for command in commands:
        await send_command(host, command)
    assert host.ruff_version == "0.8.2"
    assert host.ruff_path == "/usr/local/bin/ruff"

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert ctx.reason == "ruff 0.8.2 is installed"
    assert commands == []


async def test_ruff_installed_unpinned_accepts_any_version():
    host = SimulatedHost(name="h", ruff_version="0.17.2")
    ctx, commands = await materialize(host, OperationRequest(ruff.installed))
    assert not ctx.changed
    assert commands == []


async def test_ruff_installed_version_mismatch_reinstalls():
    host = SimulatedHost(name="h", ruff_version="0.7.0")
    ctx, commands = await materialize(
        host, OperationRequest(ruff.installed, kwargs={"version": "0.8.2"})
    )
    assert ctx.changed
    assert "differs from 0.8.2" in ctx.reason
    assert commands == [RuffInstallCommand("uv", "0.8.2", True)]


async def test_ruff_installed_bin_dir_asserts_placement():
    host = SimulatedHost(
        name="h", ruff_version="0.8.2", ruff_path="/root/.local/bin/ruff"
    )
    request = OperationRequest(
        ruff.installed, kwargs={"bin_dir": "/root/.local/bin"}
    )
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []

    request = OperationRequest(
        ruff.installed, kwargs={"bin_dir": "/usr/local/bin"}
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert "not installed in /usr/local/bin" in ctx.reason
    assert commands == [RuffInstallCommand("uv", None, True)]


async def test_ruff_installed_removal_and_absent_removal():
    host = SimulatedHost(name="h")
    absent = OperationRequest(ruff.installed, kwargs={"present": False})
    ctx, commands = await materialize(host, absent)
    assert not ctx.changed
    assert ctx.reason == "ruff is not installed"
    assert commands == []

    host.ruff_version = "0.8.2"
    host.ruff_path = "/usr/local/bin/ruff"
    ctx, commands = await materialize(host, absent)
    assert ctx.changed
    assert commands == [RuffInstallCommand("uv", None, False)]
    await send_command(host, commands[0])
    assert host.ruff_version == ""
    assert host.ruff_path == ""


async def test_ruff_installed_rejects_unknown_installer():
    with pytest.raises(ValueError, match="installer must be"):
        await materialize(
            SimulatedHost(name="h"),
            OperationRequest(ruff.installed, kwargs={"installer": "standalone"}),
        )


# --- Configuration ----------------------------------------------------------


def test_ruff_toml_serialization_is_deterministic_and_valid():
    config = (
        ("line-length", 88),
        ("target-version", "py313"),
        ("lint", (("select", ("E", "F", "I")), ("ignore", ("E501",)))),
        ("format", (("quote-style", "double"), ("skip-magic-trailing-comma", True))),
        ("extend-exclude", ("build", "dist")),
        ("preview", True),
        ("indent-width", 4),
    )
    rendered = _toml_dumps(config)
    assert rendered == _toml_dumps(config)
    assert tomllib.loads(rendered) == {
        "line-length": 88,
        "target-version": "py313",
        "lint": {"select": ["E", "F", "I"], "ignore": ["E501"]},
        "format": {"quote-style": "double", "skip-magic-trailing-comma": True},
        "extend-exclude": ["build", "dist"],
        "preview": True,
        "indent-width": 4,
    }


def test_ruff_toml_serializes_quoted_keys_floats_and_empty_values():
    rendered = _toml_dumps(
        (("not a bare key", "line\u2028separator"), ("ratio", 1.5), ("empty", ()))
    )
    assert tomllib.loads(rendered) == {
        "not a bare key": "line\u2028separator",
        "ratio": 1.5,
        "empty": [],
    }
    assert _toml_dumps(()) == ""


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"mutable": 1}, None])
def test_ruff_toml_rejects_unsupported_values(value):
    with pytest.raises(ValueError):
        _toml_dumps((("bad", value),))


async def test_ruff_config_creates_content_through_install():
    host = SimulatedHost(name="h")
    request = OperationRequest(
        ruff.config,
        kwargs={
            "path": "/srv/app/ruff.toml",
            "config": (("line-length", 88),),
            "user": "app",
            "group": "app",
            "mode": "0640",
        },
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert "content /srv/app/ruff.toml is absent" in ctx.reason
    assert isinstance(commands[0], InstallSpoolCommand)
    assert commands[0].content == "line-length = 88\n"
    assert isinstance(commands[1], InstallCommand)
    assert commands[1].dest == "/srv/app/ruff.toml"
    assert commands[1].mode == 640
    assert commands[1].user == "app"
    assert commands[1].group == "app"

    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/srv/app/ruff.toml"] == b"line-length = 88\n"

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []


async def test_ruff_config_converges_metadata_without_reinstalling_content():
    host = SimulatedHost(
        name="h",
        remote_files={"/srv/app/ruff.toml": b"line-length = 88\n"},
        file_stats={
            "/srv/app/ruff.toml": {
                "user": "root",
                "group": "root",
                "mode": 644,
            }
        },
    )
    ctx, commands = await materialize(
        host,
        OperationRequest(
            ruff.config,
            kwargs={"path": "/srv/app/ruff.toml", "config": (("line-length", 88),)},
        ),
    )
    assert not ctx.changed
    assert commands == []
    assert ctx.reason == "file /srv/app/ruff.toml already exists"

    ctx, commands = await materialize(
        host,
        OperationRequest(
            ruff.config,
            kwargs={
                "path": "/srv/app/ruff.toml",
                "config": (("line-length", 88),),
                "mode": "0600",
            },
        ),
    )
    assert ctx.changed
    assert commands == [ChmodCommand(path="/srv/app/ruff.toml", mode=600)]
    assert "mode 644 differs" in ctx.reason


async def test_ruff_config_removal_delegates_to_file_operation():
    host = SimulatedHost(
        name="h",
        remote_files={"/srv/app/ruff.toml": b"line-length = 88\n"},
        file_stats={
            "/srv/app/ruff.toml": {
                "user": "root",
                "group": "root",
                "mode": 644,
            }
        },
    )
    ctx, commands = await materialize(
        host,
        OperationRequest(
            ruff.config,
            kwargs={"path": "/srv/app/ruff.toml", "present": False},
        ),
    )
    assert ctx.changed
    assert commands == [FileCommand(path="/srv/app/ruff.toml", present=False)]


# --- Lint and format --------------------------------------------------------


@pytest.mark.parametrize(
    ("applicability", "unsafe", "expected"),
    [
        (None, False, False),
        ("safe", False, True),
        ("safe", True, True),
        ("unsafe", False, False),
        ("unsafe", True, True),
        ("display-only", True, False),
    ],
)
def test_ruff_fix_applicability(applicability, unsafe, expected):
    assert _has_applicable_fix(issue(applicability=applicability), unsafe) is expected


async def test_ruff_fix_skips_when_no_applicable_fix():
    host = SimulatedHost(
        name="h",
        ruff_check_issues=[
            issue(applicability=None),
            issue(code="B900", applicability="unsafe"),
        ],
    )
    ctx, commands = await materialize(host, OperationRequest(ruff.fix))
    assert not ctx.changed
    assert ctx.reason == "no applicable ruff fixes"
    assert commands == []


async def test_ruff_fix_renders_safe_command_and_mutates_simulation():
    host = SimulatedHost(
        name="h",
        ruff_check_issues=[
            issue(),
            issue(code="B900", applicability="unsafe"),
            issue(code="E501", applicability=None),
        ],
    )
    request = OperationRequest(
        ruff.fix,
        kwargs={
            "paths": ("src", "tests"),
            "select": ("E", "F"),
            "ignore": ("E501",),
            "config": "/srv/app/ruff.toml",
            "cwd": "/srv/my app",
        },
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert ctx.reason == "1 applicable ruff fix(es), will apply them"
    assert commands == [
        RuffLintCommand(
            paths=("src", "tests"),
            select=("E", "F"),
            ignore=("E501",),
            config="/srv/app/ruff.toml",
            cwd="/srv/my app",
            fix=True,
            unsafe_fixes=False,
        )
    ]
    assert commands[0].shell() == (
        f"cd {shlex.quote('/srv/my app')} && ruff check --fix --select E,F "
        "--ignore E501 --config /srv/app/ruff.toml src tests"
    )
    await send_command(host, commands[0])
    assert [entry["code"] for entry in host.ruff_check_issues] == ["B900", "E501"]


async def test_ruff_fix_includes_unsafe_only_when_requested():
    host = SimulatedHost(
        name="h", ruff_check_issues=[issue(code="B900", applicability="unsafe")]
    )
    ctx, commands = await materialize(
        host, OperationRequest(ruff.fix, kwargs={"unsafe_fixes": True})
    )
    assert ctx.changed
    assert commands[0].unsafe_fixes is True
    assert commands[0].shell() == "ruff check --fix --unsafe-fixes ."
    await send_command(host, commands[0])
    assert host.ruff_check_issues == []


async def test_ruff_format_noop_change_and_check_only_gate():
    clean = SimulatedHost(name="h")
    ctx, commands = await materialize(clean, OperationRequest(ruff.format))
    assert not ctx.changed
    assert ctx.reason == "ruff formatting is already correct"
    assert commands == []

    dirty = SimulatedHost(name="h", ruff_format_diff="--- a.py\n+++ a.py")
    request = OperationRequest(
        ruff.format,
        kwargs={"paths": ("src",), "config": "/srv/ruff.toml", "cwd": "/srv/app"},
    )
    ctx, commands = await materialize(dirty, request)
    assert ctx.changed
    assert commands == [
        RuffFormatCommand(paths=("src",), config="/srv/ruff.toml", cwd="/srv/app")
    ]
    assert commands[0].shell() == (
        "cd /srv/app && ruff format --config /srv/ruff.toml src"
    )
    await send_command(dirty, commands[0])
    assert dirty.ruff_format_diff == ""

    dirty.ruff_format_diff = "--- a.py\n+++ a.py"
    with pytest.raises(OperationError, match="ruff formatting check failed"):
        await materialize(
            dirty, OperationRequest(ruff.format, kwargs={"check_only": True})
        )


async def test_ruff_check_gate_success_and_failure():
    clean = SimulatedHost(name="h")
    ctx, commands = await materialize(clean, OperationRequest(ruff.check))
    assert not ctx.changed
    assert ctx.reason == "ruff check passed"
    assert commands == []

    dirty = SimulatedHost(
        name="h",
        ruff_check_issues=[issue(filename="/srv/app/main.py", row=3, column=7)],
    )
    with pytest.raises(
        OperationError,
        match=r"ruff check failed: /srv/app/main.py:3:7: F401",
    ):
        await materialize(dirty, OperationRequest(ruff.check))


async def test_ruff_descriptors_mutate_only_their_own_state():
    host = SimulatedHost(
        name="h",
        ruff_version="0.8.2",
        ruff_path="/usr/local/bin/ruff",
        ruff_check_issues=[issue()],
        ruff_format_diff="diff",
    )
    await send_command(host, RuffFormatCommand((".",), None, None))
    assert host.ruff_format_diff == ""
    assert len(host.ruff_check_issues) == 1
    await send_command(
        host, RuffLintCommand((".",), (), (), None, None, True, False)
    )
    assert host.ruff_check_issues == []
    await send_command(host, RuffInstallCommand("uv", None, False))
    assert host.ruff_version == ""
    assert host.ruff_path == ""


# --- Driver integration -----------------------------------------------------


INVENTORY = [
    {
        "host": "h",
        "family": "Ubuntu",
        "connection": {"address": "127.0.0.1", "username": "u"},
    }
]


def quality_deploy(host):
    yield op(ruff.installed, name="Install Ruff", version="0.8.2")
    yield op(
        ruff.fix,
        name="Fix lint",
        paths=("src",),
        select=("F401",),
        cwd="/srv/app",
    )
    yield op(ruff.format, name="Format", paths=("src",), cwd="/srv/app")


async def test_ruff_end_to_end_dry_apply_and_converged_noop():
    host = SimulatedHost(
        name="h",
        ruff_check_issues=[issue()],
        ruff_format_diff="--- main.py\n+++ main.py",
    )

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, quality_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert [entry.changed for entry in plans["h"]] == [True, True, True]
    assert "[changed: ruff is not installed" in format_plan(plans)
    assert host.ruff_version == ""
    assert len(host.ruff_check_issues) == 1
    assert host.ruff_format_diff

    _plans, report, _hosts = await run(
        INVENTORY, quality_deploy, host_factory=factory
    )
    log = format_log(report, show_commands=True)
    assert "$ uv tool install --force ruff==0.8.2" in log
    assert "$ cd /srv/app && ruff check --fix --select F401 src" in log
    assert "$ cd /srv/app && ruff format src" in log
    assert host.ruff_version == "0.8.2"
    assert host.ruff_check_issues == []
    assert host.ruff_format_diff == ""

    plans2, report2, _hosts2 = await run(
        INVENTORY, quality_deploy, host_factory=factory
    )
    assert [entry.changed for entry in plans2["h"]] == [False, False, False]
    assert "$ " not in format_log(report2, show_commands=True)


async def test_ruff_fix_twice_shows_per_step_fresh_cache_noop():
    def twice(host):
        yield op(ruff.fix, name="First fix")
        yield op(ruff.fix, name="Second fix")

    host = SimulatedHost(name="h", ruff_check_issues=[issue()])
    runtimes, plans = await run_prepare([host], twice)
    assert [entry.changed for entry in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, False]
    assert "$ ruff check --fix ." in format_log(report, show_commands=True)


# --- Exports -----------------------------------------------------------------


def test_ruff_public_exports():
    assert ruff.RuffIssue is RuffIssue
    for name in (
        "RuffVersion",
        "RuffPath",
        "RuffCheckIssues",
        "RuffFormatDiff",
        "RuffIssue",
        "RuffInstallCommand",
        "RuffLintCommand",
        "RuffFormatCommand",
    ):
        assert getattr(ruff, name) is globals()[name]
    for name in ("installed", "config", "fix", "format", "check"):
        assert callable(getattr(ruff, name))

    import reemote

    assert reemote.ruff is ruff
    for name in (
        "RuffVersion",
        "RuffPath",
        "RuffCheckIssues",
        "RuffFormatDiff",
        "RuffIssue",
        "RuffInstallCommand",
        "RuffLintCommand",
        "RuffFormatCommand",
    ):
        assert getattr(reemote, name) is globals()[name]
        assert name in reemote.__all__
    assert "ruff" in reemote.__all__
    assert not hasattr(reemote, "installed")
