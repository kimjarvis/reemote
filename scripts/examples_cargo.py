# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the cargo example sequence with a manifest and bounded AI repair.

The runner is deterministic: it owns the step order, the retry budgets, the
state file and the escalation decision. ``qoder -p`` is invoked only after a
step fails, with a narrow prompt (command, exit code, truncated logs) and only
the read/edit tools; the runner itself re-runs the step afterwards.

The sequence is seven commands -- provision the cargo wave, run the five cargo
examples, then deprovision::

    uv run python scripts/examples_cargo.py
    uv run python scripts/examples_cargo.py --status
    uv run python scripts/examples_cargo.py --reset

Progress lives in ``scripts/state.json``, keyed by ``run_id`` and ``step_id``
with ``status``, ``attempt``, timestamps, ``input_digest``, ``output_digest``
and the truncated stdout/stderr tails. Re-running resumes from the first step
that has not passed; ``--reset`` discards the manifest and starts a new run.

Guardrails:

* Every repair call is bounded: at most ``max_repairs`` (2) per step and
  ``--max-total-repairs`` (10) across the run. Exhaustion writes an escalation
  bundle under ``scripts/escalation/`` and stops.
* A circuit breaker hashes ``(step_id, error_signature, diff_hash)``; the same
  failure with the same working-tree diff trips it instead of looping.
* The repair call is restricted to the read/edit tools (no shell), and the
  prompt forbids touching tests, schemas, docs or this script.
* ``--no-repair`` runs the steps without ever invoking the agent.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = "scripts/state.json"

#: Repair invocations allowed across one run unless ``--max-total-repairs``
#: overrides it.
MAX_TOTAL_REPAIRS = 10

#: Wall-clock budget for one repair-agent invocation.
REPAIR_TIMEOUT = 600

TAIL_LINES = 80
TAIL_CHARS = 8000

_FALLBACKS = {
    "uv": (Path.home() / ".local/bin/uv",),
    "qoder": (Path.home() / ".qoder/entry/qoder",),
}

_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)(\S+)"
)
_DIAG_RE = re.compile(
    r"(?i)traceback \(most recent call last\)|error|exception|failed|fatal"
    r"|refused|denied"
)


@dataclass(frozen=True)
class Step:
    """One pipeline step: its command, timeout and repair budget."""

    id: str
    cmd: tuple[str, ...]
    timeout: int = 600
    max_repairs: int = 2


def _uv_step(
    step_id: str,
    script: str,
    *extra: str,
    timeout: int = 600,
) -> Step:
    """Build an inventory-driven ``uv run python`` step."""
    return Step(
        id=step_id,
        cmd=(
            "uv",
            "run",
            "python",
            script,
            "--inventory",
            "inventory.json",
            *extra,
        ),
        timeout=timeout,
    )


#: The sequence run in order. Provision may install packages, so it gets the
#: longer timeout; the examples and deprovision share the default.
STEPS: tuple[Step, ...] = (
    _uv_step(
        "provision-cargo",
        "examples/waves/cargo/provision.py",
        "--present",
        "True",
        timeout=900,
    ),
    _uv_step("cargo-cache-clean", "examples/modules/cargo/cargo_cache_clean.py"),
    _uv_step(
        "cargo-cargo-available-version",
        "examples/modules/cargo/cargo_cargo_available_version.py",
    ),
    _uv_step("cargo-cargo-config", "examples/modules/cargo/cargo_cargo_config.py"),
    _uv_step(
        "cargo-cargo-packages",
        "examples/modules/cargo/cargo_cargo_packages.py",
    ),
    _uv_step("cargo-packages", "examples/modules/cargo/cargo_packages.py"),
    _uv_step(
        "deprovision-cargo",
        "examples/waves/cargo/provision.py",
        "--present",
        "False",
        timeout=900,
    ),
)


@dataclass(frozen=True)
class CommandResult:
    """The outcome of one step command or repair invocation."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _resolve(program: str) -> str:
    """Find a program on ``PATH``, else at a known install location."""
    found = shutil.which(program)
    if found:
        return found
    for candidate in _FALLBACKS.get(program, ()):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FileNotFoundError(f"{program} not found on PATH or at a known location")


def _as_text(value: str | bytes | None) -> str:
    """Timeout exceptions may carry bytes even in text mode."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def _redact(text: str) -> str:
    """Mask the value side of common secret assignments."""
    return _SECRET_RE.sub(r"\1\2<redacted>", text)


def _tail(
    text: str,
    lines: int = TAIL_LINES,
    chars: int = TAIL_CHARS,
) -> str:
    """The redacted last ``lines`` lines, capped at ``chars`` characters."""
    out = "\n".join(_redact(text).splitlines()[-lines:])
    if len(out) > chars:
        out = "[truncated]\n" + out[-chars:]
    return out


def _now() -> str:
    """Current UTC time as an ISO-8601 ``Z`` string."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _save(manifest: dict, state_path: Path) -> None:
    """Write the manifest atomically: temp file in the same dir, then rename."""
    manifest["updated_at"] = _now()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(state_path.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2) + "\n")
    os.replace(tmp, state_path)


def _new_manifest() -> dict:
    """A fresh manifest for one run, keyed later by ``agent-step id``."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return {
        "run_id": f"{stamp}-{uuid.uuid4().hex[:8]}",
        "started_at": _now(),
        "updated_at": _now(),
        "repairs_used": 0,
        "seen": [],
        "escalation": None,
        "steps": {},
    }


def _step_entry(manifest: dict, step: Step) -> dict:
    """The manifest entry for ``step``, created with defaults if absent."""
    defaults = {
        "status": "pending",
        "attempt": 0,
        "started_at": None,
        "ended_at": None,
        "command": list(step.cmd),
        "exit_code": None,
        "input_digest": None,
        "output_digest": None,
        "stdout_tail": "",
        "stderr_tail": "",
        "error_signature": None,
        "error_summary": "",
        "repairs": [],
        "escalation": None,
        "escalation_reason": None,
    }
    entry = manifest["steps"].setdefault(step.id, defaults)
    for key, value in defaults.items():
        entry.setdefault(key, value)
    return entry


def execute(step: Step) -> CommandResult:
    """Run one step command in the repository root with its timeout."""
    try:
        argv = [_resolve(step.cmd[0]), *step.cmd[1:]]
    except FileNotFoundError as exc:
        return CommandResult(127, "", str(exc))
    try:
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=step.timeout,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = _as_text(exc.stderr) + f"\nTIMEOUT after {step.timeout}s"
        return CommandResult(
            124,
            _as_text(exc.stdout),
            stderr,
            timed_out=True,
        )
    return CommandResult(proc.returncode, proc.stdout, proc.stderr)


def _error_signature(result: CommandResult) -> tuple[str, str]:
    """Hash a stable failure signature and return it with a short summary.

    Digits are collapsed so timestamps and PIDs do not split a signature; the
    chosen line is the last diagnostic-looking line of the combined output.
    """
    combined = f"{result.stderr}\n{result.stdout}"
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    matches = [line for line in lines if _DIAG_RE.search(line)]
    chosen = matches[-1] if matches else (lines[-1] if lines else "")
    normalized = re.sub(r"\s+", " ", re.sub(r"\d+", "N", chosen)).strip()[:200]
    payload = f"{result.returncode}|{normalized}"
    return hashlib.sha256(payload.encode()).hexdigest()[:16], _redact(chosen)[:300]


def _diff_fingerprint() -> str:
    """Digest of the working-tree diff, including untracked file contents.

    Feeds the circuit breaker so an oscillating repair (the same error coming
    back with the same tree) trips instead of looping.
    """
    status = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    diff = subprocess.run(
        ["git", "diff", "--no-color"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.split(b"\0")
    digest = hashlib.sha256()
    digest.update(status)
    digest.update(diff)
    for rel_bytes in sorted(path for path in untracked if path):
        digest.update(b"\0" + rel_bytes)
        try:
            digest.update((ROOT / rel_bytes.decode()).read_bytes())
        except OSError:
            digest.update(b"missing")
    return digest.hexdigest()


def _repair_prompt(
    step: Step,
    entry: dict,
    result: CommandResult,
    diagnostic: str,
) -> str:
    """The bounded, falsifiable prompt handed to ``qoder -p``."""
    stdout_tail = _tail(result.stdout, lines=60)
    stderr_tail = _tail(result.stderr, lines=120)
    return (
        "You are the bounded repair agent for ONE failing pipeline step. "
        "A deterministic runner owns the pipeline; you only edit code for "
        "this failure, then the runner re-runs the step itself.\n\n"
        f"Step id: {step.id}\n"
        f"Command: {shlex.join(step.cmd)}\n"
        f"Working directory: {ROOT}\n"
        f"Exit code: {result.returncode}\n"
        f"Attempt: {entry['attempt']} "
        f"(repairs already used on this step: {len(entry['repairs'])})\n\n"
        "First error:\n"
        f"{diagnostic or '(no diagnostic line found)'}\n\n"
        "Last stderr lines (redacted, truncated):\n"
        f"{stderr_tail}\n\n"
        "Last stdout lines (redacted, truncated):\n"
        f"{stdout_tail}\n\n"
        "Rules:\n"
        "1. Goal: make the step exit 0 while preserving its output schema "
        "and side-effect contracts.\n"
        "2. Classify first: is the failure transient (network, lock, mirror, "
        "timeout, remote rate limit) or a code/data bug? For transient "
        "failures, edit NOTHING and reply starting with TRANSIENT plus the "
        "recommended retry.\n"
        "3. For code/data bugs, edit only the cargo module, cargo wave and "
        "cargo example files under src/reemote/ and examples/. Never modify "
        "tests/, schemas, pyproject.toml, docs/, or scripts/. Never weaken "
        "assertions, hardcode outputs, delete state, or bypass checks.\n"
        "4. Do not run the step command or any mutating host command; the "
        "runner re-runs the step after you finish.\n"
        "5. Stop condition: if the fix requires changing a protected file, "
        "an external contract, or destructive cleanup, stop without editing "
        "and emit a diagnosis starting with BLOCKED.\n"
        "6. Final reply, at most 5 lines: root cause, files changed, exact "
        "change summary.\n"
    )


def invoke_repair(
    step: Step,
    entry: dict,
    result: CommandResult,
    diagnostic: str,
) -> tuple[int, str]:
    """Invoke ``qoder -p`` with read/edit-only tools; return exit code + reply."""
    prompt = _repair_prompt(step, entry, result, diagnostic)
    try:
        qoder = _resolve("qoder")
    except FileNotFoundError as exc:
        return 127, str(exc)
    argv = [
        qoder,
        "-p",
        prompt,
        "--no-session-persistence",
        "--permission-mode",
        "accept_edits",
        "--allowed-tools",
        "Read",
        "--allowed-tools",
        "Edit",
        "--allowed-tools",
        "Write",
        "--allowed-tools",
        "Grep",
        "--allowed-tools",
        "Glob",
        "--disallowed-tools",
        "Bash",
        "-w",
        str(ROOT),
    ]
    try:
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=REPAIR_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        reply = _tail(_as_text(exc.stdout) + _as_text(exc.stderr), lines=40)
        return 124, f"repair agent timed out after {REPAIR_TIMEOUT}s\n{reply}"
    return proc.returncode, _tail(proc.stdout + proc.stderr, lines=40)


def _write_escalation(
    step: Step,
    entry: dict,
    manifest: dict,
    state_path: Path,
    result: CommandResult | None,
    reason: str,
) -> Path:
    """Write the human-readable escalation bundle for a stopped step."""
    directory = state_path.parent / "escalation"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{manifest['run_id']}-{step.id}.md"
    diff_stat = subprocess.run(
        ["git", "diff", "--stat"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        errors="replace",
    ).stdout.strip()
    stderr_tail = _tail(result.stderr, lines=120) if result else ""
    stdout_tail = _tail(result.stdout, lines=80) if result else ""
    exit_code = None if result is None else result.returncode
    last_reply = entry["repairs"][-1]["agent_reply"] if entry["repairs"] else ""
    lines = [
        f"# Escalation: {step.id}",
        "",
        f"- run_id: {manifest['run_id']}",
        f"- reason: {reason}",
        f"- command: `{shlex.join(step.cmd)}`",
        f"- attempt: {entry['attempt']}",
        f"- exit_code: {exit_code}",
        f"- repairs_used (run): {manifest['repairs_used']}",
        f"- repairs_used (step): {len(entry['repairs'])}",
        f"- manifest: {state_path}",
        "",
        "## First error",
        "",
        "```",
        entry.get("error_summary", ""),
        "```",
        "",
        "## Stderr tail",
        "",
        "```",
        stderr_tail,
        "```",
        "",
        "## Stdout tail",
        "",
        "```",
        stdout_tail,
        "```",
        "",
        "## Last repair agent reply",
        "",
        "```",
        last_reply,
        "```",
        "",
        "## Working tree (git diff --stat)",
        "",
        "```",
        diff_stat or "(no tracked diff)",
        "```",
        "",
        "## Next step",
        "",
        "Fix the root cause, then re-run `uv run python scripts/examples_cargo.py`",
        "to resume from the first unfinished step, or `--reset` for a new run.",
        "",
    ]
    path.write_text("\n".join(lines))
    return path


def _escalate(
    step: Step,
    entry: dict,
    manifest: dict,
    state_path: Path,
    result: CommandResult | None,
    reason: str,
) -> int:
    """Record an escalation bundle and mark the manifest, returning exit 1."""
    entry["status"] = "escalated"
    entry["escalation_reason"] = reason
    path = _write_escalation(step, entry, manifest, state_path, result, reason)
    entry["escalation"] = (
        str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
    )
    manifest["escalation"] = entry["escalation"]
    _save(manifest, state_path)
    print(f"[{step.id}] ESCALATED: {reason}")
    print(f"[{step.id}] bundle: {path}")
    return 1


def _drive_step(
    step: Step,
    entry: dict,
    manifest: dict,
    state_path: Path,
    args: argparse.Namespace,
) -> int:
    """Run one step to a pass, or to an escalation; returns 0 or 1."""
    while True:
        entry["status"] = "running"
        entry["attempt"] += 1
        entry["started_at"] = _now()
        entry["ended_at"] = None
        entry["command"] = list(step.cmd)
        command_text = shlex.join(step.cmd)
        entry["input_digest"] = hashlib.sha256(
            command_text.encode()
        ).hexdigest()
        _save(manifest, state_path)
        print(
            f"[{step.id}] attempt {entry['attempt']}: {command_text}",
            flush=True,
        )

        result = execute(step)
        entry["ended_at"] = _now()
        entry["exit_code"] = result.returncode
        output = f"{result.returncode}\n{result.stdout}\n{result.stderr}"
        entry["output_digest"] = hashlib.sha256(output.encode()).hexdigest()
        entry["stdout_tail"] = _tail(result.stdout)
        entry["stderr_tail"] = _tail(result.stderr)

        if result.returncode == 0:
            entry["status"] = "passed"
            entry["error_signature"] = None
            entry["error_summary"] = ""
            _save(manifest, state_path)
            print(f"[{step.id}] passed (attempt {entry['attempt']})", flush=True)
            return 0

        signature, diagnostic = _error_signature(result)
        entry["status"] = "failed"
        entry["error_signature"] = signature
        entry["error_summary"] = diagnostic
        _save(manifest, state_path)
        print(
            f"[{step.id}] failed exit={result.returncode}: {diagnostic}",
            flush=True,
        )

        seen_key = f"{step.id}|{signature}|{_diff_fingerprint()}"
        if seen_key in manifest["seen"]:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                "circuit breaker: repeated error signature with identical diff",
            )
        manifest["seen"].append(seen_key)
        _save(manifest, state_path)

        if args.no_repair:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                "repairs disabled (--no-repair)",
            )
        if len(entry["repairs"]) >= step.max_repairs:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                f"per-step repair budget exhausted ({step.max_repairs})",
            )
        if manifest["repairs_used"] >= args.max_total_repairs:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                f"run repair budget exhausted ({args.max_total_repairs})",
            )

        print(f"[{step.id}] invoking repair agent", flush=True)
        repair_rc, repair_reply = invoke_repair(step, entry, result, diagnostic)
        manifest["repairs_used"] += 1
        entry["repairs"].append(
            {
                "at": _now(),
                "agent_exit_code": repair_rc,
                "agent_reply": repair_reply,
            }
        )
        _save(manifest, state_path)
        print(f"[{step.id}] repair agent exit={repair_rc}", flush=True)
        if repair_rc != 0:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                f"repair agent exited {repair_rc}",
            )


def run_pipeline(args: argparse.Namespace, state_path: Path) -> int:
    """Drive the steps in order, resuming a manifest that already exists."""
    if state_path.exists():
        manifest = json.loads(state_path.read_text())
        print(f"[run] resuming {manifest['run_id']} from {state_path}")
    else:
        manifest = _new_manifest()
        _save(manifest, state_path)
        print(f"[run] started {manifest['run_id']} at {state_path}")
    for step in STEPS:
        entry = _step_entry(manifest, step)
        if entry["status"] == "passed":
            print(f"[{step.id}] already passed; skipping", flush=True)
            continue
        code = _drive_step(step, entry, manifest, state_path, args)
        if code != 0:
            return code
    print(f"[run] all {len(STEPS)} steps passed.")
    return 0


def show_status(state_path: Path) -> int:
    """Print the manifest's per-step status table and exit code."""
    if not state_path.exists():
        print(f"no manifest at {state_path}")
        return 1
    manifest = json.loads(state_path.read_text())
    print(f"run_id: {manifest['run_id']}")
    print(f"manifest: {state_path}")
    print(f"repairs_used: {manifest['repairs_used']}")
    print(f"escalation: {manifest['escalation'] or '-'}")
    print()
    print(f"{'step':<34} {'status':<10} {'attempt':>7} {'exit':>5}  escalation")
    for step in STEPS:
        entry = manifest["steps"].get(step.id)
        if entry is None:
            print(f"{step.id:<34} {'pending':<10} {0:>7} {'-':>5}  -")
            continue
        exit_code = "-" if entry["exit_code"] is None else str(entry["exit_code"])
        print(
            f"{step.id:<34} {entry['status']:<10} "
            f"{entry['attempt']:>7} {exit_code:>5}  {entry['escalation'] or '-'}"
        )
    return 0


def parser() -> argparse.ArgumentParser:
    """The command-line interface."""
    cli = argparse.ArgumentParser(
        description="Run the cargo examples with a manifest and bounded repair."
    )
    cli.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST,
        metavar="PATH",
        help=f"state manifest (default: {DEFAULT_MANIFEST})",
    )
    cli.add_argument(
        "--reset",
        action="store_true",
        help="discard the manifest and start a new run",
    )
    cli.add_argument(
        "--no-repair",
        action="store_true",
        help="run steps but never invoke the repair agent",
    )
    cli.add_argument(
        "--max-total-repairs",
        type=int,
        default=MAX_TOTAL_REPAIRS,
        metavar="N",
        help=f"repair invocations allowed across the run (default: {MAX_TOTAL_REPAIRS})",
    )
    cli.add_argument(
        "--status",
        action="store_true",
        help="print the manifest summary and exit",
    )
    return cli


def main() -> int:
    args = parser().parse_args()
    state_path = Path(args.manifest)
    if not state_path.is_absolute():
        state_path = ROOT / state_path
    if args.status:
        return show_status(state_path)
    if args.reset and state_path.exists():
        state_path.unlink()
    return run_pipeline(args, state_path)


if __name__ == "__main__":
    sys.exit(main())
