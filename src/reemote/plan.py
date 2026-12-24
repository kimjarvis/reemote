# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Machine-readable execution plan for a wave run (design doc section 8).

``execution_plan`` serializes a :class:`~reemote.drivers.WaveReport` into a
plain JSON-ready dict and ``format_execution_plan`` renders it as deterministic
JSON. The plan is a pure function of the report -- no IO, no driver behaviour
change and no timestamps -- so equal reports render byte-identically. Like the
text preview it describes, it is advisory and never enforced against apply.

The schema is versioned by :data:`PLAN_SCHEMA`: within ``reemote.plan/v1``
fields may be added (consumers ignore unknown keys), but renaming, retyping or
giving a field new meaning bumps the version. The plan is no more sensitive
than the apply log and the ``-vv`` trace: it omits request kwargs/args, env
values, payload bytes, privilege users/passwords, connection data and
fact/action/control outcome values, but it does include operation names,
reasons (often paths), target command text and host names.
"""

import json
from typing import Any

from .commands import TransferCommand, WaitCommand
from .drivers import (
    ApplyReport,
    StageRecord,
    WaveReport,
    _barrier_label,
    command_shell,
)
from .stages import (
    ActionRequest,
    CheckpointRequest,
    ControlRequest,
    FactRequest,
)

#: The plan schema identifier. Within one version fields may be added, but
#: existing fields are never renamed, retyped or given new meaning; such a
#: change bumps the version here.
PLAN_SCHEMA = "reemote.plan/v1"


def execution_plan(report: WaveReport) -> dict[str, Any]:
    """Build the JSON-ready plan for a ``WaveReport``.

    The plan is a pure function of ``report``: ``records`` keeps
    ``report.records`` order, top-level ``hosts`` lists distinct host names in
    first-appearance order, and every step, barrier and truncation record is
    rendered without request arguments, env values, payload bytes, privilege
    users or barrier outcome values.

    ``phase`` is ``"preview"`` when ``report.dry`` is true and ``"apply"``
    otherwise -- never inferred from whether records carry ``LogEntry``
    objects. A ``preview`` block is present only for a preview phase, with
    ``preview.barriers`` recording whether the dry run used full pass-through
    (``"assumed"``) or the conservative one-wave default (``"conservative"``).

    Args:
        report (WaveReport): The report returned by ``run_waves``.

    Returns:
        dict[str, Any]: A JSON-ready plan dict carrying ``schema``,
        ``driver``, ``phase``, ``hosts``, ``records`` and (for a dry report)
        ``preview``.
    """

    hosts: list[str] = []
    records: list[dict[str, Any]] = []
    for record in report.records:
        item = _plan_record(record)
        if item is None:
            continue
        records.append(item)
        if record.host and record.host not in hosts:
            hosts.append(record.host)

    plan: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "driver": "run_waves",
        "phase": "preview" if report.dry else "apply",
        "hosts": hosts,
        "records": records,
    }
    if report.dry:
        plan["preview"] = _plan_preview(report, records)
    return plan


def format_execution_plan(report: WaveReport, *, indent: int = 2) -> str:
    """Render the plan for a ``WaveReport`` as deterministic JSON.

    The result is ``json.dumps(execution_plan(report), indent=indent,
    sort_keys=True)`` without a trailing newline, so equal reports render
    byte-identically and callers can ``print()`` or ``sys.stdout.write()`` the
    string consistently.

    Args:
        report (WaveReport): The report returned by ``run_waves``.
        indent (int): The JSON indent passed to ``json.dumps``. Defaults to 2.

    Returns:
        str: The JSON document, without a trailing newline.
    """

    return json.dumps(execution_plan(report), indent=indent, sort_keys=True)


def _plan_record(record: StageRecord) -> dict[str, Any] | None:
    """Serialize one ``StageRecord`` as a step, barrier or truncated object."""
    if record.barrier is not None:
        return _plan_barrier(record)
    if record.planned is not None or record.log is not None:
        return _plan_step(record)
    if record.truncated:
        return {
            "kind": "truncated",
            "wave": record.wave,
            "host": record.host,
            "scope": list(record.scope),
            "reason": record.truncated,
        }
    return None


def _plan_barrier(record: StageRecord) -> dict[str, Any]:
    """Serialize a barrier record: kind, label, status and derived counts."""
    barrier = record.barrier
    if isinstance(barrier, FactRequest):
        kind = "fact"
    elif isinstance(barrier, ActionRequest):
        kind = "act"
    elif isinstance(barrier, CheckpointRequest):
        kind = "checkpoint"
    elif isinstance(barrier, ControlRequest):
        kind = "control"
    else:
        kind = type(barrier).__name__
    if record.unknown:
        status = "unknown"
    elif record.assumed:
        status = "assumed"
    else:
        status = "resolved"
    entry: dict[str, Any] = {
        "kind": "barrier",
        "wave": record.wave,
        "host": record.host,
        "scope": list(record.scope),
        "barrier": kind,
        "label": _barrier_label(barrier),
        "status": status,
        "estimated": record.estimated,
    }
    if isinstance(barrier, CheckpointRequest) and status != "unknown":
        # ``outcome`` holds the sliced ApplyReport (preview or apply). The
        # notified set matches ``changed_hosts``/``_barrier_outcome``: a
        # changed entry whose ``when`` guard skipped it is not a notification.
        outcome = (
            record.outcome if isinstance(record.outcome, ApplyReport) else ApplyReport()
        )
        entry["notified_hosts"] = sorted(
            {e.host for e in outcome.log if e.changed and not e.skipped}
        )
    return entry


def _plan_step(record: StageRecord) -> dict[str, Any]:
    """Serialize a step record from its planned request and/or apply log."""
    planned = record.planned
    log = record.log
    request = planned.request if planned is not None else None
    if request is not None:
        func = request.func
        function = f"{func.__module__}.{func.__qualname__}"
        privilege = {
            "sudo": request.sudo.elevates(),
            "su": request.su.elevates(),
            "doas": request.doas.elevates(),
        }
        env = sorted({key for key, _ in (request.env or ())})
    else:
        # A hand-built log-only record carries no request; fall back to the
        # concrete bools and env pairs the LogEntry itself stores. The real
        # driver always attaches both planned and log in an applied report.
        function = ""
        privilege = {
            "sudo": bool(log.sudo) if log is not None else False,
            "su": bool(log.su) if log is not None else False,
            "doas": bool(log.doas) if log is not None else False,
        }
        env = sorted({key for key, _ in (log.env if log is not None else ())})
    if log is not None:
        name = log.name
        changed = log.changed
        reason = log.reason
        skipped = log.skipped
        commands = log.commands
    else:
        name = request.name or request.func.__name__
        changed = planned.changed
        reason = planned.reason
        skipped = planned.skipped
        commands = planned.commands
    return {
        "kind": "step",
        "wave": record.wave,
        "host": record.host,
        "scope": list(record.scope),
        "function": function,
        "name": name,
        "changed": changed,
        "reason": reason,
        "skipped": skipped,
        "estimated": record.estimated,
        "privilege": privilege,
        "env": env,
        "commands": [_plan_command(cmd) for cmd in commands],
    }


def _plan_command(cmd: Any) -> dict[str, Any]:
    """Serialize one command descriptor as kind, descriptor name and text."""
    if isinstance(cmd, TransferCommand):
        kind = "transfer"
    elif isinstance(cmd, WaitCommand):
        kind = "wait"
    else:
        kind = "shell"
    entry: dict[str, Any] = {
        "kind": kind,
        "descriptor": type(cmd).__name__,
    }
    if kind != "wait":
        # Called with privilege flags and env off so neither the run-as users
        # nor env values can leak into the rendered command text. A transfer
        # renders its descriptor's own ``scp ...`` line (never payload bytes).
        entry["text"] = command_shell(cmd)
    return entry


def _plan_preview(report: WaveReport, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the ``preview`` block for a dry-run report."""
    assumed_barriers = sum(
        1
        for item in records
        if item["kind"] == "barrier" and item["status"] == "assumed"
    )
    unknown_barriers = sum(
        1
        for item in records
        if item["kind"] == "barrier" and item["status"] == "unknown"
    )
    truncated_hosts: list[str] = []
    for item in records:
        if item["kind"] == "truncated" and item["host"] not in truncated_hosts:
            truncated_hosts.append(item["host"])
    complete = unknown_barriers == 0 and not truncated_hosts
    assumption_free = (
        complete
        and assumed_barriers == 0
        and not any(
            item.get("estimated", False)
            for item in records
            if item["kind"] in ("step", "barrier")
        )
    )
    return {
        "barriers": "assumed" if report.preview_barriers else "conservative",
        "complete": complete,
        "assumption_free": assumption_free,
        "assumed_barriers": assumed_barriers,
        "unknown_barriers": unknown_barriers,
        "truncated_hosts": truncated_hosts,
    }


__all__ = [
    "PLAN_SCHEMA",
    "execution_plan",
    "format_execution_plan",
]
