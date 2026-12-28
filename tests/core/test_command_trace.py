# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the execution trace point (``reemote.trace``).

Covers the context-var sink itself (nesting, asyncio task propagation,
restoration on exceptions and when a callback raises), command traces from
every ``Host`` wrapper that rides the transport seam (including the
credential-free rendering of an elevated command and the suppressed askpass
setup script) and from the simulated, transfer and wait branches of
``send_command``, and fact traces from ``FactCache.get``, ``gather_fact``,
``load_fact`` (nested/direct loads), a wave fact barrier and the wait
polling loops (``WaitForFactCommand``, ``LxdOperationWaitCommand`` and
``ComposeUpCheckCommand``).
"""

import asyncio
import types
from dataclasses import dataclass

import pytest

from reemote import (
    CommandError,
    CommandNotFoundError,
    CommandTrace,
    FactTrace,
    FileExists,
    Host,
    PrivilegeError,
    Shell,
    act,
    run_waves,
    trace_events,
)
from reemote import (
    fact as fact_barrier,
)
from reemote.actions import gather_action
from reemote.commands import (
    StringCommand,
    TransferCommand,
    WaitCommand,
    WaitTimeoutError,
)
from reemote.core import FactCache
from reemote.drivers import gather_fact, send_command
from reemote.hosts import _ASKPASS_SETUP
from reemote.modules.docker_compose_v2.docker_compose_v2 import (
    ComposeProjectServices,
    ComposeUpCheckCommand,
)
from reemote.modules.lxd.lxd import LxdOperations, LxdOperationWaitCommand
from reemote.modules.server.server import WaitForFactCommand
from reemote.trace import (
    fact_name,
    load_fact,
    notify_command,
)
from tests.simulated_host import SimulatedHost


class _ShellHost(Host):
    """A ``Host`` whose transport returns a canned result for every shell."""

    def __init__(self, name="web1", *, exit_status=0, stdout="", stderr=""):
        super().__init__(name=name, connection={"address": "10.0.0.1"})
        self.exit_status = exit_status
        self.stdout = stdout
        self.stderr = stderr
        self.shells: list[str] = []

    async def _run_shell(self, shell: str):
        self.shells.append(shell)
        return types.SimpleNamespace(
            exit_status=self.exit_status,
            stdout=self.stdout,
            stderr=self.stderr,
        )


class _CountingFact:
    """A fact that records how many times its ``process`` ran."""

    calls = 0

    @classmethod
    async def process(cls, host):
        cls.calls += 1
        return f"{host.name}-value"


class _FailingFact:
    """A fact whose ``process`` raises."""

    @classmethod
    async def process(cls, host):
        raise RuntimeError("fact failed")


class _NestedFact:
    """A fact that loads another fact directly through ``load_fact``."""

    @classmethod
    async def process(cls, host):
        return await load_fact(_CountingFact, host)


@dataclass(frozen=True)
class _TransferOk(TransferCommand):
    """A transfer that succeeds without touching a transport."""

    def __str__(self) -> str:
        return "scp /tmp/local remote:/tmp/remote"

    async def transfer(self, host: Host) -> None:
        return None


@dataclass(frozen=True)
class _TransferFails(TransferCommand):
    """A transfer that fails with a ``CommandError``."""

    error: CommandError

    def __str__(self) -> str:
        return "scp /tmp/local remote:/tmp/remote"

    async def transfer(self, host: Host) -> None:
        raise self.error


@dataclass(frozen=True)
class _WaitOk(WaitCommand):
    """A wait that is satisfied on the first poll."""

    def __str__(self) -> str:
        return "wait for demo to be ready"

    async def wait(self, host: Host) -> str:
        return "ready after 1 poll(s)"


@dataclass(frozen=True)
class _WaitTimesOut(WaitCommand):
    """A wait that raises ``WaitTimeoutError``."""

    error: WaitTimeoutError

    def __str__(self) -> str:
        return "wait for demo to be ready"

    async def wait(self, host: Host) -> str:
        raise self.error


# --- the context-var sink ------------------------------------------------------


async def test_trace_events_restores_previous_callback():
    outer: list[object] = []
    inner: list[object] = []

    with trace_events(outer.append):
        notify_command("web1", "echo one", None)
        with trace_events(inner.append):
            notify_command("web1", "echo two", None)
        notify_command("web1", "echo three", None)

    notify_command("web1", "echo four", None)

    assert [event.command for event in outer] == ["echo one", "echo three"]
    assert [event.command for event in inner] == ["echo two"]


async def test_trace_callback_propagates_into_gathered_tasks():
    events: list[object] = []

    async def task(command: str) -> None:
        await asyncio.sleep(0)
        notify_command("web1", command, None)

    with trace_events(events.append):
        await asyncio.gather(task("echo one"), task("echo two"))

    assert sorted(event.command for event in events) == ["echo one", "echo two"]


async def test_trace_events_restores_on_exception():
    events: list[object] = []

    with pytest.raises(RuntimeError, match="boom"), trace_events(events.append):
        notify_command("web1", "echo one", None)
        raise RuntimeError("boom")

    notify_command("web1", "echo two", None)
    assert [event.command for event in events] == ["echo one"]


async def test_trace_events_restores_sink_when_callback_raises():
    outer: list[object] = []

    def boom(event):
        raise RuntimeError("sink failed")

    with trace_events(outer.append):
        with pytest.raises(RuntimeError, match="sink failed"), trace_events(boom):
            notify_command("web1", "echo one", None)
        notify_command("web1", "echo two", None)

    assert [event.command for event in outer] == ["echo two"]


# --- command traces from the Host wrappers -------------------------------------


async def test_run_shell_traces_command_and_output():
    events: list[object] = []
    host = _ShellHost(stdout="hello\n")

    with trace_events(events.append):
        assert await host.run_shell("echo hello") == "hello\n"

    assert events == [
        CommandTrace(
            host="web1",
            command="echo hello",
            exit_status=0,
            stdout="hello\n",
            stderr="",
        )
    ]


async def test_run_shell_result_traces_before_returning_raw_result():
    events: list[object] = []
    host = _ShellHost(exit_status=3, stdout="out", stderr="err")

    with trace_events(events.append):
        result = await host.run_shell_result("probe")

    assert result.exit_status == 3
    assert result.stdout == "out"
    assert result.stderr == "err"
    assert events == [
        CommandTrace(
            host="web1", command="probe", exit_status=3, stdout="out", stderr="err"
        )
    ]


async def test_run_shell_traces_failed_command_before_raising():
    events: list[object] = []
    host = _ShellHost(exit_status=1, stderr="boom")

    with trace_events(events.append), pytest.raises(CommandError) as excinfo:
        await host.run_shell("false", check=True)

    assert excinfo.value.exit_status == 1
    assert events == [
        CommandTrace(
            host="web1", command="false", exit_status=1, stdout="", stderr="boom"
        )
    ]


async def test_run_shell_traces_command_not_found_before_raising():
    events: list[object] = []
    host = _ShellHost(exit_status=127, stderr="sh: nope: not found")

    with trace_events(events.append), pytest.raises(CommandNotFoundError):
        await host.run_shell("nope")

    assert events == [
        CommandTrace(
            host="web1",
            command="nope",
            exit_status=127,
            stdout="",
            stderr="sh: nope: not found",
        )
    ]


async def test_run_shell_check_false_nonzero_trace_is_marked_tolerated():
    events: list[object] = []
    host = _ShellHost(exit_status=1, stderr="not found")

    with trace_events(events.append):
        assert await host.run_shell("test -e /absent") == ""

    assert len(events) == 1
    assert events[0].tolerated is True


async def test_run_shell_result_tolerated_exit_never_marks_zero_or_127():
    events: list[object] = []

    with trace_events(events.append):
        await _ShellHost(exit_status=3).run_shell_result(
            "probe", tolerated_exit=True
        )
        await _ShellHost(exit_status=0).run_shell_result(
            "ok", tolerated_exit=True
        )
        await _ShellHost(exit_status=127).run_shell_result(
            "missing", tolerated_exit=True
        )

    assert [event.tolerated for event in events] == [True, False, False]


async def test_privileged_command_trace_is_credential_free():
    events: list[object] = []
    host = _ShellHost(stdout="/tmp/askpass")
    host.privilege = {"sudo_password": "s3cret"}

    with trace_events(events.append):
        assert await host.run_shell_privileged("id -u", sudo=True) == "/tmp/askpass"
        await host.run_shell_privileged_result("id -u", sudo=True)

    assert events == [
        CommandTrace(
            host="web1",
            command="sudo id -u",
            exit_status=0,
            stdout="/tmp/askpass",
            stderr="",
        ),
        CommandTrace(
            host="web1",
            command="sudo id -u",
            exit_status=0,
            stdout="/tmp/askpass",
            stderr="",
        ),
    ]
    assert all("s3cret" not in event.command for event in events)
    # The askpass helper setup ran once (untraced) before the two executions,
    # and the execution strings really do carry the askpass password.
    assert len(host.shells) == 3
    assert host.shells[0] == _ASKPASS_SETUP
    assert "s3cret" in host.shells[1]


async def test_privilege_error_still_traces_credential_free_command():
    events: list[object] = []
    host = _ShellHost(
        exit_status=1,
        stdout="/tmp/askpass",
        stderr="sudo: a password is required",
    )
    host.privilege = {"sudo_password": "s3cret"}

    with trace_events(events.append), pytest.raises(PrivilegeError):
        await host.run_shell_privileged("id -u", sudo=True)

    assert events == [
        CommandTrace(
            host="web1",
            command="sudo id -u",
            exit_status=1,
            stdout="/tmp/askpass",
            stderr="sudo: a password is required",
        )
    ]
    assert "s3cret" not in events[0].command


async def test_privilege_tool_probe_traces_its_probe_command():
    events: list[object] = []
    host = _ShellHost()

    with trace_events(events.append):
        assert await host.privilege_tool_probe("sudo") == "usable"

    assert events == [
        CommandTrace(
            host="web1", command="sudo -n true", exit_status=0, stdout="", stderr=""
        )
    ]


# --- fact traces ---------------------------------------------------------------


async def test_fact_cache_emits_fact_trace_once_on_a_miss():
    _CountingFact.calls = 0
    events: list[object] = []
    cache = FactCache(_ShellHost(), "prepare")

    with trace_events(events.append):
        assert await cache.get(_CountingFact) == "web1-value"
        assert await cache.get(_CountingFact) == "web1-value"

    assert _CountingFact.calls == 1
    assert events == [FactTrace(host="web1", fact=fact_name(_CountingFact))]
    assert events[0].fact.endswith("._CountingFact")


async def test_fact_cache_emits_no_fact_trace_when_process_raises():
    events: list[object] = []
    cache = FactCache(_ShellHost(), "prepare")

    with trace_events(events.append), pytest.raises(
        RuntimeError, match="fact failed"
    ):
        await cache.get(_FailingFact)

    assert events == []


async def test_gather_fact_emits_one_fact_trace_per_host():
    events: list[object] = []
    hosts = [_ShellHost("alpha"), _ShellHost("beta")]

    with trace_events(events.append):
        results = await gather_fact(hosts, _CountingFact)

    assert results == {"alpha": "alpha-value", "beta": "beta-value"}
    assert set(events) == {
        FactTrace(host="alpha", fact=fact_name(_CountingFact)),
        FactTrace(host="beta", fact=fact_name(_CountingFact)),
    }


async def test_gather_fact_does_not_trace_a_failing_host():
    events: list[object] = []
    hosts = [_ShellHost("alpha"), _ShellHost("beta")]

    with trace_events(events.append), pytest.raises(
        RuntimeError, match="fact failed"
    ):
        await gather_fact(hosts, _FailingFact)

    assert events == []


async def test_wait_fact_command_emits_a_fact_trace_per_poll():
    events: list[object] = []
    host = _ShellHost(stdout="not yet")
    command = WaitForFactCommand(
        fact_cls=_CountingFact,
        predicate=lambda value: True,
        timeout=1.0,
        interval=0.0,
    )

    with trace_events(events.append):
        await command.wait(host)

    assert events == [FactTrace(host="web1", fact=fact_name(_CountingFact))]


# --- wave barrier and action traces --------------------------------------------


INVENTORY = [
    {"host": "web1", "family": "RedHat", "connection": {}},
]


def _host_factory(entry: dict) -> Host:
    host = SimulatedHost.from_inventory(entry)
    host.existing_files.add("/etc/motd")
    host.shell_results["echo hi"] = {
        "exit_status": 0,
        "stdout": "hi\n",
        "stderr": "",
    }
    return host


async def test_wave_fact_and_action_barriers_trace():
    events: list[object] = []

    def deploy(host: Host):
        yield fact_barrier(FileExists, "/etc/motd")
        yield act(Shell, command="echo hi", name="greet")

    with trace_events(events.append):
        await run_waves(INVENTORY, deploy, host_factory=_host_factory)

    assert FactTrace(host="web1", fact=fact_name(FileExists)) in events
    assert CommandTrace(
        host="web1", command="echo hi", exit_status=0, stdout="hi\n", stderr=""
    ) in events


async def test_gather_action_traces_the_shell_command():
    events: list[object] = []

    with trace_events(events.append):
        await gather_action(
            [_host_factory(INVENTORY[0])],
            Shell,
            command="echo hi",
        )

    assert events == [
        CommandTrace(
            host="web1", command="echo hi", exit_status=0, stdout="hi\n", stderr=""
        )
    ]


# --- nested facts and non-shell command traces ---------------------------------


async def test_nested_fact_load_traces_inner_and_outer_facts():
    events: list[object] = []

    with trace_events(events.append):
        value = await load_fact(_NestedFact, _ShellHost())

    assert value == "web1-value"
    assert events == [
        FactTrace(host="web1", fact=fact_name(_CountingFact)),
        FactTrace(host="web1", fact=fact_name(_NestedFact)),
    ]


async def test_load_fact_emits_no_trace_when_process_raises():
    events: list[object] = []

    with trace_events(events.append), pytest.raises(
        RuntimeError, match="fact failed"
    ):
        await load_fact(_FailingFact, _ShellHost())

    assert events == []


async def test_send_command_traces_simulated_host_command():
    events: list[object] = []
    host = _host_factory(INVENTORY[0])

    with trace_events(events.append):
        await send_command(host, StringCommand("echo hi"), env={"FOO": "bar"})

    assert events == [
        CommandTrace(
            host="web1",
            command="env FOO=bar echo hi",
            exit_status=0,
            stdout="",
            stderr="",
        )
    ]


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"sudo": True}, "sudo -u deploy echo hi"),
        ({"su": True}, "su ops -c 'echo hi'"),
        ({"doas": True}, "doas -n -u admin echo hi"),
        (
            {"sudo": True, "su": True, "doas": True},
            "doas -n -u admin sudo -u deploy su ops -c 'echo hi'",
        ),
    ],
)
async def test_send_command_traces_elevated_simulated_host_with_run_as_users(
    flags, expected
):
    events: list[object] = []
    entry = {
        "host": "web1",
        "family": "RedHat",
        "connection": {},
        "privilege": {
            "sudo_user": "deploy",
            "su_user": "ops",
            "doas_user": "admin",
        },
    }
    host = SimulatedHost.from_inventory(entry)

    with trace_events(events.append):
        await send_command(host, StringCommand("echo hi"), **flags)

    assert events == [
        CommandTrace(
            host="web1",
            command=expected,
            exit_status=0,
            stdout="",
            stderr="",
        )
    ]


async def test_send_command_traces_transfer_success():
    events: list[object] = []

    with trace_events(events.append):
        await send_command(_ShellHost(), _TransferOk())

    assert events == [
        CommandTrace(
            host="web1",
            command="scp /tmp/local remote:/tmp/remote",
            exit_status=0,
            stdout="",
            stderr="",
        )
    ]


async def test_send_command_traces_failed_transfer_before_raising():
    events: list[object] = []
    error = CommandError(
        "web1", "scp /tmp/local remote:/tmp/remote", 1, "Permission denied"
    )

    with trace_events(events.append), pytest.raises(CommandError) as excinfo:
        await send_command(_ShellHost(), _TransferFails(error))

    assert excinfo.value is error
    assert events == [
        CommandTrace(
            host="web1",
            command="scp /tmp/local remote:/tmp/remote",
            exit_status=1,
            stdout="",
            stderr="Permission denied",
        )
    ]


async def test_send_command_traces_wait_success():
    events: list[object] = []

    with trace_events(events.append):
        await send_command(_ShellHost(), _WaitOk())

    assert events == [
        CommandTrace(
            host="web1",
            command="wait for demo to be ready",
            exit_status=0,
            stdout="ready after 1 poll(s)",
            stderr="",
        )
    ]


async def test_send_command_traces_wait_timeout_before_raising():
    events: list[object] = []
    error = WaitTimeoutError("host web1: wait for demo -- condition not met")

    with trace_events(events.append), pytest.raises(WaitTimeoutError) as excinfo:
        await send_command(_ShellHost(), _WaitTimesOut(error))

    assert excinfo.value is error
    assert events == [
        CommandTrace(
            host="web1",
            command="wait for demo to be ready",
            exit_status=1,
            stdout="",
            stderr="host web1: wait for demo -- condition not met",
        )
    ]


async def test_lxd_operation_wait_emits_fact_trace_per_poll():
    events: list[object] = []
    host = SimulatedHost(name="web1", lxd_operations=[])
    cmd = LxdOperationWaitCommand(operation_id="op1", timeout=0.0, interval=0.0)

    with trace_events(events.append):
        outcome = await cmd.wait(host)

    assert outcome == "operation op1 finished after 1 poll(s)"
    assert events == [FactTrace(host="web1", fact=fact_name(LxdOperations))]


async def test_lxd_operation_wait_timeout_emits_fact_trace_per_poll():
    events: list[object] = []
    host = SimulatedHost(name="web1", lxd_operations=[{"id": "op1"}])
    cmd = LxdOperationWaitCommand(operation_id="op1", timeout=0.0, interval=0.0)

    with trace_events(events.append), pytest.raises(WaitTimeoutError):
        await cmd.wait(host)

    assert events == [FactTrace(host="web1", fact=fact_name(LxdOperations))]


async def test_compose_up_check_emits_fact_trace_for_the_poll():
    events: list[object] = []
    host = SimulatedHost(
        name="web1",
        docker_compose_services={
            ("/srv/app", (), "app"): [
                {"Service": "web", "State": "running", "Health": "healthy"}
            ]
        },
    )
    cmd = ComposeUpCheckCommand(
        "/srv/app",
        project_name="app",
        services=("web",),
        require_healthy=True,
        timeout=0.0,
        interval=0.0,
    )

    with trace_events(events.append):
        outcome = await cmd.wait(host)

    assert outcome == "Compose services ready after 1 poll(s)"
    assert events == [
        FactTrace(host="web1", fact=fact_name(ComposeProjectServices))
    ]
