# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the wave-driver stage trace events (``reemote.trace``).

The wave driver emits ``StepStartTrace``/``StepTrace`` around every request
step, ``BarrierStartTrace``/``BarrierTrace`` around every barrier rendezvous,
``PreviewStopTrace`` when a full preview truncates a host and ``WaveTrace``
when a wave closes, all through the same ``trace_events`` sink as the command
and fact traces. These tests pin the emission order, the wave/scope/host/
name fields, the elapsed timings, the preview ``assumed``/``estimated``/
``unknown`` markers and the per-wave record counts (including a wave that
spans several loop iterations, and a step-only wave).
"""

from reemote import (
    BarrierStartTrace,
    BarrierTrace,
    CommandTrace,
    FactTrace,
    FileExists,
    Host,
    PreviewStopTrace,
    Shell,
    StepStartTrace,
    StepTrace,
    WaveTrace,
    act,
    fact,
    files,
    op,
    run_waves,
    scoped,
    trace_events,
)
from reemote.trace import notify_stage
from tests.simulated_host import SimulatedHost

INVENTORY = [{"host": "web1", "family": "RedHat", "connection": {}}]


def host_factory(entry: dict) -> Host:
    host = SimulatedHost.from_inventory(entry)
    host.existing_files.add("/etc/motd")
    host.shell_results["echo hi"] = {
        "exit_status": 0,
        "stdout": "hi\n",
        "stderr": "",
    }
    return host


async def _run(deploy, **kwargs):
    events: list[object] = []
    with trace_events(events.append):
        report, _ = await run_waves(
            INVENTORY, deploy, host_factory=host_factory, **kwargs
        )
    return events, report


def test_notify_stage_is_a_noop_without_a_sink():
    notify_stage(WaveTrace(wave=0, records=1))
    notify_stage(
        StepStartTrace(
            host="web1", wave=0, scope=(), name="Write config"
        )
    )


async def test_apply_traces_step_and_barrier_stages_in_wave_order():
    def inner(host: Host):
        yield fact(FileExists, "/etc/motd")

    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield from scoped("apache", inner)(host)
        yield act(Shell, command="echo hi", name="greet")
        yield op(files.file, name="Write after", path="after")

    events, _report = await _run(deploy, dry=False)

    starts = [e for e in events if isinstance(e, StepStartTrace)]
    assert starts == [
        StepStartTrace(
            host="web1", wave=0, scope=(), name="Write config"
        ),
        StepStartTrace(
            host="web1", wave=2, scope=(), name="Write after"
        ),
    ]
    steps = [e for e in events if isinstance(e, StepTrace)]
    assert [
        (e.host, e.wave, e.scope, e.name, e.changed, e.skipped, e.estimated)
        for e in steps
    ] == [
        ("web1", 0, (), "Write config", True, False, False),
        ("web1", 2, (), "Write after", True, False, False),
    ]
    assert steps[0].reason == "config missing, will create"
    assert all(e.elapsed > 0 for e in steps)

    barrier_starts = [
        e for e in events if isinstance(e, BarrierStartTrace)
    ]
    assert barrier_starts == [
        BarrierStartTrace(
            host="web1", wave=0, scope=("apache",), label="FileExists"
        ),
        BarrierStartTrace(host="web1", wave=1, scope=(), label="greet"),
    ]
    barriers = [e for e in events if isinstance(e, BarrierTrace)]
    assert [
        (
            e.host,
            e.wave,
            e.scope,
            e.label,
            e.unknown,
            e.assumed,
            e.estimated,
        )
        for e in barriers
    ] == [
        ("web1", 0, ("apache",), "FileExists", False, False, False),
        ("web1", 1, (), "greet", False, False, False),
    ]
    assert barriers[0].outcome is True
    assert barriers[1].outcome == {
        "exit_status": 0,
        "stdout": "hi\n",
        "stderr": "",
    }
    assert all(e.elapsed > 0 for e in barriers)

    # One WaveTrace per closed wave; wave 0 spans the step iteration and the
    # barrier rendezvous, so its count covers both records.
    assert [e for e in events if isinstance(e, WaveTrace)] == [
        WaveTrace(wave=0, records=2),
        WaveTrace(wave=1, records=1),
        WaveTrace(wave=2, records=1),
    ]

    # A step starts before its command/fact IO and finishes after it; each
    # barrier starts before it runs and reports before its wave closes.
    first_start = events.index(starts[0])
    first_step = events.index(steps[0])
    assert any(
        isinstance(e, (CommandTrace, FactTrace))
        for e in events[first_start:first_step]
    )
    assert (
        events.index(barrier_starts[0])
        < events.index(barriers[0])
        < events.index(WaveTrace(wave=0, records=2))
    )


async def test_step_trace_carries_scope_path_and_closes_step_only_wave():
    def inner(host: Host):
        yield op(files.file, name="Scoped write", path="inside")

    def deploy(host: Host):
        yield from scoped("apache", inner)(host)

    events, _report = await _run(deploy, dry=False)

    assert [e for e in events if isinstance(e, StepStartTrace)] == [
        StepStartTrace(
            host="web1", wave=0, scope=("apache",), name="Scoped write"
        )
    ]
    steps = [e for e in events if isinstance(e, StepTrace)]
    assert len(steps) == 1
    assert steps[0].scope == ("apache",)
    assert steps[0].wave == 0
    assert steps[0].changed is True
    # A deploy with no barrier still closes its wave once the host finishes.
    assert [e for e in events if isinstance(e, WaveTrace)] == [
        WaveTrace(wave=0, records=1)
    ]


async def test_full_preview_traces_resolved_and_assumed_barrier_markers():
    def deploy(host: Host):
        exists = yield fact(FileExists, "/etc/motd")
        yield op(files.file, name=f"after fact ({exists})", path="after")
        yield act(Shell, command="echo hi", name="greet")
        yield op(files.file, name="after act", path="later")

    events, _report = await _run(
        deploy, dry=True, preview_barriers=True
    )

    # Only the resolvable (fact) barrier runs in the preview, so only it gets
    # a start event and a non-zero elapsed time.
    assert [e for e in events if isinstance(e, BarrierStartTrace)] == [
        BarrierStartTrace(
            host="web1", wave=0, scope=(), label="FileExists"
        )
    ]
    barriers = [e for e in events if isinstance(e, BarrierTrace)]
    assert [
        (e.wave, e.label, e.outcome, e.unknown, e.assumed, e.estimated)
        for e in barriers
    ] == [
        (0, "FileExists", True, False, False, False),
        (
            1,
            "greet",
            {"exit_status": 0, "stdout": "", "stderr": ""},
            False,
            True,
            False,
        ),
    ]
    assert barriers[0].elapsed > 0
    assert barriers[1].elapsed == 0.0

    assert [e for e in events if isinstance(e, StepStartTrace)] == [
        StepStartTrace(
            host="web1", wave=1, scope=(), name="after fact (True)"
        ),
        StepStartTrace(
            host="web1",
            wave=2,
            scope=(),
            name="after act",
            estimated=True,
        ),
    ]
    steps = [e for e in events if isinstance(e, StepTrace)]
    assert [
        (e.wave, e.name, e.changed, e.estimated) for e in steps
    ] == [
        (1, "after fact (True)", True, False),
        (2, "after act", True, True),
    ]
    assert [e for e in events if isinstance(e, WaveTrace)] == [
        WaveTrace(wave=0, records=1),
        WaveTrace(wave=1, records=2),
        WaveTrace(wave=2, records=1),
    ]
    # The preview runs no shell command (the action barrier is a stand-in).
    assert not any(isinstance(e, CommandTrace) for e in events)


async def test_conservative_preview_traces_unknown_barrier_without_running():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield fact(FileExists, "/etc/motd")

    events, _report = await _run(deploy, dry=True)

    assert not any(
        isinstance(e, BarrierStartTrace) for e in events
    )
    assert [e for e in events if isinstance(e, BarrierTrace)] == [
        BarrierTrace(
            host="web1",
            wave=0,
            scope=(),
            label="FileExists",
            elapsed=0.0,
            outcome=None,
            unknown=True,
        )
    ]
    assert [e for e in events if isinstance(e, WaveTrace)] == [
        WaveTrace(wave=0, records=2)
    ]


async def test_full_preview_truncation_emits_preview_stop_trace():
    def deploy(host: Host):
        yield act(Shell, command="echo hi", name="greet")
        raise RuntimeError("boom")

    events, _report = await _run(
        deploy, dry=True, preview_barriers=True
    )

    stops = [e for e in events if isinstance(e, PreviewStopTrace)]
    assert stops == [
        PreviewStopTrace(
            host="web1", wave=1, scope=(), reason="RuntimeError: boom"
        )
    ]
    waves = [e for e in events if isinstance(e, WaveTrace)]
    assert waves == [
        WaveTrace(wave=0, records=1),
        WaveTrace(wave=1, records=1),
    ]
    assert events.index(stops[0]) < events.index(waves[1])
