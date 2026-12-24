# Plan

`reemote.plan` serializes the [`WaveReport`][reemote.drivers.WaveReport] returned
by [`run_waves`][reemote.drivers.run_waves] as a deterministic, machine-readable
JSON document. It adds no planning implementation and changes no driver
behaviour: the plan is a pure function of the report, so a dry preview and its
plan always agree. Like the text preview it describes, it is advisory and is
never enforced against apply.

[`execution_plan`][reemote.plan.execution_plan] returns a JSON-ready `dict`;
[`format_execution_plan`][reemote.plan.format_execution_plan] renders it with
`json.dumps(plan, indent=indent, sort_keys=True)` and no trailing newline, so
`print(format_execution_plan(report))` adds exactly one newline. The schema is
versioned by the module constant `PLAN_SCHEMA`, currently `"reemote.plan/v1"`.

```python
from reemote import execution_plan, format_execution_plan

report = ...  # the WaveReport returned by run_waves
plan = execution_plan(report)         # JSON-ready dict
text = format_execution_plan(report)  # deterministic JSON string
```

The `reemote` CLI exposes the same document for a dry wave run, printing only
the JSON on stdout (user prints and traces go to stderr):

```bash
uv run reemote wave inventory.json roles.apache --dry --format json > plan.json
```

## Schema

Top-level object:

```json
{
  "schema": "reemote.plan/v1",
  "driver": "run_waves",
  "phase": "preview",
  "preview": {
    "barriers": "assumed",
    "complete": false,
    "assumption_free": false,
    "assumed_barriers": 2,
    "unknown_barriers": 0,
    "truncated_hosts": ["web2"]
  },
  "hosts": ["web1", "web2"],
  "records": []
}
```

- `schema` is `PLAN_SCHEMA`; `driver` is `"run_waves"`.
- `phase` is `"preview"` or `"apply"`, derived from `WaveReport.dry` — never
  from whether records carry [`LogEntry`][reemote.drivers.LogEntry] objects. An
  applied deploy with only barrier records or no records at all is still
  `"apply"`.
- `preview` is present only when `phase == "preview"` (conservative or full dry
  preview); an apply plan has no `preview` block.
- `preview.barriers` is `"assumed"` when `WaveReport.preview_barriers` is true
  and `"conservative"` for the one-wave default.
- `preview.complete` is true when no barrier record is `unknown` and no host
  was truncated.
- `preview.assumption_free` is true when `complete` is true, no barrier record
  has `status == "assumed"`, and no step or barrier record is `estimated`. The
  name is deliberately *assumption-free*, not *exact*: even a barrier-free
  preview materializes against pre-apply host state within the wave, so it
  never promises the apply pass will produce identical `changed` results or
  branches.
- `preview.assumed_barriers` and `preview.unknown_barriers` count barrier
  records by `status`; `preview.truncated_hosts` lists truncated host names in
  first-appearance order.
- `hosts` lists distinct host names in first-appearance order across `records`
  (empty when the deploy produced no records), so a consumer can index hosts
  without re-reading the inventory.

Each element of `records` is one of three objects, in `report.records` order.

### Step records

A record with a [`PlannedOperation`][reemote.drivers.PlannedOperation] or a
[`LogEntry`][reemote.drivers.LogEntry]:

```json
{
  "kind": "step",
  "wave": 0,
  "host": "web1",
  "scope": ["web", "apache"],
  "function": "reemote.modules.files.files.put",
  "name": "Put config",
  "changed": true,
  "reason": "file /etc/example/app.conf missing or differs from the local source",
  "skipped": false,
  "estimated": false,
  "privilege": {"sudo": false, "su": false, "doas": false},
  "env": [],
  "commands": [
    {
      "kind": "transfer",
      "descriptor": "PutCommand",
      "text": "scp app.conf -> /etc/example/app.conf"
    }
  ]
}
```

- `function` is `f"{func.__module__}.{func.__qualname__}"`, or `""` for a
  hand-built log-only record that carries no request. `name` is the request
  label (`request.name or func.__name__`), matching the rendered line; in an
  applied report the outcome fields come from `LogEntry` (same values).
- `changed`, `reason` and `skipped` come from `PlannedOperation` (or from
  `LogEntry` in an apply report); `estimated` is `StageRecord.estimated`.
- `privilege` collapses the request's tri-states with `elevates()`. Run-as
  users and passwords never appear (they live in the inventory's `privilege`
  section).
- `env` is the sorted list of keys from the request's normalized env pairs;
  values are omitted. Command text is rendered without privilege flags and
  without env so the values cannot leak into `text` either.
- `commands` is a list in yield order. `kind` is `"transfer"` when
  `isinstance(cmd, TransferCommand)`, else `"wait"` when
  `isinstance(cmd, WaitCommand)`, else `"shell"` (checked in that exact order).
  `descriptor` is `type(cmd).__name__`. `text` is the shell form of the
  descriptor for shell and transfer commands (for a transfer it is the
  descriptor's own `scp ...` rendering, never payload bytes) and is omitted for
  a wait command, which has no shell form.

### Barrier records

A record with a barrier:

```json
{
  "kind": "barrier",
  "wave": 1,
  "host": "web1",
  "scope": ["web", "apache"],
  "barrier": "checkpoint",
  "label": "configure done",
  "status": "assumed",
  "estimated": false,
  "notified_hosts": ["web1"]
}
```

- `barrier` is `"fact"`, `"act"`, `"checkpoint"` or `"control"` by type;
  `label` is the same label the text tree prints.
- `status` is `"resolved"` for a fact actually read (and for every barrier in
  an apply report), `"assumed"` for a derived checkpoint or an action/control
  stand-in, and `"unknown"` for an unresolvable barrier.
- `estimated` is `StageRecord.estimated`: true when the barrier was reached
  after an earlier assumed barrier on the same host, including a resolved fact
  whose read reflects state the assumed path did not create.
- `notified_hosts` is present only on checkpoint records whose status is
  `"resolved"` or `"assumed"`: the sorted set of hosts with a changed,
  non-skipped entry in the checkpoint's `ApplyReport` outcome, matching
  `changed_hosts` semantics. It is omitted on `unknown` checkpoints and on
  fact/act/control records.
- No raw outcome value (fact value, action result, control return) is
  serialized; the status and the following step records carry what the preview
  knows.

### Truncated records

A record with a truncation reason:

```json
{
  "kind": "truncated",
  "wave": 2,
  "host": "web2",
  "scope": ["web", "apache"],
  "reason": "AttributeError: 'NoneType' object has no attribute 'encode'"
}
```

- `reason` is the same string the text tree prints, formatted once by the
  driver as `f"{type(exc).__name__}: {exc}"` with newlines flattened. `scope`
  is the last scope recorded for the host, or `[]` (root) if none.
- An `unknown` barrier without an exception is a barrier record with
  `status: "unknown"`, not a truncated record.

## Determinism, versioning and sensitivity

- **Deterministic.** The plan is a pure function of `WaveReport`: no
  timestamps, host addresses, durations, PIDs, library version or
  locale-dependent text. Record order is `report.records` order; `hosts` is
  first-appearance; env keys are sorted (the request already normalizes them).
  `format_execution_plan` uses `json.dumps(..., indent=indent, sort_keys=True)`
  so equal reports produce byte-identical output. It returns the JSON document
  without a trailing newline, so callers add one with `print()` (as the CLI
  does) or use `sys.stdout.write()`.
- **Versioned.** `schema` carries the version. Within `reemote.plan/v1` fields
  may be added (consumers must ignore unknown keys), but existing fields are
  not renamed, retyped or given new meaning; such a change bumps the schema to
  `v2` and updates `PLAN_SCHEMA`.
- **Sensitivity.** The plan is no more sensitive than the apply log and the
  `-vv` trace. It omits request kwargs/args (which can hold file content or
  credentials), env values, payload bytes, privilege usernames/passwords,
  connection data and fact/action/control outcomes, but it does include
  operation names, reasons (often paths), target command text and host names.
  Treat CI plan artifacts with the same care as run logs. A custom command
  descriptor whose `__str__` embeds sensitive fields leaks them here exactly as
  it already does in `format_log`/`-vv`; the descriptor contract (render the
  loggable form only) is the rule.

::: reemote.plan
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - execution_plan
        - format_execution_plan
