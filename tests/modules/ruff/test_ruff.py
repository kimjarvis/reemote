# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for Ruff behavior not expressible as YAML fixtures.

Fixture leaves under ``tests/fixtures/modules/ruff/`` cover fact command
rendering and parsing, ``installed``/``config``/``fix``/``format``/``check``
plans, reasons, elevation, and body ``ValueError``/``OperationError`` gates.
The pytests below keep only what the fixture harness does not model:
``SimulatedHost`` seams and deep-copy semantics, ``send_command`` state
mutators, fact exit-127 errors (fact fixtures have no ``exception:`` support),
pure ``_toml_dumps``/``_has_applicable_fix`` helpers (nested tuple TOML values
and non-finite floats), unknown ``**kwargs`` absorption, end-to-end
``run``/``run_prepare``+``run_apply`` convergence, and public exports.
"""

import tomllib
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, OperationRequest, op
from reemote.drivers import (
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import ruff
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


# --- Fact seams and transport errors ------------------------------------------


async def test_ruff_version_simulated_seam():
    assert await RuffVersion.process(SimulatedHost(name="h")) is None
    assert (
        await RuffVersion.process(SimulatedHost(name="h", ruff_version="0.8.2"))
        == "0.8.2"
    )


async def test_ruff_path_simulated_seam():
    assert await RuffPath.process(SimulatedHost(name="h")) is None
    assert (
        await RuffPath.process(
            SimulatedHost(name="h", ruff_path="/root/.local/bin/ruff")
        )
        == "/root/.local/bin/ruff"
    )


async def test_ruff_check_issues_seam_copies_nested_diagnostics():
    host = SimulatedHost(name="h", ruff_check_issues=[issue()])
    answer = await RuffCheckIssues.process(host)
    answer[0]["location"]["row"] = 99
    answer[0]["fix"]["edits"].append({"content": "tampered"})
    assert host.ruff_check_issues == [issue()]
    assert await RuffCheckIssues.process(SimulatedHost(name="h")) == []


async def test_ruff_format_diff_simulated_seam():
    host = SimulatedHost(name="h", ruff_format_diff="a diff")
    assert await RuffFormatDiff.process(host) == "a diff"
    assert await RuffFormatDiff.process(SimulatedHost(name="h")) == ""


async def test_ruff_lint_and_format_facts_exit_127_raise():
    for fact_cls in (RuffCheckIssues, RuffFormatDiff):
        host = CannedShellHost("", exit_status=127, stderr="ruff: not found")
        with pytest.raises(CommandNotFoundError):
            await fact_cls.process(host)


# --- SimulatedHost install convergence and mutators -----------------------------


async def test_ruff_installed_apply_then_converges_on_simulated_host():
    host = SimulatedHost(name="h")
    request = OperationRequest(ruff.installed, kwargs={"version": "0.8.2"})
    ctx, commands = await materialize(host, request)
    assert ctx.changed

    for command in commands:
        await send_command(host, command)
    assert host.ruff_version == "0.8.2"
    assert host.ruff_path == "/usr/local/bin/ruff"

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert ctx.reason == "ruff 0.8.2 is installed"
    assert commands == []


async def test_ruff_installed_remove_send_command_clears_seams():
    host = SimulatedHost(
        name="h", ruff_version="0.8.2", ruff_path="/usr/local/bin/ruff"
    )
    ctx, commands = await materialize(
        host, OperationRequest(ruff.installed, kwargs={"present": False})
    )
    assert ctx.changed
    await send_command(host, commands[0])
    assert host.ruff_version == ""
    assert host.ruff_path == ""


# --- Pure TOML and applicability helpers ---------------------------------------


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


# --- Remaining operation seams and kwargs absorption ----------------------------


async def test_ruff_config_apply_then_converges_on_simulated_host():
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
    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/srv/app/ruff.toml"] == b"line-length = 88\n"

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []


async def test_ruff_descriptors_mutate_only_their_own_state():
    host = SimulatedHost(
        name="h",
        ruff_version="0.8.2",
        ruff_path="/usr/local/bin/ruff",
        ruff_check_issues=[
            issue(),
            issue(code="B900", applicability="unsafe"),
            issue(code="E501", applicability=None),
        ],
        ruff_format_diff="diff",
    )
    await send_command(host, RuffLintCommand((".",), (), (), None, None, True, False))
    assert [entry["code"] for entry in host.ruff_check_issues] == ["B900", "E501"]
    assert host.ruff_format_diff == "diff"

    await send_command(host, RuffLintCommand((".",), (), (), None, None, True, True))
    assert [entry["code"] for entry in host.ruff_check_issues] == ["E501"]
    assert host.ruff_format_diff == "diff"

    await send_command(host, RuffFormatCommand((".",), None, None))
    assert host.ruff_format_diff == ""
    assert host.ruff_version == "0.8.2"
    assert host.ruff_path == "/usr/local/bin/ruff"

    await send_command(host, RuffInstallCommand("uv", None, False))
    assert host.ruff_version == ""
    assert host.ruff_path == ""


async def test_ruff_operations_absorb_unknown_kwargs():
    host = SimulatedHost(name="h")
    for op_func in (ruff.installed, ruff.config, ruff.fix, ruff.format, ruff.check):
        ctx, _commands = await materialize(
            host, OperationRequest(op_func, kwargs={"future_flag": True})
        )
        assert isinstance(ctx.reason, str) and ctx.reason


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
