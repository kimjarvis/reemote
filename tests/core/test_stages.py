# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the wave-loop stage stream (design doc sections 3, 4, 5).

Covers ``reemote.stages`` and the ``run_waves`` driver: the four barrier
descriptors and their normalization, the ``scoped`` report-path transform (send
forwarding, return propagation, nesting), each barrier kind executed end to end
against ``SimulatedHost`` (a fact's value, an action's ``Result``, a control
coroutine's return, a checkpoint's sliced ``ApplyReport``), the wave/rendezvous
mechanics (lockstep steps, per-host asymmetry, wave numbering), conservative
``dry`` mode (plan-not-apply, the first barrier marked ``unknown``) and full
preview stand-ins (action ``preview_result`` hooks, control ``preview`` values),
the contract guards
(wrong item, unyielded barrier, self-recursion, ``compose``/``sub_deploy``
rejecting a barrier), error aggregation and propagation, the ``WaveReport``
shape (``merged``/``tree``/``results``/empty), and preview failure containment
(per-host truncation, fatal sets and suspended-drop ``finally`` semantics).
"""

import dataclasses
import gc
import inspect
import warnings
from typing import ClassVar

import pytest

from reemote import (
    ActionInDeployError,
    ActionRequest,
    ApplyReport,
    Barrier,
    CheckpointRequest,
    CommandError,
    CommandNotFoundError,
    ConnectionTimeoutError,
    ControlRequest,
    DeployRequestError,
    FactRequest,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    LogEntry,
    OperationError,
    OperationRequest,
    PlannedOperation,
    PrivilegeError,
    PrivilegeUnavailableError,
    RoleRecursionError,
    Script,
    Shell,
    StageItem,
    StageRecord,
    UnhashableArgumentError,
    WaitForConnection,
    WaitTimeoutError,
    WaveReport,
    act,
    changed_hosts,
    checkpoint,
    compose,
    control,
    fact,
    files,
    format_results,
    format_waves,
    gather_action,
    op,
    run_waves,
    scoped,
    sub_deploy,
)
from reemote.core import _current_counter
from reemote.drivers import (
    _PREVIEW_FACT_FATAL_ERRORS,
    _PREVIEW_FATAL_ERRORS,
    WaveRuntime,
    _pull_contained,
)
from tests.simulated_host import SimulatedHost


# A ``when`` guard over static inventory data: stable and module-level, so both
# the skip decision and the request value are identical across hosts.
def is_redhat(host: Host) -> bool:
    return host.family == "RedHat"


async def _noop() -> None:
    """A control coroutine returning ``None`` (a legal barrier result)."""


async def _tag(prefix: str, value: object) -> str:
    """A control coroutine echoing its arguments, to prove send-back."""
    return f"{prefix}:{value}"


class _DownFact:
    """A fact whose ``process`` always fails to connect (aggregation tests)."""

    @classmethod
    async def process(cls, host: Host):
        raise HostConnectionError([(host.name, "10.0.0.1", OSError("down"))])


class _HooklessAction:
    """An action with no ``preview_result`` hook (unresolvable in a preview)."""

    @classmethod
    async def process(cls, host: Host):
        return None


class _RaisingPreviewAction:
    """An action whose ``preview_result`` hook raises."""

    @classmethod
    async def process(cls, host: Host):
        return None

    @classmethod
    def preview_result(cls):
        raise RuntimeError("hook failed")


# --- barrier descriptors: construction, normalization, frozen -----------------


def test_fact_constructor_builds_a_normalized_request():
    req = fact(FileExists, "/etc/motd", name="motd?")

    assert isinstance(req, FactRequest)
    assert req.fact_cls is FileExists
    assert req.args == ("/etc/motd",)
    assert req.kwargs == {}
    assert req.name == "motd?"
    assert req.scope == ()


def test_act_constructor_builds_an_action_request():
    req = act(Shell, command="echo hi", name="greet")

    assert isinstance(req, ActionRequest)
    assert req.action_cls is Shell
    assert req.kwargs == {"command": "echo hi"}
    assert req.name == "greet"


def test_checkpoint_constructor_takes_scope_keyword_only():
    assert checkpoint("done") == CheckpointRequest(name="done", scope=())
    assert checkpoint(scope=("apache",)).scope == ("apache",)


def test_control_constructor_builds_a_control_request():
    req = control(_tag, "arg", name="ctl")

    assert isinstance(req, ControlRequest)
    assert req.func is _tag
    assert req.args == ("arg",)
    assert req.name == "ctl"


def test_direct_construction_normalizes_sequences():
    # A list ``args``/``scope`` and an external ``kwargs`` dict are normalized,
    # so ``scoped``'s ``(label,) + item.scope`` always sees a tuple.
    req = FactRequest(fact_cls=FileExists, args=["/x"], kwargs={"a": 1}, scope=["r"])

    assert req.args == ("/x",)
    assert req.kwargs == {"a": 1}
    assert req.scope == ("r",)


def test_barriers_are_frozen():
    req = fact(FileExists, "/x")

    with pytest.raises(dataclasses.FrozenInstanceError):
        req.name = "other"


def test_barrier_union_matches_all_four_and_excludes_requests():
    for req in (
        fact(FileExists, "/x"),
        act(Shell, command="x"),
        checkpoint(),
        control(_noop),
    ):
        assert isinstance(req, Barrier)
        assert isinstance(req, StageItem)

    request = op(files.file, path="x")
    assert isinstance(request, OperationRequest)
    assert isinstance(request, StageItem)
    assert not isinstance(request, Barrier)


# --- scoped: the report-path transform ----------------------------------------


def _probe(host: Host):
    """A deploy that parks on a fact and returns the value sent back."""
    value = yield fact(FileExists, "/etc/motd")
    return value


def test_scoped_stamps_scope_on_a_barrier():
    gen = scoped("apache", _probe)(Host(name="web1"))

    item = next(gen)
    assert isinstance(item, FactRequest)
    assert item.scope == ("apache",)


def test_scoped_forwards_send_and_propagates_the_return_value():
    gen = scoped("apache", _probe)(Host(name="web1"))
    next(gen)  # park on the fact

    # The value sent in reaches the inner generator's ``yield``, and the inner
    # ``return`` propagates back out through the wrapper.
    with pytest.raises(StopIteration) as stop:
        gen.send(True)
    assert stop.value.value is True


def test_scoped_nests_outermost_label_first():
    gen = scoped("outer", scoped("inner", _probe))(Host(name="web1"))

    assert next(gen).scope == ("outer", "inner")


def test_scoped_stamps_requests_without_rewriting_their_name():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")

    (item,) = list(scoped("apache", deploy)(Host(name="web1")))

    assert isinstance(item, OperationRequest)
    assert item.scope == ("apache",)
    # ``changed_hosts`` matches on ``name``, so ``scoped`` must not rewrite it.
    assert item.name == "Write config"


# --- run_waves: the inventory and host factory --------------------------------

INVENTORY = [
    {"host": "web1", "family": "RedHat", "connection": {}},
    {"host": "web2", "family": "Ubuntu", "connection": {}},
]


def host_factory(entry: dict) -> Host:
    """web1 already has ``/etc/motd``; both answer the ``echo hi`` action."""
    host = SimulatedHost.from_inventory(entry)
    if entry["host"] == "web1":
        host.existing_files.add("/etc/motd")
    host.shell_results["echo hi"] = {
        "exit_status": 0,
        "stdout": "hi\n",
        "stderr": "",
    }
    return host


def _apache_write(host: Host):
    yield op(files.file, name="Write apache", path="apache.conf")


def _nginx_write(host: Host):
    yield op(files.file, name="Write nginx", path="nginx.conf")


# --- run_waves: each barrier kind sends its result back -----------------------


async def test_fact_barrier_sends_the_value_back_into_the_generator():
    def deploy(host: Host):
        exists = yield fact(FileExists, "/etc/motd")
        # The sent-back value drives control flow: tag a control barrier with it.
        yield control(_tag, "motd", exists)

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    facts = {
        r.host: r.outcome for r in report.records if isinstance(r.barrier, FactRequest)
    }
    assert facts == {"web1": True, "web2": False}
    # The control barrier's argument used the fact value, proving send-back.
    controls = {
        r.host: r.outcome
        for r in report.records
        if isinstance(r.barrier, ControlRequest)
    }
    assert controls == {"web1": "motd:True", "web2": "motd:False"}


async def test_act_barrier_sends_the_result_back():
    def deploy(host: Host):
        yield act(Shell, command="echo hi", name="greet")

    report, hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    outcomes = [
        r.outcome for r in report.records if isinstance(r.barrier, ActionRequest)
    ]
    assert outcomes == [
        {"exit_status": 0, "stdout": "hi\n", "stderr": ""},
        {"exit_status": 0, "stdout": "hi\n", "stderr": ""},
    ]
    # The action really ran on each host, exactly once.
    for host in hosts:
        assert host.ran_shells == ["echo hi"]


async def test_a_non_zero_action_exit_is_data_not_an_exception():
    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.shell_results["false"] = {
            "exit_status": 3,
            "stdout": "",
            "stderr": "boom",
        }
        return host

    def deploy(host: Host):
        yield act(Shell, command="false")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=factory)

    outcomes = [
        r.outcome for r in report.records if isinstance(r.barrier, ActionRequest)
    ]
    assert [o["exit_status"] for o in outcomes] == [3, 3]


async def test_a_control_barrier_runs_once_per_parked_host():
    calls: list[str] = []

    async def counter(name: str) -> int:
        calls.append(name)
        return len(calls)

    def deploy(host: Host):
        yield control(counter, host.name)

    _report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    # N hosts parked on the barrier means N controller-side calls.
    assert sorted(calls) == ["web1", "web2"]


async def test_checkpoint_sends_back_the_wave_apply_report():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield checkpoint("config done")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    checkpoints = [
        r.outcome for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    wave_report = checkpoints[0]
    # The checkpoint's result IS an ApplyReport, so changed_hosts reads it as-is.
    assert isinstance(wave_report, ApplyReport)
    assert changed_hosts(wave_report, {"Write config"}) == frozenset({"web1", "web2"})


async def test_checkpoint_slices_the_wave_report_to_its_scope():
    def deploy(host: Host):
        yield from scoped("apache", _apache_write)(host)
        yield from scoped("nginx", _nginx_write)(host)
        yield checkpoint("apache done", scope=("apache",))

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    wave_report = next(
        r.outcome for r in report.records if isinstance(r.barrier, CheckpointRequest)
    )
    # Only the apache-scoped entries survive the slice: one per host.
    assert len(wave_report.log) == 2
    assert all(entry.scope == ("apache",) for entry in wave_report.log)
    assert all(entry.name == "Write apache" for entry in wave_report.log)


# --- run_waves: wave and rendezvous mechanics ---------------------------------


async def test_requests_and_barriers_are_numbered_by_wave():
    def deploy(host: Host):
        yield op(files.file, name="before", path="a")
        yield fact(FileExists, "/etc/motd")
        yield op(files.file, name="after", path="b")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    waves: dict[str, set[int]] = {}
    for record in report.records:
        if record.log is not None:
            waves.setdefault(record.log.name, set()).add(record.wave)
        elif record.barrier is not None:
            waves.setdefault("barrier", set()).add(record.wave)
    # The barrier closes wave 0; the request after it lands in wave 1.
    assert waves["before"] == {0}
    assert waves["barrier"] == {0}
    assert waves["after"] == {1}
    assert report.wave_ids == [0, 1]


async def test_hosts_may_finish_at_different_waves():
    def deploy(host: Host):
        yield fact(FileExists, "/etc/motd")
        if host.name == "web2":
            yield op(files.file, name="extra", path="extra")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    stepped = [r for r in report.records if r.log is not None]
    # Only web2 emitted a request after the rendezvous; web1 finished at once.
    assert {r.host for r in stepped} == {"web2"}
    assert [r.log.name for r in stepped] == ["extra"]


async def test_a_failed_when_guard_is_logged_not_omitted():
    def deploy(host: Host):
        yield op(files.file, name="redhat only", path="r", when=is_redhat)

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    entries = {r.log.host: r.log for r in report.records if r.log is not None}
    # web1 is RedHat: the request applies. web2 is not: it is skipped, logged.
    assert entries["web1"].changed is True
    assert entries["web1"].skipped is False
    assert entries["web2"].changed is False
    assert entries["web2"].skipped is True
    assert "is_redhat" in entries["web2"].reason


async def test_scoped_composition_groups_the_report_by_role():
    def program(host: Host):
        yield from scoped("apache", _apache_write)(host)

    report, _hosts = await run_waves(INVENTORY, program, host_factory=host_factory)

    assert all(record.scope == ("apache",) for record in report.records)
    tree = report.tree()
    assert "apache" in tree
    assert "(root)" not in tree


# --- run_waves: dry mode is a one-wave preview --------------------------------


async def test_dry_run_plans_without_applying_and_marks_the_barrier_unknown():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="dryfile")
        yield act(Shell, command="echo hi")

    report, hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )

    steps = [r for r in report.records if r.planned is not None]
    assert steps and all(r.log is None for r in steps)
    unknown = [r for r in report.records if r.unknown]
    assert len(unknown) == 2  # one per parked host
    assert all(isinstance(r.barrier, ActionRequest) for r in unknown)
    # Nothing ran and nothing was written: the preview stops at the barrier.
    for host in hosts:
        assert host.ran_shells == []
        assert "dryfile" not in host.existing_files
    assert report.merged().log == []


async def test_dry_run_with_a_leading_barrier_previews_nothing():
    def deploy(host: Host):
        yield fact(FileExists, "/etc/motd")
        yield op(files.file, name="after", path="x")

    report, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )

    # The first item is a barrier, so dry stops at once: no request is planned.
    assert all(r.planned is None for r in report.records)
    assert [r.unknown for r in report.records] == [True, True]
    assert report.merged().log == []


async def test_dry_preview_resolves_a_fact_and_assumes_an_act_barrier():
    def deploy(host: Host):
        exists = yield fact(FileExists, "/etc/motd")
        yield op(files.file, name=f"after fact ({exists})", path="after")
        yield act(Shell, command="echo hi")

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    facts = {
        r.host: r.outcome for r in report.records if isinstance(r.barrier, FactRequest)
    }
    assert facts == {"web1": True, "web2": False}
    assert all(
        not r.unknown for r in report.records if isinstance(r.barrier, FactRequest)
    )
    planned = [r for r in report.records if r.planned is not None]
    assert sorted((r.host, r.planned.request.name) for r in planned) == [
        ("web1", "after fact (True)"),
        ("web2", "after fact (False)"),
    ]
    assert all(r.log is None for r in planned)  # planned, not applied
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert len(actions) == 2
    assert all(r.wave == 1 for r in actions)
    assert all(
        r.assumed and not r.estimated and not r.unknown
        and r.outcome == {"exit_status": 0, "stdout": "", "stderr": ""}
        for r in actions
    )
    assert not any(r.unknown for r in report.records)
    for host in hosts:
        assert host.ran_shells == []
        assert "after" not in host.existing_files
    assert report.merged().log == []


async def test_dry_preview_resolves_facts_and_stops_other_hosts_at_their_barriers():
    def deploy(host: Host):
        if host.name == "web1":
            yield fact(FileExists, "/etc/motd")
            yield op(files.file, name="web1 after fact", path="web1-after")
        else:
            yield act(_HooklessAction)

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    web1_barriers = [
        r for r in report.records if r.host == "web1" and r.barrier is not None
    ]
    assert [type(r.barrier) for r in web1_barriers] == [FactRequest]
    assert web1_barriers[0].outcome is True
    assert web1_barriers[0].unknown is False
    planned = [
        r.planned.request.name
        for r in report.records
        if r.host == "web1" and r.planned is not None
    ]
    assert planned == ["web1 after fact"]
    web2_barriers = [
        r for r in report.records if r.host == "web2" and r.barrier is not None
    ]
    assert [type(r.barrier) for r in web2_barriers] == [ActionRequest]
    assert web2_barriers[0].unknown is True
    barriers = [r for r in report.records if r.barrier is not None]
    assert [r.host for r in barriers] == ["web1", "web2"]
    for host in hosts:
        assert host.ran_shells == []
    web1_host = next(host for host in hosts if host.name == "web1")
    assert "web1-after" not in web1_host.existing_files


@pytest.mark.parametrize("fact_host", ["web1", "web2"])
async def test_dry_preview_records_mixed_barriers_in_host_order(fact_host: str):
    def deploy(host: Host):
        if host.name == fact_host:
            yield fact(FileExists, "/etc/motd")
        else:
            yield act(_HooklessAction)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    barriers = [r for r in report.records if r.barrier is not None]
    assert [r.host for r in barriers] == ["web1", "web2"]
    assert [type(r.barrier) for r in barriers] == [
        FactRequest if fact_host == "web1" else ActionRequest,
        FactRequest if fact_host == "web2" else ActionRequest,
    ]
    assert [r.unknown for r in barriers] == [
        fact_host != "web1",
        fact_host != "web2",
    ]
    fact_record = next(r for r in barriers if isinstance(r.barrier, FactRequest))
    assert fact_record.outcome is (fact_host == "web1")


async def test_dry_preview_records_scoped_mixed_barriers_in_host_order():
    def fact_program(host: Host):
        yield fact(FileExists, "/etc/motd")

    def action_program(host: Host):
        yield act(Shell, command="echo hi")

    def deploy(host: Host):
        if host.name == "web1":
            yield from scoped("alpha", fact_program)(host)
        else:
            yield from scoped("beta", action_program)(host)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    barriers = [r for r in report.records if r.barrier is not None]
    assert [(r.host, r.scope) for r in barriers] == [
        ("web1", ("alpha",)),
        ("web2", ("beta",)),
    ]
    assert report.tree().splitlines()[0] == "alpha"


async def test_dry_preview_assumes_control_without_calling_func():
    calls: list[str] = []

    async def record(name: str) -> str:
        calls.append(name)
        return name

    def deploy(host: Host):
        yield fact(FileExists, "/etc/motd")
        yield control(record, host.name)
        yield checkpoint("done")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    assert calls == []
    controls = [r for r in report.records if isinstance(r.barrier, ControlRequest)]
    assert len(controls) == 2
    assert all(
        r.unknown is False
        and r.assumed is True
        and r.estimated is False
        and r.outcome is None
        for r in controls
    )
    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    assert all(r.assumed is True and r.estimated is True for r in checkpoints)
    assert all(r.outcome.log == [] for r in checkpoints)


# --- Stage 4: action and control preview stand-ins ----------------------------


class _ProbePreviewAction:
    """An action whose preview hook records how the driver calls it."""

    calls: ClassVar[list[tuple[tuple[object, ...], dict[str, object]]]] = []

    @classmethod
    async def process(cls, host: Host):
        raise AssertionError("action process must not run during a preview")

    @classmethod
    def preview_result(cls, *args: object, **kwargs: object) -> dict[str, object]:
        cls.calls.append((args, kwargs))
        return {"exit_status": 0, "stdout": "stand-in", "stderr": ""}


class _PreviewControlSentinel:
    """A distinct stand-in value for control preview tests."""

    def __repr__(self) -> str:
        return "<_PreviewControlSentinel>"


def test_action_preview_result_hooks_return_pure_defaults():
    expected = {"exit_status": 0, "stdout": "", "stderr": ""}

    assert Shell.preview_result(command="echo hi") == expected
    assert Shell.preview_result(
        command="echo hi", env={"K": "V"}, sudo=True, su=True, doas=True
    ) == expected
    assert Script.preview_result(path="/tmp/run.sh") == expected
    assert Script.preview_result(
        path="/tmp/run.sh",
        args=["--flag", "value"],
        interpreter="bash",
        env={"K": "V"},
        sudo=True,
    ) == expected
    assert WaitForConnection.preview_result() is None
    assert WaitForConnection.preview_result(timeout=5.0, retry=1.0) is None


def test_action_preview_result_hooks_are_synchronous_and_not_awaitable():
    cases = (
        (Shell, {"command": "echo hi"}),
        (Script, {"path": "/tmp/run.sh", "args": ("a",)}),
        (WaitForConnection, {"timeout": 1.0, "retry": 0.5}),
    )

    for action_cls, kwargs in cases:
        assert not inspect.iscoroutinefunction(action_cls.preview_result)
        outcome = action_cls.preview_result(**kwargs)
        assert not inspect.isawaitable(outcome)


async def test_preview_action_hook_called_without_host_and_process_never_runs():
    _ProbePreviewAction.calls = []

    def deploy(host: Host):
        outcome = yield act(
            _ProbePreviewAction, "positional", key="value", name="probe"
        )
        yield op(
            files.file,
            name=f"after {outcome['stdout']}",
            path=f"{host.name}-after",
        )

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    assert len(_ProbePreviewAction.calls) == 2
    assert all(
        call == (("positional",), {"key": "value"})
        for call in _ProbePreviewAction.calls
    )
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert len(actions) == 2
    assert all(
        r.assumed is True
        and r.estimated is False
        and r.unknown is False
        and r.outcome == {"exit_status": 0, "stdout": "stand-in", "stderr": ""}
        for r in actions
    )
    steps = [r for r in report.records if r.planned is not None]
    assert sorted((r.host, r.planned.request.name, r.estimated) for r in steps) == [
        ("web1", "after stand-in", True),
        ("web2", "after stand-in", True),
    ]
    for host in hosts:
        assert host.ran_shells == []
        assert f"{host.name}-after" not in host.existing_files
    assert report.merged().log == []


async def test_preview_script_and_wait_stand_ins_send_assumed_outcomes():
    def deploy(host: Host):
        script = yield act(
            Script, path="/tmp/run.sh", args=["--flag"], name="script"
        )
        assert script == {"exit_status": 0, "stdout": "", "stderr": ""}
        waited = yield act(
            WaitForConnection, timeout=5.0, retry=1.0, name="wait"
        )
        assert waited is None
        yield op(files.file, name=f"after {host.name}", path="after")

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert [(r.barrier.name, r.wave, r.assumed, r.estimated) for r in actions] == [
        ("script", 0, True, False),
        ("script", 0, True, False),
        ("wait", 1, True, True),
        ("wait", 1, True, True),
    ]
    scripts = [r for r in actions if r.barrier.name == "script"]
    waits = [r for r in actions if r.barrier.name == "wait"]
    assert all(
        r.outcome == {"exit_status": 0, "stdout": "", "stderr": ""}
        for r in scripts
    )
    assert all(r.outcome is None for r in waits)
    assert all(r.assumed and not r.unknown for r in actions)
    steps = [r for r in report.records if r.planned is not None]
    assert len(steps) == 2
    assert all(r.estimated is True for r in steps)
    for host in hosts:
        assert host.ran_shells == []
        assert "after" not in host.existing_files
    assert report.merged().log == []


def test_control_constructor_consumes_preview_and_leaves_func_kwargs():
    sentinel = _PreviewControlSentinel()

    default = control(_tag, "arg", name="default")
    assert default.preview is None
    assert default.kwargs == {}

    custom = control(_tag, "arg", name="custom", preview=sentinel, extra=True)
    assert custom.preview is sentinel
    assert custom.args == ("arg",)
    assert custom.kwargs == {"extra": True}

    empty = control(_tag, "arg", preview="")
    assert empty.preview == ""
    assert empty.kwargs == {}

    direct = ControlRequest(func=_tag)
    assert direct.preview is None
    populated = ControlRequest(func=_tag, preview=(1, 2))
    assert populated.preview == (1, 2)


def test_scoped_preserves_control_preview_and_stamps_scope():
    sentinel = _PreviewControlSentinel()

    def deploy(host: Host):
        yield control(_tag, "x", name="ctl", preview=sentinel)

    (item,) = list(scoped("label", deploy)(Host(name="web1")))

    assert isinstance(item, ControlRequest)
    assert item.preview is sentinel
    assert item.scope == ("label",)
    assert item.name == "ctl"


async def test_preview_control_receives_preview_values_without_calling_func():
    calls: list[str] = []

    async def probe(value: object) -> str:
        calls.append("called")
        return "unexpected"

    sentinel = _PreviewControlSentinel()

    def deploy(host: Host):
        default = yield control(probe, name="default")
        empty = yield control(probe, preview="", name="empty")
        custom = yield control(probe, preview=sentinel, name="custom")
        assert default is None
        assert empty == ""
        assert custom is sentinel
        yield checkpoint("done")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        report, hosts = await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )
    gc.collect()

    assert calls == []
    assert not [
        warning
        for warning in caught
        if issubclass(warning.category, RuntimeWarning)
        and "never awaited" in str(warning.message)
    ]
    controls = [r for r in report.records if isinstance(r.barrier, ControlRequest)]
    assert len(controls) == 6
    by_key = {(r.host, r.barrier.name): r for r in controls}
    for host in ("web1", "web2"):
        assert by_key[(host, "default")].outcome is None
        assert by_key[(host, "empty")].outcome == ""
        assert by_key[(host, "custom")].outcome is sentinel
        assert (
            by_key[(host, "default")].assumed,
            by_key[(host, "default")].estimated,
        ) == (True, False)
        assert (
            by_key[(host, "empty")].assumed,
            by_key[(host, "empty")].estimated,
        ) == (True, True)
        assert (
            by_key[(host, "custom")].assumed,
            by_key[(host, "custom")].estimated,
        ) == (True, True)
        assert all(
            not by_key[(host, name)].unknown
            for name in ("default", "empty", "custom")
        )
    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    assert all(r.assumed and r.estimated for r in checkpoints)
    for host in hosts:
        assert host.ran_shells == []
    assert report.merged().log == []


async def test_control_preview_is_not_forwarded_to_func_when_applied():
    seen: list[dict[str, object]] = []

    async def record(**kwargs: object) -> str:
        seen.append(kwargs)
        return "ran"

    sentinel = _PreviewControlSentinel()

    def deploy(host: Host):
        result = yield control(
            record, label="x", preview=sentinel, name="ctl"
        )
        assert result == "ran"

    report, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory
    )

    assert seen == [{"label": "x"}, {"label": "x"}]
    controls = [r for r in report.records if isinstance(r.barrier, ControlRequest)]
    assert len(controls) == 2
    assert all(
        r.assumed is False and r.unknown is False and r.outcome == "ran"
        for r in controls
    )


async def test_preview_scoped_control_keeps_preview_and_scope():
    async def fetch() -> str:
        raise AssertionError("control func must not run during a full preview")

    def inner(host: Host):
        value = yield control(fetch, name="fetch", preview="canned")
        assert value == "canned"

    def deploy(host: Host):
        yield from scoped("role", inner)(host)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    controls = [r for r in report.records if isinstance(r.barrier, ControlRequest)]
    assert len(controls) == 2
    assert all(
        r.scope == ("role",)
        and r.outcome == "canned"
        and r.assumed is True
        and r.estimated is False
        and r.unknown is False
        for r in controls
    )


async def test_default_dry_stops_at_a_checkpoint_barrier():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield checkpoint("done")
        yield op(files.file, name="after", path="after")

    report, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )

    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    assert all(r.unknown for r in checkpoints)
    assert not any(r.assumed or r.estimated for r in report.records)
    # The preview stops at the checkpoint: the step after it is never planned.
    assert not any(
        r.planned is not None and r.planned.request.name == "after"
        for r in report.records
    )
    assert report.wave_ids == [0]


async def test_dry_preview_derives_a_checkpoint_and_estimates_downstream():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield checkpoint("config done")
        yield fact(FileExists, "/etc/motd", name="after checkpoint")
        yield op(files.file, name="after", path="after")

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    assert all(r.assumed is True and r.estimated is False for r in checkpoints)
    assert changed_hosts(checkpoints[0].outcome, {"Write config"}) == frozenset(
        {"web1", "web2"}
    )
    facts = [r for r in report.records if isinstance(r.barrier, FactRequest)]
    assert len(facts) == 2
    assert all(r.assumed is False and r.estimated is True for r in facts)
    after = [
        r
        for r in report.records
        if r.planned is not None and r.planned.request.name == "after"
    ]
    assert len(after) == 2
    assert all(r.estimated is True for r in after)
    assert report.wave_ids == [0, 1, 2]
    for host in hosts:
        assert host.ran_shells == []
        assert "after" not in host.existing_files
    assert report.merged().log == []


async def test_dry_preview_fact_failure_propagates():
    def deploy(host: Host):
        yield fact(_DownFact)

    with pytest.raises(HostConnectionError) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    assert set(excinfo.value.host_names) == {"web1", "web2"}


# --- Stage 2: full-preview checkpoints, flags and loop bookkeeping ------------


async def test_dry_preview_checkpoint_notifies_only_changed_hosts():
    def factory(entry: dict) -> Host:
        host = host_factory(entry)
        if entry["host"] == "web1":
            host.file_stats["config"] = {
                "user": "root",
                "group": "root",
                "mode": 644,
            }
        return host

    notified: set[str] = set()

    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        wave_report = yield checkpoint("config done")
        notified.update(changed_hosts(wave_report, {"Write config"}))

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=factory,
        dry=True,
        preview_barriers=True,
    )

    assert notified == {"web2"}
    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert len(checkpoints) == 2
    entries = {entry.host: entry for entry in checkpoints[0].outcome.log}
    assert entries["web1"].changed is False
    assert entries["web2"].changed is True
    web2 = next(host for host in hosts if host.name == "web2")
    assert "config" not in web2.existing_files
    assert report.merged().log == []


async def test_dry_preview_consecutive_checkpoints_and_skipped_step_in_slice():
    def deploy(host: Host):
        yield op(files.file, name="redhat only", path="r", when=is_redhat)
        yield checkpoint("first")
        yield checkpoint("second")

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    first = [r for r in checkpoints if r.wave == 0]
    second = [r for r in checkpoints if r.wave == 1]
    assert len(first) == 2
    assert len(second) == 2
    assert all(r.assumed is True and r.estimated is False for r in first)
    assert all(r.assumed is True and r.estimated is True for r in second)
    by_host = {entry.host: entry for entry in first[0].outcome.log}
    assert by_host["web1"].changed is True
    assert by_host["web1"].skipped is False
    assert by_host["web2"].changed is False
    assert by_host["web2"].skipped is True
    assert "is_redhat" in by_host["web2"].reason
    # The second consecutive checkpoint's wave held no step: its slice is empty.
    assert all(r.outcome.log == [] for r in second)
    assert report.wave_ids == [0, 1]
    assert report.merged().log == []
    assert all("r" not in host.existing_files for host in hosts)


async def test_preview_assumed_and_estimated_flags_follow_rendezvous_snapshot():
    def deploy(host: Host):
        yield fact(FileExists, "/etc/motd", name="before")
        yield checkpoint("first")
        yield fact(FileExists, "/etc/motd", name="after")
        yield checkpoint("second")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    barriers = [
        r for r in report.records if r.host == "web1" and r.barrier is not None
    ]
    assert [(type(r.barrier), r.assumed, r.estimated) for r in barriers] == [
        (FactRequest, False, False),
        (CheckpointRequest, True, False),
        (FactRequest, False, True),
        (CheckpointRequest, True, True),
    ]


async def test_preview_mixed_fact_and_checkpoint_rendezvous_in_one_wave():
    def deploy(host: Host):
        if host.name == "web1":
            yield fact(FileExists, "/etc/motd", name="motd?")
        else:
            yield checkpoint("web2 checkpoint")
        yield op(
            files.file,
            name=f"{host.name} after barrier",
            path=f"{host.name}-after",
        )

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    barriers = [r for r in report.records if r.barrier is not None]
    assert [
        (r.host, type(r.barrier), r.assumed, r.estimated) for r in barriers
    ] == [
        ("web1", FactRequest, False, False),
        ("web2", CheckpointRequest, True, False),
    ]
    assert barriers[0].outcome is True
    assert barriers[1].outcome.log == []
    # Both hosts continue into wave 1; only the checkpoint-derived host is
    # estimated downstream, and each wave closes once.
    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.wave, r.estimated) for r in steps] == [
        ("web1", 1, False),
        ("web2", 1, True),
    ]
    assert report.wave_ids == [0, 1]
    assert report.merged().log == []


@pytest.mark.parametrize("kind", ["hookless", "raises"])
async def test_preview_unresolvable_action_hook_drops_one_host(kind: str):
    closed: list[str] = []
    action_cls = _HooklessAction if kind == "hookless" else _RaisingPreviewAction

    def deploy(host: Host):
        try:
            if host.name == "web1":
                yield act(action_cls)
            else:
                yield fact(FileExists, "/etc/motd")
                yield op(files.file, name="web2 after fact", path="web2-after")
        finally:
            closed.append(host.name)

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    web1_records = [r for r in report.records if r.host == "web1"]
    assert [type(r.barrier) for r in web1_records] == [ActionRequest]
    assert web1_records[0].unknown is True
    assert web1_records[0].assumed is False
    assert web1_records[0].truncated == ""
    assert not any(r.truncated for r in report.records)
    planned = [
        r.planned.request.name for r in report.records if r.planned is not None
    ]
    assert planned == ["web2 after fact"]
    # The dropped host's finally ran via the guarded close; wave_ids closes once.
    assert sorted(closed) == ["web1", "web2"]
    assert report.wave_ids == [0, 1]
    for host in hosts:
        assert host.ran_shells == []


async def test_preview_dropped_host_with_yielding_finally_is_closed_safely():
    def deploy(host: Host):
        try:
            yield act(_HooklessAction)
        finally:
            yield  # a buggy finally ignores GeneratorExit

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert len(actions) == 2
    assert all(r.unknown for r in actions)
    assert report.wave_ids == [0]


async def test_wave_report_flags_record_dry_and_preview_barriers():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")

    def barrier_deploy(host: Host):
        yield fact(FileExists, "/etc/motd")
        yield checkpoint("done")

    applied, _ = await run_waves(INVENTORY, deploy, host_factory=host_factory)
    assert applied.dry is False
    assert applied.preview_barriers is False

    ignored, _ = await run_waves(
        INVENTORY,
        barrier_deploy,
        host_factory=host_factory,
        preview_barriers=True,
    )
    assert ignored.dry is False
    assert ignored.preview_barriers is False
    assert not any(r.unknown or r.assumed for r in ignored.records)

    conservative, _ = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )
    assert conservative.dry is True
    assert conservative.preview_barriers is False

    full, _ = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )
    assert full.dry is True
    assert full.preview_barriers is True

    alias, _ = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_fact_barriers=True,
    )
    assert alias.dry is True
    assert alias.preview_barriers is True


def test_wave_report_flags_default_false():
    report = WaveReport()

    assert report.dry is False
    assert report.preview_barriers is False


# --- contract guards ----------------------------------------------------------


def test_compose_rejects_a_barrier():
    def deploy(host: Host):
        yield fact(FileExists, "/etc/motd")

    with pytest.raises(
        DeployRequestError, match=r"compose\(\) received a FactRequest"
    ):
        list(compose(deploy)(Host(name="web1")))


def test_sub_deploy_rejects_a_barrier():
    def deploy(host: Host):
        yield checkpoint("done")

    with pytest.raises(
        DeployRequestError, match=r"sub_deploy\(\) received a CheckpointRequest"
    ):
        list(sub_deploy(deploy)(Host(name="web1")))


async def test_yielding_a_non_stage_item_is_a_contract_error():
    def deploy(host: Host):
        yield "not a request"

    with pytest.raises(
        DeployRequestError, match="a role yields OperationRequests and barriers"
    ):
        await run_waves(INVENTORY, deploy, host_factory=host_factory)


async def test_a_built_but_unyielded_barrier_is_reported():
    def deploy(host: Host):
        yield op(files.file, name="x", path="x")
        act(Shell, command="echo hi")  # built, never yielded

    with pytest.raises(DeployRequestError, match="lost 1 built request"):
        await run_waves(INVENTORY, deploy, host_factory=host_factory)


async def test_a_self_recursive_role_raises_role_recursion_error():
    def recursive(host: Host):
        yield from recursive(host)

    with pytest.raises(RoleRecursionError, match="recursed without a base case"):
        await run_waves(INVENTORY, recursive, host_factory=host_factory)


# --- error aggregation and propagation ----------------------------------------


async def test_connection_failures_aggregate_across_hosts():
    def deploy(host: Host):
        yield fact(_DownFact)

    with pytest.raises(HostConnectionError) as excinfo:
        await run_waves(INVENTORY, deploy, host_factory=host_factory)

    assert set(excinfo.value.host_names) == {"web1", "web2"}


async def test_a_plain_barrier_error_propagates_unchanged():
    async def boom() -> None:
        raise ValueError("control side blew up")

    def deploy(host: Host):
        yield control(boom)

    with pytest.raises(ValueError, match="control side blew up"):
        await run_waves(INVENTORY, deploy, host_factory=host_factory)


async def test_an_operation_error_in_a_step_aborts_the_run():
    def deploy(host: Host):
        # ``Shell`` is an action, not an async-generator operation.
        yield op(Shell, command="echo hi")

    with pytest.raises(OperationError):
        await run_waves(INVENTORY, deploy, host_factory=host_factory)


# --- WaveReport shape ---------------------------------------------------------


async def test_an_empty_deploy_emits_no_waves():
    def deploy(host: Host):
        return
        yield  # pragma: no cover - the presence of ``yield`` makes it a generator

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    assert report.records == []
    assert report.wave_ids == []
    assert report.merged().log == []
    assert report.tree() == ""
    assert report.results() == ""


async def test_merged_folds_every_applied_entry_in_wave_order():
    def deploy(host: Host):
        yield op(files.file, name="one", path="a")
        yield fact(FileExists, "/etc/motd")
        yield op(files.file, name="two", path="b")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    merged = report.merged()
    assert isinstance(merged, ApplyReport)
    # Two requests across two hosts, in wave order; barriers carry no log entry.
    assert [entry.name for entry in merged.log] == ["one", "one", "two", "two"]


async def test_the_tree_groups_by_scope_then_wave():
    def deploy(host: Host):
        yield from scoped("apache", _apache_write)(host)
        yield fact(FileExists, "/etc/motd", name="probe")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    tree = report.tree()
    assert tree == format_waves(report)
    assert "apache" in tree  # the scoped request group
    assert "(root)" in tree  # the root-scoped barrier group
    assert "wave 0" in tree
    assert "barrier: probe" in tree


async def test_the_tree_can_hide_resolved_barrier_outcomes():
    def deploy(host: Host):
        exists = yield fact(FileExists, "/etc/motd", name="probe")
        yield op(files.file, name=f"after ({exists})", path="after")
        yield act(Shell, command="echo hi", name="greet")

    preview, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    full = preview.tree()
    assert "barrier: probe \u2192 True" in full
    assert "barrier: probe \u2192 False" in full

    hidden = preview.tree(show_outcomes=False)
    assert hidden == format_waves(preview, show_outcomes=False)
    assert hidden.splitlines().count("    barrier: probe") == 2
    # Assumed markers are never hidden, even when outcomes are.
    assert full.splitlines().count(
        "    barrier: greet \u2192 assumed exit 0 (not run)"
    ) == 2
    assert hidden.splitlines().count("    barrier: greet (assumed)") == 2
    assert "probe \u2192 True" not in hidden
    assert "probe \u2192 False" not in hidden
    assert "assumed exit 0" not in hidden

    applied, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory
    )
    hidden_applied = applied.tree(show_outcomes=False)
    assert "barrier: probe" in hidden_applied
    assert "barrier: greet" in hidden_applied
    assert "\u2192" not in hidden_applied


async def test_the_tree_omits_generated_commands_by_default():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)

    hidden = report.tree()
    assert hidden == format_waves(report)
    assert "$ " not in hidden
    assert "Write config" in hidden

    full = report.tree(show_commands=True)
    assert full == format_waves(report, show_commands=True)
    assert "$ " in full
    assert "Write config" in full


async def test_results_summarises_applied_entries_and_is_empty_when_dry():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")

    preview, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )
    assert preview.results() == ""

    report, _hosts = await run_waves(INVENTORY, deploy, host_factory=host_factory)
    results = report.results()
    assert results == format_results(report.merged())
    lines = results.splitlines()
    assert lines[0].split() == ["Operation", "Hosts", "Changed", "No", "Change"]
    assert lines[1].split() == ["Write", "config", "2", "2", "-"]
    assert lines[2].split() == ["Grand", "total", "2", "2", "-"]


def test_format_results_counts_entries_and_renders_empty_as_blank():
    report = ApplyReport(
        log=[
            LogEntry(host="web1", name="Write config", changed=True, reason=""),
            LogEntry(host="web1", name="Write config", changed=False, reason=""),
            LogEntry(
                host="web2",
                name="Write config",
                changed=False,
                reason="guard",
                skipped=True,
            ),
        ]
    )
    lines = format_results(report).splitlines()
    assert lines[0].split() == [
        "Operation",
        "Hosts",
        "Changed",
        "No",
        "Change",
        "Skipped",
    ]
    # Hosts counts entries: web1 appears twice, so 3 entries across 2 hosts.
    assert lines[1].split() == ["Write", "config", "3", "1", "1", "1"]
    assert lines[2].split() == ["Grand", "total", "3", "1", "1", "1"]
    assert format_results(ApplyReport()) == ""


def test_format_results_separates_scopes_and_keeps_rows_grouped_by_scope():
    report = ApplyReport(
        log=[
            LogEntry(
                host="web1",
                name="Write config",
                changed=True,
                reason="",
                scope=("alpha.provision",),
            ),
            LogEntry(
                host="web1",
                name="Write config",
                changed=False,
                reason="",
                scope=("beta", "inner"),
            ),
            LogEntry(
                host="web2",
                name="Write config",
                changed=False,
                reason="",
                scope=("alpha.provision",),
            ),
            LogEntry(
                host="web2",
                name="Write config",
                changed=False,
                reason="guard",
                skipped=True,
                scope=(),
            ),
        ]
    )
    out = format_results(report)
    lines = out.splitlines()
    assert lines[0].split() == [
        "Scope",
        "Operation",
        "Hosts",
        "Changed",
        "No",
        "Change",
        "Skipped",
    ]
    assert lines[1].split() == [
        "alpha.provision", "Write", "config", "2", "1", "1", "-"
    ]
    assert lines[2].split() == [
        "beta/inner", "Write", "config", "1", "-", "1", "-"
    ]
    assert lines[3].split() == [
        "(root)", "Write", "config", "1", "-", "-", "1"
    ]
    assert lines[4].split() == ["Grand", "total", "4", "1", "2", "1"]
    # Grand total leaves the Scope cell blank and aligns with Operation.
    assert lines[4].index("Grand") == lines[0].index("Operation")
    assert lines[4].index("Grand") == lines[1].index("Write")


def test_format_results_with_scope_omits_skipped_column_when_none_skipped():
    report = ApplyReport(
        log=[
            LogEntry(
                host="web1",
                name="Write config",
                changed=True,
                reason="",
                scope=("role",),
            )
        ]
    )
    out = format_results(report)
    assert "Skipped" not in out
    lines = out.splitlines()
    assert lines[0].split() == [
        "Scope", "Operation", "Hosts", "Changed", "No", "Change"
    ]
    assert lines[1].split() == ["role", "Write", "config", "1", "1", "-"]
    assert lines[2].split() == ["Grand", "total", "1", "1", "-"]


async def test_results_separates_same_named_operations_across_scoped_waves():
    def first(host: Host):
        yield op(files.file, name="Ensure config", path="/etc/alpha.conf")

    def second(host: Host):
        yield op(
            files.file,
            name="Ensure config",
            path="/etc/beta.conf",
            present=False,
        )

    def deploy(host: Host):
        yield from scoped("alpha.provision", first)(host)
        yield from scoped("beta.provision", second)(host)

    report, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory
    )
    lines = report.results().splitlines()
    assert lines[0].split() == [
        "Scope", "Operation", "Hosts", "Changed", "No", "Change"
    ]
    assert lines[1].split() == [
        "alpha.provision", "Ensure", "config", "2", "2", "-"
    ]
    assert lines[2].split() == [
        "beta.provision", "Ensure", "config", "2", "-", "2"
    ]
    assert lines[3].split() == ["Grand", "total", "4", "2", "2"]


# --- Stage 1: dry-report purity (F1/F2) and preview render markers (F8) --------


def _render(records: list[StageRecord], **kwargs) -> str:
    """Render hand-built records through the shared tree formatter."""
    return format_waves(WaveReport(records=records), **kwargs)


def _lines(records: list[StageRecord], **kwargs) -> list[str]:
    """The rendered tree lines, for exact whole-line membership assertions."""
    return _render(records, **kwargs).splitlines()


async def test_dry_skipped_step_reaches_checkpoint_slice_but_not_merged():
    # F1: a dry ``when``-skipped request is planned, never logged, yet the
    # checkpoint fallback reconstructs its entry; merged()/results() stay empty.
    def deploy(host: Host):
        yield op(files.file, name="redhat only", path="r", when=is_redhat)

    report, _hosts = await run_waves(
        INVENTORY, deploy, host_factory=host_factory, dry=True
    )

    steps = [r for r in report.records if r.planned is not None]
    assert len(steps) == 2
    assert all(r.log is None for r in steps)  # nothing applied, even skipped
    assert report.merged().log == []
    assert report.results() == ""

    record_count = len(report.records)
    slice_report = report.apply_report(0, ())
    by_host = {entry.host: entry for entry in slice_report.log}
    assert by_host["web1"].changed is True
    assert by_host["web1"].skipped is False
    assert by_host["web2"].changed is False
    assert by_host["web2"].skipped is True
    assert "is_redhat" in by_host["web2"].reason
    # Synthesized entries live only in the returned value, and are inert.
    assert len(report.records) == record_count
    assert all(entry.commands == () for entry in slice_report.log)
    assert all(entry.sudo is False and entry.su is False for entry in slice_report.log)
    assert all(not entry.doas for entry in slice_report.log)


async def test_checkpoint_fallback_synthesizes_only_from_planned_records():
    # F2: the dry fallback ignores barrier records (planned is None) and reads
    # changed/reason/skipped from the planned operation of step records.
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield fact(FileExists, "/etc/motd")  # barrier record, planned None

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    slice_report = report.apply_report(0, ())
    assert [entry.name for entry in slice_report.log] == [
        "Write config",
        "Write config",
    ]
    assert all(entry.changed for entry in slice_report.log)
    assert all(not entry.skipped for entry in slice_report.log)
    assert report.merged().log == []


def test_assumed_barrier_renders_exact_preview_forms():
    act_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=act(Shell, command="echo hi", name="Install uv"),
        outcome={"exit_status": 0, "stdout": "", "stderr": ""},
        assumed=True,
    )
    plain_act_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=act(Shell, command="uname -r", name="Fetch tag"),
        outcome="v2.0.0",
        assumed=True,
    )
    none_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=control(_noop, name="Fetch archive key"),
        outcome=None,
        assumed=True,
    )
    empty_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=control(_noop, name="Fetch text"),
        outcome="",
        assumed=True,
    )
    one_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=checkpoint("configure done"),
        outcome=ApplyReport(
            log=[LogEntry(host="web1", name="a", changed=True, reason="")]
        ),
        assumed=True,
    )
    two_rec = StageRecord(
        wave=1,
        scope=(),
        host="web1",
        barrier=checkpoint("reload done"),
        outcome=ApplyReport(
            log=[
                LogEntry(host="web1", name="a", changed=True, reason=""),
                LogEntry(host="web2", name="b", changed=True, reason=""),
            ]
        ),
        assumed=True,
    )

    records = [act_rec, plain_act_rec, none_rec, empty_rec, one_rec, two_rec]
    full = _lines(records, show_outcomes=True)
    assert "    barrier: Install uv \u2192 assumed exit 0 (not run)" in full
    assert "    barrier: Fetch tag \u2192 assumed 'v2.0.0' (not run)" in full
    assert "    barrier: Fetch archive key \u2192 assumed None (not run)" in full
    assert "    barrier: Fetch text \u2192 assumed '' (not run)" in full
    assert "    barrier: configure done \u2192 would notify 1 host (assumed)" in full
    assert "    barrier: reload done \u2192 would notify 2 hosts (assumed)" in full
    # The Result stand-in never prints its dict repr, and unmarked barriers
    # keep the plain label-only line when outcomes are hidden.
    assert not any("'exit_status'" in line for line in full)

    hidden = _lines(records, show_outcomes=False)
    assert "    barrier: Install uv (assumed)" in hidden
    assert "    barrier: Fetch tag (assumed)" in hidden
    assert "    barrier: Fetch archive key (assumed)" in hidden
    assert "    barrier: Fetch text (assumed)" in hidden
    assert "    barrier: configure done (assumed)" in hidden
    assert "    barrier: reload done (assumed)" in hidden
    assert not any("\u2192" in line for line in hidden)


def test_estimated_and_truncated_markers_survive_quiet_render():
    fact_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=fact(FileExists, "/etc/motd", name="kernel release"),
        outcome="6.1.0",
        estimated=True,
    )
    assumed_estimated = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=checkpoint("configure done"),
        outcome=ApplyReport(
            log=[LogEntry(host="web1", name="a", changed=True, reason="")]
        ),
        assumed=True,
        estimated=True,
    )
    unknown_rec = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=act(Shell, command="x", name="bespoke"),
        unknown=True,
    )
    step_rec = StageRecord(
        wave=1,
        scope=(),
        host="web1",
        planned=PlannedOperation(
            request=op(files.file, name="Restart nginx", path="x"),
            changed=True,
            reason="service state",
            commands=(),
        ),
        estimated=True,
    )
    trunc_rec = StageRecord(
        wave=2, scope=(), host="web2", truncated="ValueError: boom"
    )

    records = [
        fact_rec,
        assumed_estimated,
        unknown_rec,
        step_rec,
        trunc_rec,
    ]
    full = _lines(records, show_outcomes=True)
    assert "    barrier: kernel release \u2192 6.1.0 (estimated)" in full
    assert (
        "    barrier: configure done \u2192 would notify 1 host (assumed) (estimated)"
        in full
    )
    assert "    barrier: bespoke \u2192 unknown until run" in full
    step_lines = [line for line in full if "Restart nginx" in line]
    assert len(step_lines) == 1
    assert step_lines[0].endswith("[changed: service state] (estimated)")
    assert "    preview stopped after assumed barrier: ValueError: boom" in full

    hidden = _lines(records, show_outcomes=False)
    assert "    barrier: kernel release (estimated)" in hidden
    assert "    barrier: configure done (assumed) (estimated)" in hidden
    assert "    barrier: bespoke \u2192 unknown until run" in hidden
    assert not any("6.1.0" in line for line in hidden)
    assert "    preview stopped after assumed barrier: ValueError: boom" in hidden


def test_new_stage_record_fields_default_to_unmarked():
    record = StageRecord(wave=0, scope=())

    assert record.assumed is False
    assert record.estimated is False
    assert record.truncated == ""
    # A record with neither plan, log, barrier nor truncation adds no content
    # line (only format_waves' scope/wave headings surround it).
    assert _render([record]) == "(root)\n  wave 0"


# --- Stage 3: preview failure containment and truncation (F4-F6) --------------


# Representative instances of every preview-fatal error class, keyed by the
# class name passed through ``op()``/``fact()`` args (all hashable strings).
_PREVIEW_ERROR_CLASSES = {
    cls.__name__: cls for cls in _PREVIEW_FATAL_ERRORS
} | {"CommandNotFoundError": CommandNotFoundError}

_PREVIEW_ERROR_NAMES = [cls.__name__ for cls in _PREVIEW_FATAL_ERRORS] + [
    "CommandNotFoundError"
]


def _preview_error(name: str, host: str) -> Exception:
    """Build one representative instance of a named preview-fatal error."""
    if name == "HostConnectionError":
        return HostConnectionError([(host, "10.0.0.1", OSError("down"))])
    if name == "CommandError":
        return CommandError(host, "ls", 1, "boom\nline2")
    if name == "CommandNotFoundError":
        return CommandNotFoundError(host, "missing", 127, "not found\nline2")
    if name == "ConnectionTimeoutError":
        return ConnectionTimeoutError([(host, 5.0, OSError("timed out"))])
    if name == "WaitTimeoutError":
        return WaitTimeoutError("wait timed out")
    if name == "PrivilegeError":
        return PrivilegeError([(host, "sudo true", RuntimeError("denied"))])
    if name == "PrivilegeUnavailableError":
        return PrivilegeUnavailableError(host, ("sudo", "su"))
    if name == "InventoryError":
        return InventoryError("bad inventory")
    if name == "DeployRequestError":
        return DeployRequestError("contract broken")
    if name == "UnhashableArgumentError":
        return UnhashableArgumentError("unhashable argument")
    if name == "RoleRecursionError":
        return RoleRecursionError("recursed without a base case")
    if name == "OperationError":
        return OperationError("operation unsupported")
    if name == "ActionInDeployError":
        return ActionInDeployError("action in deploy")
    raise AssertionError(f"unexpected error name {name!r}")


async def _raise_error_op(ctx, error_name: str):
    """An operation that raises the named preview-fatal error on every host."""
    raise _preview_error(error_name, ctx.host.name)
    yield  # pragma: no cover - makes this an async generator


async def _boom_step(ctx):
    """An operation whose materialization fails with a non-fatal ValueError."""
    raise ValueError("step\nbroke")
    yield  # pragma: no cover - makes this an async generator


class _FactError:
    """A fact that raises a named error on ``target`` and returns ``True`` else."""

    @classmethod
    async def process(cls, host: Host, error_name: str, target: str):
        if host.name == target:
            raise _preview_error(error_name, host.name)
        return True


def test_preview_fatal_sets_have_exact_membership():
    assert _PREVIEW_FATAL_ERRORS == (
        HostConnectionError,
        CommandError,
        ConnectionTimeoutError,
        WaitTimeoutError,
        PrivilegeError,
        PrivilegeUnavailableError,
        InventoryError,
        DeployRequestError,
        UnhashableArgumentError,
        RoleRecursionError,
        OperationError,
        ActionInDeployError,
    )
    assert CommandError in _PREVIEW_FATAL_ERRORS
    assert _PREVIEW_FACT_FATAL_ERRORS == tuple(
        error for error in _PREVIEW_FATAL_ERRORS if error is not CommandError
    )
    assert CommandError not in _PREVIEW_FACT_FATAL_ERRORS
    assert len(_PREVIEW_FATAL_ERRORS) == 12
    assert len(_PREVIEW_FACT_FATAL_ERRORS) == 11


async def test_preview_body_error_after_assumed_checkpoint_truncates_only_host():
    closed: list[str] = []

    def deploy(host: Host):
        try:
            yield checkpoint("assumed")
            if host.name == "web1":
                raise ValueError("body\nbroke")
            yield op(files.file, name="web2 after", path="web2-after")
        finally:
            closed.append(host.name)

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    truncations = [r for r in report.records if r.truncated]
    assert len(truncations) == 1
    trunc = truncations[0]
    assert (trunc.host, trunc.wave, trunc.scope) == ("web1", 1, ())
    assert trunc.planned is None and trunc.log is None and trunc.barrier is None
    assert trunc.truncated == "ValueError: body broke"
    assert all(r.host == "web1" for r in report.records if r.truncated)
    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.planned.request.name, r.estimated) for r in steps] == [
        ("web2", "web2 after", True)
    ]
    checkpoints = [
        r for r in report.records if isinstance(r.barrier, CheckpointRequest)
    ]
    assert [(r.host, r.assumed, r.estimated) for r in checkpoints] == [
        ("web1", True, False),
        ("web2", True, False),
    ]
    tree = report.tree()
    assert tree.count(
        "    preview stopped after assumed barrier: ValueError: body broke"
    ) == 1
    assert report.wave_ids == [0, 1]
    assert report.merged().log == []
    assert closed == ["web1", "web2"]
    for host in hosts:
        assert host.ran_shells == []
        assert "web2-after" not in host.existing_files


async def test_preview_body_error_before_assumption_propagates():
    def deploy(host: Host):
        raise ValueError("body\nbroke")
        yield  # pragma: no cover - makes this a generator

    with pytest.raises(ValueError, match="body"):
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )


async def test_preview_step_error_after_assumed_checkpoint_truncates_only_host():
    closed: list[str] = []

    def deploy(host: Host):
        try:
            yield checkpoint("assumed")
            if host.name == "web1":
                yield op(_boom_step, name="boom")
            else:
                yield op(files.file, name="web2 after", path="web2-after")
        finally:
            closed.append(host.name)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    truncations = [r for r in report.records if r.truncated]
    assert len(truncations) == 1
    trunc = truncations[0]
    assert (trunc.host, trunc.wave, trunc.scope) == ("web1", 1, ())
    assert trunc.planned is None and trunc.log is None and trunc.barrier is None
    assert trunc.truncated == "ValueError: step broke"
    assert not any(
        r.planned is not None and r.host == "web1" for r in report.records
    )
    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.planned.request.name, r.estimated) for r in steps] == [
        ("web2", "web2 after", True)
    ]
    tree = report.tree()
    assert (
        "    preview stopped after assumed barrier: ValueError: step broke" in tree
    )
    assert report.wave_ids == [0, 1]
    assert report.merged().log == []
    assert closed == ["web1", "web2"]


async def test_preview_step_error_before_assumption_propagates():
    def deploy(host: Host):
        yield op(_boom_step, name="boom")

    with pytest.raises(ValueError, match="step"):
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )


async def test_preview_truncation_record_uses_last_recorded_scope():
    def inner(host: Host):
        yield checkpoint("done")
        raise ValueError("boom")

    def deploy(host: Host):
        yield from scoped("web", scoped("apache", inner))(host)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    truncations = [r for r in report.records if r.truncated]
    assert len(truncations) == 2
    assert all(r.scope == ("web", "apache") and r.wave == 1 for r in truncations)
    assert all(r.truncated == "ValueError: boom" for r in truncations)
    assert {r.host for r in truncations} == {"web1", "web2"}
    tree = report.tree()
    assert "web/apache" in tree
    assert "(root)" not in tree
    assert tree.splitlines().count(
        "    preview stopped after assumed barrier: ValueError: boom"
    ) == 2


async def test_preview_truncated_step_closes_suspended_yielding_finally():
    def deploy(host: Host):
        yield checkpoint("assumed")
        if host.name == "web1":
            try:
                yield op(_boom_step, name="boom")
            finally:
                yield  # a buggy finally ignores GeneratorExit
        else:
            yield op(files.file, name="web2 after", path="web2-after")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    truncations = [r for r in report.records if r.truncated]
    assert [(r.host, r.truncated) for r in truncations] == [
        ("web1", "ValueError: step broke")
    ]
    steps = [r for r in report.records if r.planned is not None]
    assert [r.host for r in steps] == ["web2"]
    assert report.wave_ids == [0, 1]


@pytest.mark.parametrize("name", _PREVIEW_ERROR_NAMES)
async def test_preview_fatal_body_error_after_assumption_aborts(name: str):
    errors: list[BaseException] = []

    def deploy(host: Host):
        yield checkpoint("assumed")
        if host.name == "web1":
            error = _preview_error(name, host.name)
            errors.append(error)
            raise error
        yield op(files.file, name="web2 after", path="web2-after")

    expected = _PREVIEW_ERROR_CLASSES[name]
    with pytest.raises(expected) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    assert len(errors) == 1
    if expected is RoleRecursionError:
        # ``_pull`` catches RecursionError and wraps it in a new RoleRecursionError.
        assert "recursed without a base case" in str(excinfo.value)
    else:
        assert excinfo.value is errors[0]


@pytest.mark.parametrize("name", _PREVIEW_ERROR_NAMES)
async def test_preview_fatal_step_error_after_assumption_aborts(name: str):
    def deploy(host: Host):
        yield checkpoint("assumed")
        yield op(_raise_error_op, error_name=name, name="boom")

    expected = _PREVIEW_ERROR_CLASSES[name]
    with pytest.raises(expected) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    if expected is PrivilegeError:
        assert set(excinfo.value.host_names) == {"web1", "web2"}
        assert (
            str(excinfo.value)
            == "privilege escalation failed on 2 hosts: web1, web2"
        )
    else:
        # Host/timeout errors are not aggregated at the step level either; the
        # first host's error is raised unchanged.
        assert str(excinfo.value) == str(_preview_error(name, "web1"))


async def test_preview_privilege_aggregation_preserved_with_other_step_errors():
    inventory = [
        {"host": "web1", "family": "RedHat", "connection": {}},
        {"host": "web2", "family": "Ubuntu", "connection": {}},
        {"host": "web3", "family": "Ubuntu", "connection": {}},
    ]

    async def _privilege_or_value(ctx):
        if ctx.host.name in ("web1", "web2"):
            raise PrivilegeError(
                [(ctx.host.name, "sudo true", RuntimeError("denied"))]
            )
        raise ValueError("web3\nbroke")
        yield  # pragma: no cover - makes this an async generator

    def deploy(host: Host):
        yield checkpoint("assumed")
        yield op(_privilege_or_value, name="boom")

    with pytest.raises(PrivilegeError) as excinfo:
        await run_waves(
            inventory,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    assert set(excinfo.value.host_names) == {"web1", "web2"}
    assert str(excinfo.value) == "privilege escalation failed on 2 hosts: web1, web2"


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        (
            "CommandError",
            "CommandError: command failed on web1 (exit 1): ls boom line2",
        ),
        (
            "CommandNotFoundError",
            (
                "CommandNotFoundError: command not found on web1 "
                "(exit 127): missing not found line2"
            ),
        ),
    ],
)
async def test_preview_fact_command_error_after_assumption_truncates_only_host(
    name: str, reason: str
):
    closed: list[str] = []

    def deploy(host: Host):
        try:
            yield checkpoint("assumed")
            yield fact(_FactError, name, "web1", name="probe")
            yield op(files.file, name="after", path="after")
        finally:
            closed.append(host.name)

    report, hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    truncations = [r for r in report.records if r.truncated]
    assert len(truncations) == 1
    trunc = truncations[0]
    assert (trunc.host, trunc.wave, trunc.scope) == ("web1", 1, ())
    assert trunc.planned is None and trunc.log is None and trunc.barrier is None
    assert trunc.truncated == reason
    assert "\n" not in trunc.truncated
    facts = [r for r in report.records if isinstance(r.barrier, FactRequest)]
    assert [(r.host, r.outcome, r.assumed, r.estimated) for r in facts] == [
        ("web2", True, False, True)
    ]
    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.planned.request.name, r.wave, r.estimated) for r in steps] == [
        ("web2", "after", 2, True)
    ]
    tree = report.tree()
    assert f"    preview stopped after assumed barrier: {reason}" in tree
    assert "    barrier: probe \u2192 True (estimated)" in tree
    assert report.wave_ids == [0, 1, 2]
    assert report.merged().log == []
    assert closed == ["web1", "web2"]
    for host in hosts:
        assert host.ran_shells == []
        assert "after" not in host.existing_files


@pytest.mark.parametrize("name", ["CommandError", "CommandNotFoundError"])
async def test_preview_fact_command_error_before_assumption_propagates(name: str):
    def deploy(host: Host):
        yield fact(_FactError, name, host.name, name="probe")

    expected = _PREVIEW_ERROR_CLASSES[name]
    with pytest.raises(expected) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )
    assert str(excinfo.value) == str(_preview_error(name, "web1"))


@pytest.mark.parametrize(
    "name", [cls.__name__ for cls in _PREVIEW_FACT_FATAL_ERRORS]
)
async def test_preview_fatal_fact_error_after_assumption_aborts(name: str):
    def deploy(host: Host):
        yield checkpoint("assumed")
        yield fact(_FactError, name, host.name, name="probe")

    expected = _PREVIEW_ERROR_CLASSES[name]
    with pytest.raises(expected) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    if expected in (HostConnectionError, ConnectionTimeoutError, PrivilegeError):
        assert set(excinfo.value.host_names) == {"web1", "web2"}
    else:
        assert str(excinfo.value) == str(_preview_error(name, "web1"))


async def test_preview_suspended_drop_finally_action_hits_deploy_guard():
    events: list[str] = []
    seen_counters: list[object] = []

    def deploy(host: Host):
        try:
            yield act(_HooklessAction)
        finally:
            events.append("finally")
            seen_counters.append(_current_counter())
            gather_action([host], Shell, command="echo hi")
            events.append("after")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        report, hosts = await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )
    gc.collect()

    assert sorted(events) == ["finally", "finally"]
    assert seen_counters == [None, None]
    assert _current_counter() is None
    assert not [
        warning
        for warning in caught
        if issubclass(warning.category, RuntimeWarning)
        and "never awaited" in str(warning.message)
    ]
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert len(actions) == 2 and all(r.unknown for r in actions)
    assert report.wave_ids == [0]
    for host in hosts:
        assert host.ran_shells == []


@pytest.mark.parametrize("where", ["body", "step"])
async def test_preview_truncated_runtime_skips_unyielded_request_check(where: str):
    def deploy(host: Host):
        yield checkpoint("assumed")
        op(files.file, name="dropped", path="dropped")  # built, never yielded
        if where == "body":
            raise ValueError("body\nbroke")
        yield op(_boom_step, name="boom")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    expected_reason = (
        "ValueError: body broke" if where == "body" else "ValueError: step broke"
    )
    truncations = [r for r in report.records if r.truncated]
    assert len(truncations) == 2
    assert {r.host for r in truncations} == {"web1", "web2"}
    assert all(r.truncated == expected_reason for r in truncations)
    assert all(r.wave == 1 and r.scope == () for r in truncations)
    tree = report.tree()
    assert tree.splitlines().count(
        f"    preview stopped after assumed barrier: {expected_reason}"
    ) == 2
    assert report.wave_ids == [0, 1]


async def test_apply_mode_errors_after_checkpoint_still_raise():
    def body_deploy(host: Host):
        yield checkpoint("assumed")
        if host.name == "web1":
            raise ValueError("body boom")
        yield op(files.file, name="after", path="after")

    def step_deploy(host: Host):
        yield checkpoint("assumed")
        yield op(_boom_step, name="boom")

    def fact_deploy(host: Host):
        yield checkpoint("assumed")
        yield fact(_FactError, "CommandError", host.name, name="probe")

    with pytest.raises(ValueError, match="body boom"):
        await run_waves(
            INVENTORY, body_deploy, host_factory=host_factory, preview_barriers=True
        )
    with pytest.raises(ValueError, match="step"):
        await run_waves(
            INVENTORY, step_deploy, host_factory=host_factory, preview_barriers=True
        )
    with pytest.raises(CommandError):
        await run_waves(
            INVENTORY, fact_deploy, host_factory=host_factory, preview_barriers=True
        )


async def test_conservative_dry_errors_before_barrier_still_raise():
    def body_deploy(host: Host):
        if host.name == "web1":
            raise ValueError("body boom")
        yield op(files.file, name="after", path="after")

    def step_deploy(host: Host):
        yield op(_boom_step, name="boom")

    with pytest.raises(ValueError, match="body boom"):
        await run_waves(INVENTORY, body_deploy, host_factory=host_factory, dry=True)
    with pytest.raises(ValueError, match="step"):
        await run_waves(INVENTORY, step_deploy, host_factory=host_factory, dry=True)


@pytest.mark.parametrize("error_cls", [KeyboardInterrupt, SystemExit])
def test_preview_containment_never_swallows_base_exceptions(error_cls):
    def deploy(host: Host):
        raise error_cls("stop")
        yield  # pragma: no cover - makes this a generator

    host = Host(name="web1")
    rt = WaveRuntime(host, deploy(host))
    rt.assumed = True
    report = WaveReport()

    with pytest.raises(error_cls):
        _pull_contained(rt, report, 1, contain=True)

    assert report.records == []
    assert rt.stopped is False


async def test_preview_mixed_assumed_fact_failure_and_unassumed_checkpoint_order():
    closed: list[str] = []

    def deploy(host: Host):
        try:
            if host.name == "web1":
                yield checkpoint("first")  # only web1 assumes in wave 0
            else:
                yield fact(FileExists, "/etc/motd", name="motd")
            if host.name == "web1":
                yield fact(_FactError, "CommandError", "web1", name="probe")
            else:
                yield checkpoint("web2 cp")  # web2 assumes for the first time here
            yield op(files.file, name="after", path=f"{host.name}-after")
        finally:
            closed.append(host.name)

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )

    wave0 = [r for r in report.records if r.wave == 0]
    assert [(r.host, r.assumed, r.estimated, r.unknown) for r in wave0] == [
        ("web1", True, False, False),
        ("web2", False, False, False),
    ]

    # Parked order is [web1, web2]; web1's failed fact emits only a truncation
    # record (no barrier record), followed by web2's derived checkpoint.
    wave1 = [r for r in report.records if r.wave == 1]
    assert len(wave1) == 2
    trunc, cp = wave1
    assert (trunc.host, trunc.scope, trunc.barrier, trunc.planned) == (
        "web1",
        (),
        None,
        None,
    )
    assert (
        trunc.truncated
        == "CommandError: command failed on web1 (exit 1): ls boom line2"
    )
    assert (cp.host, isinstance(cp.barrier, CheckpointRequest)) == ("web2", True)
    assert cp.barrier.name == "web2 cp"
    assert (cp.assumed, cp.estimated, cp.truncated) == (True, False, "")
    assert not any(
        isinstance(r.barrier, FactRequest) and r.barrier.name == "probe"
        for r in report.records
    )

    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.wave, r.planned.request.name, r.estimated) for r in steps] == [
        ("web2", 2, "after", True)
    ]
    assert report.wave_ids == [0, 1, 2]
    assert closed == ["web1", "web2"]


async def test_preview_mixed_assumed_and_unassumed_fact_failures_abort():
    class _AlwaysCommandErrorFact:
        @classmethod
        async def process(cls, host: Host):
            raise _preview_error("CommandError", host.name)

    def deploy(host: Host):
        if host.name == "web1":
            yield checkpoint("first")  # web1 assumes; web2 stays unassumed
        else:
            yield fact(FileExists, "/etc/motd", name="motd")
        yield fact(_AlwaysCommandErrorFact, name="probe")

    # web1's post-assumption CommandError would truncate, but web2's unassumed
    # CommandError must still reach _aggregate_action_errors and abort the run.
    with pytest.raises(CommandError) as excinfo:
        await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )

    assert str(excinfo.value) == str(_preview_error("CommandError", "web2"))


async def test_preview_truncated_step_close_swallows_non_runtime_finally_error():
    events: list[str] = []

    def deploy(host: Host):
        try:
            yield checkpoint("assumed")
            if host.name == "web1":
                yield op(_boom_step, name="boom")
            else:
                yield op(files.file, name="web2 after", path="web2-after")
        finally:
            if host.name == "web1":
                events.append("web1 finally")
                raise ValueError("finally cleanup boom")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=host_factory,
        dry=True,
        preview_barriers=True,
    )
    gc.collect()

    assert events == ["web1 finally"]
    truncations = [r for r in report.records if r.truncated]
    assert [(r.host, r.truncated) for r in truncations] == [
        ("web1", "ValueError: step broke")
    ]
    steps = [r for r in report.records if r.planned is not None]
    assert [(r.host, r.planned.request.name) for r in steps] == [
        ("web2", "web2 after")
    ]
    assert report.wave_ids == [0, 1]


async def test_preview_drop_close_finally_error_still_closes_siblings_under_guard():
    events: list[str] = []

    def deploy(host: Host):
        try:
            yield checkpoint("assumed")
            if host.name == "web1":
                # Fact truncates web1, putting it first in `dropped`.
                yield fact(_FactError, "CommandError", "web1", name="probe")
            else:
                # Unresolvable action drop puts web2 second in `dropped`.
                yield act(_HooklessAction)
        finally:
            if host.name == "web1":
                events.append("web1 finally")
                raise ValueError("web1 cleanup boom")
            events.append("web2 finally")
            try:
                gather_action([host], Shell, command="echo hi")
            except ActionInDeployError:
                events.append("guard active")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        report, hosts = await run_waves(
            INVENTORY,
            deploy,
            host_factory=host_factory,
            dry=True,
            preview_barriers=True,
        )
    gc.collect()

    assert events == ["web1 finally", "web2 finally", "guard active"]
    assert not [
        warning
        for warning in caught
        if issubclass(warning.category, RuntimeWarning)
        and "never awaited" in str(warning.message)
    ]
    truncations = [r for r in report.records if r.truncated]
    assert [(r.host, r.truncated) for r in truncations] == [
        ("web1", "CommandError: command failed on web1 (exit 1): ls boom line2")
    ]
    actions = [r for r in report.records if isinstance(r.barrier, ActionRequest)]
    assert len(actions) == 1 and actions[0].host == "web2" and actions[0].unknown
    assert report.wave_ids == [0, 1]
    for host in hosts:
        assert host.ran_shells == []
