# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the machine-readable execution plan (design doc section 8).

Covers ``reemote.plan``: the golden preview plan, deterministic JSON rendering,
sensitivity (request arguments, env values, payloads, privilege users and
barrier outcome values are absent), conservative vs assumed previews,
``phase`` derived from ``report.dry``, ``complete``/``assumption_free``
combinations, barrier and step ``estimated`` markers, ``notified_hosts``,
command ``kind`` mapping, unknown and truncated records, package exports and a
real full-preview report produced by ``run_waves``.
"""

import json
from dataclasses import dataclass

from reemote import (
    PLAN_SCHEMA,
    ApplyReport,
    Command,
    FileExists,
    Host,
    LogEntry,
    OperationRequest,
    PlannedOperation,
    PutCommand,
    Shell,
    StageRecord,
    StringCommand,
    TransferCommand,
    WaitCommand,
    WaveReport,
    act,
    checkpoint,
    control,
    execution_plan,
    fact,
    files,
    format_execution_plan,
    op,
    run_waves,
)
from reemote import plan as plan_module
from tests.simulated_host import SimulatedHost


class _NamedStream:
    """A minimal IO-like source whose loggable form is ``app.conf``."""

    name = "app.conf"

    def __init__(self, data: bytes = b"payload") -> None:
        self.data = data


@dataclass(frozen=True)
class _BlockingWait(WaitCommand):
    """A wait descriptor with a loggable ``__str__`` and no shell form."""

    def __str__(self) -> str:
        return "wait for the service"


class _Both(TransferCommand, WaitCommand):
    """A descriptor that is both a transfer and a wait (mapping precedence)."""

    def __str__(self) -> str:
        return "transfer-and-wait"


class _CustomCommand(Command):
    """A plain command descriptor whose shell form comes from ``__str__``."""

    def __str__(self) -> str:
        return "raw fallback text"


def _never(host: Host) -> bool:
    """A ``when`` guard that always fails (static, module-level)."""
    return False


async def _noop() -> None:
    """A control coroutine returning ``None``."""


def _golden_report() -> WaveReport:
    changed_request = op(
        files.put,
        name="Put config",
        src=_NamedStream(),
        dest="/etc/example/app.conf",
        sudo=True,
        env={"ZED": "asecret", "ALPHA": "bsecret"},
    )
    put = PutCommand(src=_NamedStream(), dest="/etc/example/app.conf")
    skipped_request = op(
        files.put,
        name="Put config",
        src=_NamedStream(),
        dest="/etc/example/app.conf",
        when=_never,
    )
    checkpoint_outcome = ApplyReport(
        log=[
            LogEntry(host="web1", name="a", changed=True, reason=""),
            LogEntry(host="web2", name="b", changed=True, reason=""),
            LogEntry(host="web3", name="c", changed=True, reason="", skipped=True),
            LogEntry(host="web2", name="d", changed=False, reason=""),
            LogEntry(host="web1", name="e", changed=True, reason=""),
        ]
    )
    return WaveReport(
        records=[
            StageRecord(
                wave=0,
                scope=("web", "apache"),
                host="web1",
                planned=PlannedOperation(
                    request=changed_request,
                    changed=True,
                    reason=(
                        "file /etc/example/app.conf missing or differs from the "
                        "local source"
                    ),
                    commands=(put,),
                ),
            ),
            StageRecord(
                wave=0,
                scope=("web", "apache"),
                host="web2",
                planned=PlannedOperation(
                    request=skipped_request,
                    changed=False,
                    reason="when guard _never",
                    commands=(),
                    skipped=True,
                ),
            ),
            StageRecord(
                wave=1,
                scope=("web", "apache"),
                host="web1",
                barrier=fact(FileExists, "/etc/motd", name="motd present"),
                outcome=True,
            ),
            StageRecord(
                wave=1,
                scope=("web", "apache"),
                host="web1",
                barrier=act(Shell, command="cat /etc/hosts", name="Read back"),
                outcome={"exit_status": 0, "stdout": "must not appear", "stderr": ""},
                assumed=True,
            ),
            StageRecord(
                wave=1,
                scope=("web", "apache"),
                host="web1",
                barrier=control(_noop, name="Fetch archive key"),
                outcome="must not appear",
                assumed=True,
                estimated=True,
            ),
            StageRecord(
                wave=1,
                scope=("web", "apache"),
                host="web1",
                barrier=checkpoint("configure done"),
                outcome=checkpoint_outcome,
                assumed=True,
            ),
            StageRecord(
                wave=2,
                scope=("web", "apache"),
                host="web2",
                truncated=(
                    "AttributeError: 'NoneType' object has no attribute 'encode'"
                ),
            ),
        ],
        dry=True,
        preview_barriers=True,
    )


def test_plan_public_api_is_exported_from_package_and_module():
    from reemote import (
        execution_plan as package_execution_plan,
    )
    from reemote import (
        format_execution_plan as package_format_execution_plan,
    )
    from reemote.plan import execution_plan as module_execution_plan
    from reemote.plan import format_execution_plan as module_format_execution_plan

    assert PLAN_SCHEMA == "reemote.plan/v1"
    assert plan_module.PLAN_SCHEMA is PLAN_SCHEMA
    assert package_execution_plan is module_execution_plan
    assert package_format_execution_plan is module_format_execution_plan
    assert plan_module.__all__ == [
        "PLAN_SCHEMA",
        "execution_plan",
        "format_execution_plan",
    ]
    import reemote

    for name in ("PLAN_SCHEMA", "execution_plan", "format_execution_plan"):
        assert name in reemote.__all__


def test_golden_preview_plan_pins_every_record():
    report = _golden_report()

    assert execution_plan(report) == {
        "schema": "reemote.plan/v1",
        "driver": "run_waves",
        "phase": "preview",
        "preview": {
            "barriers": "assumed",
            "complete": False,
            "assumption_free": False,
            "assumed_barriers": 3,
            "unknown_barriers": 0,
            "truncated_hosts": ["web2"],
        },
        "hosts": ["web1", "web2"],
        "records": [
            {
                "kind": "step",
                "wave": 0,
                "host": "web1",
                "scope": ["web", "apache"],
                "function": "reemote.modules.files.files.put",
                "name": "Put config",
                "changed": True,
                "reason": (
                    "file /etc/example/app.conf missing or differs from the "
                    "local source"
                ),
                "skipped": False,
                "estimated": False,
                "privilege": {"sudo": True, "su": False, "doas": False},
                "env": ["ALPHA", "ZED"],
                "commands": [
                    {
                        "kind": "transfer",
                        "descriptor": "PutCommand",
                        "text": "scp app.conf -> /etc/example/app.conf",
                    }
                ],
            },
            {
                "kind": "step",
                "wave": 0,
                "host": "web2",
                "scope": ["web", "apache"],
                "function": "reemote.modules.files.files.put",
                "name": "Put config",
                "changed": False,
                "reason": "when guard _never",
                "skipped": True,
                "estimated": False,
                "privilege": {"sudo": False, "su": False, "doas": False},
                "env": [],
                "commands": [],
            },
            {
                "kind": "barrier",
                "wave": 1,
                "host": "web1",
                "scope": ["web", "apache"],
                "barrier": "fact",
                "label": "motd present",
                "status": "resolved",
                "estimated": False,
            },
            {
                "kind": "barrier",
                "wave": 1,
                "host": "web1",
                "scope": ["web", "apache"],
                "barrier": "act",
                "label": "Read back",
                "status": "assumed",
                "estimated": False,
            },
            {
                "kind": "barrier",
                "wave": 1,
                "host": "web1",
                "scope": ["web", "apache"],
                "barrier": "control",
                "label": "Fetch archive key",
                "status": "assumed",
                "estimated": True,
            },
            {
                "kind": "barrier",
                "wave": 1,
                "host": "web1",
                "scope": ["web", "apache"],
                "barrier": "checkpoint",
                "label": "configure done",
                "status": "assumed",
                "estimated": False,
                "notified_hosts": ["web1", "web2"],
            },
            {
                "kind": "truncated",
                "wave": 2,
                "host": "web2",
                "scope": ["web", "apache"],
                "reason": (
                    "AttributeError: 'NoneType' object has no attribute 'encode'"
                ),
            },
        ],
    }
    assert "must not appear" not in format_execution_plan(report)


def test_format_execution_plan_is_deterministic_and_pins_bytes():
    report = _golden_report()
    first = format_execution_plan(report)
    second = format_execution_plan(report)

    assert first == second
    assert not first.endswith("\n")
    assert first == json.dumps(execution_plan(report), indent=2, sort_keys=True)
    assert json.loads(first) == execution_plan(report)
    assert first.splitlines()[1] == '  "driver": "run_waves",'
    assert format_execution_plan(report, indent=4) == json.dumps(
        execution_plan(report), indent=4, sort_keys=True
    )
    assert format_execution_plan(report, indent=None) == json.dumps(
        execution_plan(report), indent=None, sort_keys=True
    )

    plan_records = execution_plan(report)["records"]
    assert [record["kind"] for record in plan_records] == [
        "step",
        "step",
        "barrier",
        "barrier",
        "barrier",
        "barrier",
        "truncated",
    ]

    # Records keep ``report.records`` order; hosts are first-appearance.
    reversed_report = WaveReport(
        records=list(reversed(report.records)),
        dry=True,
        preview_barriers=True,
    )
    reversed_plan = execution_plan(reversed_report)
    assert [record["host"] for record in reversed_plan["records"]] == [
        "web2",
        "web1",
        "web1",
        "web1",
        "web1",
        "web2",
        "web1",
    ]
    assert reversed_plan["hosts"] == ["web2", "web1"]


def test_print_format_execution_plan_adds_one_newline(capsys):
    report = WaveReport(dry=True)

    print(format_execution_plan(report))

    captured = capsys.readouterr()
    assert captured.out == (
        json.dumps(execution_plan(report), indent=2, sort_keys=True) + "\n"
    )
    assert captured.err == ""


def test_empty_preview_report_is_complete_and_assumption_free():
    assert execution_plan(WaveReport(dry=True)) == {
        "schema": "reemote.plan/v1",
        "driver": "run_waves",
        "phase": "preview",
        "preview": {
            "barriers": "conservative",
            "complete": True,
            "assumption_free": True,
            "assumed_barriers": 0,
            "unknown_barriers": 0,
            "truncated_hosts": [],
        },
        "hosts": [],
        "records": [],
    }


def test_preview_barriers_flag_maps_to_conservative_and_assumed():
    record = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=fact(FileExists, "/etc/motd"),
        outcome=True,
    )

    conservative = execution_plan(
        WaveReport(records=[record], dry=True, preview_barriers=False)
    )
    assert conservative["preview"]["barriers"] == "conservative"
    assert conservative["preview"]["complete"] is True
    assert conservative["preview"]["assumption_free"] is True

    assumed = execution_plan(
        WaveReport(records=[record], dry=True, preview_barriers=True)
    )
    assert assumed["preview"]["barriers"] == "assumed"
    # A resolved fact is not an assumption even under the full-preview flag.
    assert assumed["preview"]["assumed_barriers"] == 0
    assert assumed["preview"]["complete"] is True
    assert assumed["preview"]["assumption_free"] is True


def test_phase_is_derived_from_report_dry_not_log_entries():
    request = op(
        files.put,
        name="Put config",
        src=_NamedStream(),
        dest="/etc/example/app.conf",
        sudo=True,
        env={"B": "two", "A": "one"},
    )
    planned = PlannedOperation(
        request=request,
        changed=False,
        reason="planned reason",
        commands=(),
    )
    log = LogEntry(
        host="web1",
        name="Put config (log)",
        changed=True,
        reason="applied reason",
        commands=(StringCommand("echo applied"),),
        sudo=True,
        env=(("A", "one"), ("B", "two")),
        scope=("web",),
    )
    report = WaveReport(
        records=[
            StageRecord(
                wave=0,
                scope=("web",),
                host="web1",
                planned=planned,
                log=log,
            )
        ],
        dry=False,
    )

    plan = execution_plan(report)

    assert plan["phase"] == "apply"
    assert "preview" not in plan
    assert plan["hosts"] == ["web1"]
    assert plan["records"] == [
        {
            "kind": "step",
            "wave": 0,
            "host": "web1",
            "scope": ["web"],
            "function": "reemote.modules.files.files.put",
            "name": "Put config (log)",
            "changed": True,
            "reason": "applied reason",
            "skipped": False,
            "estimated": False,
            "privilege": {"sudo": True, "su": False, "doas": False},
            "env": ["A", "B"],
            "commands": [
                {
                    "kind": "shell",
                    "descriptor": "StringCommand",
                    "text": "echo applied",
                }
            ],
        }
    ]


def test_log_only_applied_record_falls_back_to_log_fields():
    log = LogEntry(
        host="web1",
        name="Legacy entry",
        changed=True,
        reason="done",
        commands=(StringCommand("true"),),
        su=True,
        env=(("Z", "z"), ("A", "a")),
        scope=("web", "apache"),
    )
    report = WaveReport(
        records=[StageRecord(wave=0, scope=("web", "apache"), host="web1", log=log)],
        dry=False,
    )

    assert execution_plan(report)["records"] == [
        {
            "kind": "step",
            "wave": 0,
            "host": "web1",
            "scope": ["web", "apache"],
            "function": "",
            "name": "Legacy entry",
            "changed": True,
            "reason": "done",
            "skipped": False,
            "estimated": False,
            "privilege": {"sudo": False, "su": True, "doas": False},
            "env": ["A", "Z"],
            "commands": [
                {"kind": "shell", "descriptor": "StringCommand", "text": "true"}
            ],
        }
    ]


def test_applied_barrier_only_and_empty_reports_have_no_preview_block():
    barrier_report = WaveReport(
        records=[
            StageRecord(
                wave=0,
                scope=(),
                host="web1",
                barrier=checkpoint("done"),
                outcome=ApplyReport(
                    log=[
                        LogEntry(host="web2", name="x", changed=True, reason=""),
                        LogEntry(host="web1", name="y", changed=True, reason=""),
                    ]
                ),
            )
        ],
        dry=False,
    )

    plan = execution_plan(barrier_report)

    assert plan["phase"] == "apply"
    assert "preview" not in plan
    assert plan["hosts"] == ["web1"]
    assert plan["records"] == [
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "checkpoint",
            "label": "done",
            "status": "resolved",
            "estimated": False,
            "notified_hosts": ["web1", "web2"],
        }
    ]

    empty_plan = execution_plan(WaveReport())
    assert empty_plan == {
        "schema": "reemote.plan/v1",
        "driver": "run_waves",
        "phase": "apply",
        "hosts": [],
        "records": [],
    }


def test_complete_and_assumption_free_combinations():
    fact_record = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=fact(FileExists, "/etc/motd"),
        outcome=True,
    )
    assumed_record = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=act(Shell, command="echo hi", name="assume"),
        outcome={"exit_status": 0, "stdout": "", "stderr": ""},
        assumed=True,
    )
    unknown_record = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=act(Shell, command="echo hi", name="unknown"),
        unknown=True,
    )
    estimated_fact = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        barrier=fact(FileExists, "/etc/motd"),
        outcome=True,
        estimated=True,
    )
    truncated_web2 = StageRecord(
        wave=1, scope=(), host="web2", truncated="ValueError: boom"
    )
    truncated_web1 = StageRecord(
        wave=1, scope=(), host="web1", truncated="ValueError: bang"
    )
    truncated_web2_again = StageRecord(
        wave=2, scope=(), host="web2", truncated="ValueError: again"
    )

    def preview(*records: StageRecord) -> dict:
        return execution_plan(
            WaveReport(records=list(records), dry=True, preview_barriers=True)
        )["preview"]

    assert preview(fact_record) == {
        "barriers": "assumed",
        "complete": True,
        "assumption_free": True,
        "assumed_barriers": 0,
        "unknown_barriers": 0,
        "truncated_hosts": [],
    }
    assert preview(assumed_record) == {
        "barriers": "assumed",
        "complete": True,
        "assumption_free": False,
        "assumed_barriers": 1,
        "unknown_barriers": 0,
        "truncated_hosts": [],
    }
    assert preview(estimated_fact) == {
        "barriers": "assumed",
        "complete": True,
        "assumption_free": False,
        "assumed_barriers": 0,
        "unknown_barriers": 0,
        "truncated_hosts": [],
    }
    assert preview(unknown_record) == {
        "barriers": "assumed",
        "complete": False,
        "assumption_free": False,
        "assumed_barriers": 0,
        "unknown_barriers": 1,
        "truncated_hosts": [],
    }
    assert preview(
        assumed_record,
        unknown_record,
        truncated_web2,
        truncated_web1,
        truncated_web2_again,
    ) == {
        "barriers": "assumed",
        "complete": False,
        "assumption_free": False,
        "assumed_barriers": 1,
        "unknown_barriers": 1,
        "truncated_hosts": ["web2", "web1"],
    }


def test_barrier_kinds_labels_and_status():
    records = [
        StageRecord(
            wave=0,
            scope=(),
            host="web1",
            barrier=fact(FileExists, "/etc/motd"),
            outcome=True,
        ),
        StageRecord(
            wave=0,
            scope=(),
            host="web1",
            barrier=act(Shell, command="x"),
            outcome={"exit_status": 0, "stdout": "", "stderr": ""},
        ),
        StageRecord(
            wave=0,
            scope=(),
            host="web1",
            barrier=checkpoint(),
            outcome=ApplyReport(),
        ),
        StageRecord(
            wave=0, scope=(), host="web1", barrier=control(_noop), outcome=None
        ),
        StageRecord(
            wave=0,
            scope=(),
            host="web1",
            barrier=checkpoint("unknown done"),
            outcome=ApplyReport(
                log=[LogEntry(host="web1", name="a", changed=True, reason="")]
            ),
            unknown=True,
        ),
    ]
    plan = execution_plan(WaveReport(records=records, dry=True, preview_barriers=True))

    assert plan["records"] == [
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "fact",
            "label": "FileExists",
            "status": "resolved",
            "estimated": False,
        },
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "act",
            "label": "Shell",
            "status": "resolved",
            "estimated": False,
        },
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "checkpoint",
            "label": "checkpoint",
            "status": "resolved",
            "estimated": False,
            "notified_hosts": [],
        },
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "control",
            "label": "_noop",
            "status": "resolved",
            "estimated": False,
        },
        {
            "kind": "barrier",
            "wave": 0,
            "host": "web1",
            "scope": [],
            "barrier": "checkpoint",
            "label": "unknown done",
            "status": "unknown",
            "estimated": False,
        },
    ]


def test_checkpoint_notified_hosts_excludes_skipped_and_unchanged():
    outcome = ApplyReport(
        log=[
            LogEntry(host="web2", name="a", changed=True, reason=""),
            LogEntry(host="web1", name="b", changed=True, reason=""),
            LogEntry(host="web2", name="c", changed=True, reason="", skipped=True),
            LogEntry(host="web3", name="d", changed=False, reason=""),
            LogEntry(host="web1", name="e", changed=True, reason=""),
        ]
    )
    assumed = StageRecord(
        wave=1,
        scope=("web",),
        host="web1",
        barrier=checkpoint("configure done"),
        outcome=outcome,
        assumed=True,
        estimated=True,
    )
    resolved = StageRecord(
        wave=1,
        scope=("web",),
        host="web1",
        barrier=checkpoint("apply done", scope=("web",)),
        outcome=outcome,
    )
    unknown = StageRecord(
        wave=1,
        scope=("web",),
        host="web1",
        barrier=checkpoint("unknown done"),
        outcome=outcome,
        unknown=True,
    )
    plan = execution_plan(
        WaveReport(
            records=[assumed, resolved, unknown],
            dry=True,
            preview_barriers=True,
        )
    )

    assert plan["records"][0]["status"] == "assumed"
    assert plan["records"][0]["estimated"] is True
    assert plan["records"][0]["notified_hosts"] == ["web1", "web2"]
    assert plan["records"][1]["status"] == "resolved"
    assert plan["records"][1]["notified_hosts"] == ["web1", "web2"]
    assert plan["records"][2]["status"] == "unknown"
    assert "notified_hosts" not in plan["records"][2]


def test_command_kinds_descriptor_names_and_text():
    commands = (
        StringCommand("cat /etc/hosts"),
        PutCommand(src=_NamedStream(), dest="/etc/example/app.conf"),
        _BlockingWait(),
        _Both(),
        _CustomCommand(),
    )
    request = op(
        files.file,
        name="Mixed",
        path="x",
        sudo=True,
        env={"TOKEN": "secret"},
    )
    record = StageRecord(
        wave=0,
        scope=(),
        host="web1",
        planned=PlannedOperation(
            request=request,
            changed=True,
            reason="mixed commands",
            commands=commands,
        ),
    )
    plan = execution_plan(WaveReport(records=[record], dry=True))

    assert plan["records"][0]["commands"] == [
        {"kind": "shell", "descriptor": "StringCommand", "text": "cat /etc/hosts"},
        {
            "kind": "transfer",
            "descriptor": "PutCommand",
            "text": "scp app.conf -> /etc/example/app.conf",
        },
        {"kind": "wait", "descriptor": "_BlockingWait"},
        {
            "kind": "transfer",
            "descriptor": "_Both",
            "text": "transfer-and-wait",
        },
        {"kind": "shell", "descriptor": "_CustomCommand", "text": "raw fallback text"},
    ]


def test_plan_omits_kwargs_env_values_payloads_users_and_outcomes():
    payload = _NamedStream(data=b"PAYLOAD_SECRET_XYZ")
    request = OperationRequest(
        func=files.put,
        args=("ARGS_SECRET_XYZ",),
        kwargs={
            "src": payload,
            "dest": "/etc/example/app.conf",
            "content": "KWARG_SECRET_XYZ",
        },
        name="Put config",
        sudo=True,
        env={"API_TOKEN": "ENV_SECRET_XYZ"},
        scope=("web",),
    )
    put = PutCommand(src=payload, dest="/etc/example/app.conf")
    planned = PlannedOperation(
        request=request,
        changed=True,
        reason="file changed",
        commands=(put,),
    )
    log = LogEntry(
        host="web1",
        name="Put config",
        changed=True,
        reason="file changed",
        commands=(put,),
        sudo=True,
        sudo_user="SUDO_USER_SECRET_XYZ",
        su_user="SU_USER_SECRET_XYZ",
        doas_user="DOAS_USER_SECRET_XYZ",
        env=(("API_TOKEN", "ENV_SECRET_XYZ"),),
        scope=("web",),
    )
    records = [
        StageRecord(wave=0, scope=("web",), host="web1", planned=planned, log=log),
        StageRecord(
            wave=1,
            scope=("web",),
            host="web1",
            barrier=fact(FileExists, "/etc/motd"),
            outcome="FACT_OUTCOME_SECRET_XYZ",
        ),
        StageRecord(
            wave=1,
            scope=("web",),
            host="web1",
            barrier=act(Shell, command="echo hi"),
            outcome={
                "exit_status": 0,
                "stdout": "ACTION_STDOUT_SECRET_XYZ",
                "stderr": "ACTION_STDERR_SECRET_XYZ",
            },
            assumed=True,
        ),
        StageRecord(
            wave=1,
            scope=("web",),
            host="web1",
            barrier=control(_noop),
            outcome="CONTROL_OUTCOME_SECRET_XYZ",
            assumed=True,
        ),
        StageRecord(
            wave=1,
            scope=("web",),
            host="web1",
            barrier=checkpoint("done done"),
            outcome=ApplyReport(
                log=[
                    LogEntry(
                        host="web1",
                        name="CHECKPOINT_NAME_SECRET_XYZ",
                        changed=True,
                        reason="CHECKPOINT_REASON_SECRET_XYZ",
                    )
                ]
            ),
            assumed=True,
        ),
    ]
    report = WaveReport(records=records, dry=True, preview_barriers=True)

    dumped = format_execution_plan(report)
    plan = json.loads(dumped)

    for secret in (
        "ARGS_SECRET_XYZ",
        "KWARG_SECRET_XYZ",
        "PAYLOAD_SECRET_XYZ",
        "ENV_SECRET_XYZ",
        "SUDO_USER_SECRET_XYZ",
        "SU_USER_SECRET_XYZ",
        "DOAS_USER_SECRET_XYZ",
        "FACT_OUTCOME_SECRET_XYZ",
        "ACTION_STDOUT_SECRET_XYZ",
        "ACTION_STDERR_SECRET_XYZ",
        "CONTROL_OUTCOME_SECRET_XYZ",
        "CHECKPOINT_NAME_SECRET_XYZ",
        "CHECKPOINT_REASON_SECRET_XYZ",
    ):
        assert secret not in dumped

    step = plan["records"][0]
    assert step["env"] == ["API_TOKEN"]
    assert step["privilege"] == {"sudo": True, "su": False, "doas": False}
    assert step["commands"] == [
        {
            "kind": "transfer",
            "descriptor": "PutCommand",
            "text": "scp app.conf -> /etc/example/app.conf",
        }
    ]
    assert plan["records"][4]["notified_hosts"] == ["web1"]


def test_truncated_record_serializes_reason_and_scope():
    record = StageRecord(
        wave=2,
        scope=("web", "apache"),
        host="web2",
        truncated="AttributeError: 'NoneType' object has no attribute 'encode'",
    )
    plan = execution_plan(WaveReport(records=[record], dry=True, preview_barriers=True))

    assert plan["records"] == [
        {
            "kind": "truncated",
            "wave": 2,
            "host": "web2",
            "scope": ["web", "apache"],
            "reason": ("AttributeError: 'NoneType' object has no attribute 'encode'"),
        }
    ]
    assert plan["preview"]["truncated_hosts"] == ["web2"]
    assert plan["preview"]["complete"] is False
    assert plan["preview"]["assumption_free"] is False

    root_plan = execution_plan(
        WaveReport(
            records=[StageRecord(wave=0, scope=(), host="web1", truncated="boom")],
            dry=True,
        )
    )
    assert root_plan["records"][0]["scope"] == []


def test_unknown_barrier_is_a_barrier_record_not_truncated():
    record = StageRecord(
        wave=1,
        scope=("web",),
        host="web1",
        barrier=act(Shell, command="echo x", name="Bespoke"),
        unknown=True,
        estimated=True,
    )
    plan = execution_plan(WaveReport(records=[record], dry=True, preview_barriers=True))

    assert plan["records"] == [
        {
            "kind": "barrier",
            "wave": 1,
            "host": "web1",
            "scope": ["web"],
            "barrier": "act",
            "label": "Bespoke",
            "status": "unknown",
            "estimated": True,
        }
    ]
    assert plan["preview"]["unknown_barriers"] == 1
    assert plan["preview"]["complete"] is False
    assert plan["preview"]["assumption_free"] is False


INVENTORY = [
    {"host": "web1", "family": "RedHat", "connection": {}},
    {"host": "web2", "family": "Ubuntu", "connection": {}},
]


def _host_factory(entry: dict) -> Host:
    return SimulatedHost.from_inventory(entry)


async def test_plan_of_real_full_preview_report():
    def deploy(host: Host):
        yield op(files.file, name="Write config", path="config")
        yield act(Shell, command="echo hi", name="Read back")
        yield op(files.file, name="Write after read", path="after")
        yield checkpoint("configure done")

    report, _hosts = await run_waves(
        INVENTORY,
        deploy,
        host_factory=_host_factory,
        dry=True,
        preview_barriers=True,
    )

    plan = execution_plan(report)

    assert plan["phase"] == "preview"
    assert plan["preview"] == {
        "barriers": "assumed",
        "complete": True,
        "assumption_free": False,
        "assumed_barriers": 4,
        "unknown_barriers": 0,
        "truncated_hosts": [],
    }
    assert plan["hosts"] == ["web1", "web2"]
    steps = [record for record in plan["records"] if record["kind"] == "step"]
    assert [record["name"] for record in steps] == [
        "Write config",
        "Write config",
        "Write after read",
        "Write after read",
    ]
    assert all(
        record["function"] == "reemote.modules.files.files.file" for record in steps
    )
    assert [record["estimated"] for record in steps] == [
        False,
        False,
        True,
        True,
    ]
    action_records = [
        record for record in plan["records"] if record.get("barrier") == "act"
    ]
    assert len(action_records) == 2
    assert all(record["status"] == "assumed" for record in action_records)
    assert all(record["label"] == "Read back" for record in action_records)
    checkpoints = [
        record for record in plan["records"] if record.get("barrier") == "checkpoint"
    ]
    assert len(checkpoints) == 2
    assert all(record["status"] == "assumed" for record in checkpoints)
    assert all(record["notified_hosts"] == ["web1", "web2"] for record in checkpoints)
