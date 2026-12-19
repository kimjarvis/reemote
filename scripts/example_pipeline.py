# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared deterministic pipeline with a manifest and bounded AI repair.

The ``examples.py`` script supplies only its ordered :class:`Step` list; this
module owns the manifest, the retry budgets, the circuit breaker, the
``qoder -p`` repair invocation and escalation.

The runner is deterministic: it owns the step order, the retry budgets, the
state file and the escalation decision. ``qoder -p`` is invoked only after a
step fails, with a narrow prompt (command, exit code, truncated logs) and only
the read/edit tools; the runner itself re-runs the step afterwards.

Guardrails:

* Every repair call is bounded: at most ``max_repairs`` (2) per step and
  ``--max-total-repairs`` (10) across the run. Exhaustion writes an escalation
  bundle under the manifest directory's ``escalation/`` and stops.
* A circuit breaker hashes ``(step_id, error_signature, diff_hash)``; the same
  failure with the same working-tree diff trips it instead of looping.
* The repair call is restricted to the read/edit tools (no shell), and the
  prompt forbids touching tests, schemas, docs or these scripts.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = "scripts/state.json"
DEFAULT_INVENTORY = "inventory.json"

#: Repair invocations allowed across one run unless ``--max-total-repairs``
#: overrides it.
MAX_TOTAL_REPAIRS = 10

#: Wall-clock budget for one repair-agent invocation.
REPAIR_TIMEOUT = 600

TAIL_LINES = 80
TAIL_CHARS = 8000

#: Untracked files larger than this contribute size + mtime to the diff
#: fingerprint instead of being read in full.
MAX_HASHED_FILE_BYTES = 1 << 20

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


@dataclass(frozen=True)
class CommandResult:
    """The outcome of one step command or repair invocation."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    missing_program: bool = False


def uv_step(
    step_id: str,
    script: str,
    inventory: str,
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
            inventory,
            *extra,
        ),
        timeout=timeout,
    )


def _resolve(program: str) -> str:
    """Find a program on ``PATH``, else at a known install location."""
    found = shutil.which(program)
    if found:
        return found
    for candidate in _FALLBACKS.get(program, ()):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FileNotFoundError(f"{program} not found on PATH or at a known location")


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
    tmp = state_path.with_name(f"{state_path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(manifest, indent=2) + "\n")
    os.replace(tmp, state_path)


@contextmanager
def _manifest_lock(state_path: Path) -> Iterator[None]:
    """Hold an exclusive advisory lock beside the manifest for one run."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.with_name(state_path.name + ".lock")
    with lock_path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"[run] waiting for lock on {lock_path}", flush=True)
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _new_manifest() -> dict:
    """A fresh manifest for one run, keyed later by step id."""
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


def _read_manifest(state_path: Path) -> dict | None:
    """Load and normalise the manifest; ``None`` when missing or unreadable."""
    if not state_path.exists():
        return None
    try:
        manifest = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    steps = manifest.get("steps")
    if not isinstance(steps, dict):
        return None
    manifest["steps"] = {
        key: value
        for key, value in steps.items()
        if isinstance(key, str) and isinstance(value, dict)
    }
    manifest.setdefault("run_id", "-")
    manifest.setdefault("escalation", None)
    if not isinstance(manifest.get("seen"), list):
        manifest["seen"] = []
    if not isinstance(manifest.get("repairs_used"), int):
        manifest["repairs_used"] = 0
    return manifest


def manifest_unreadable(state_path: Path) -> bool:
    """Whether a manifest exists on disk but cannot be loaded."""
    return state_path.exists() and _read_manifest(state_path) is None


def _new_entry(step: Step) -> dict:
    """A fresh manifest entry for ``step``."""
    return {
        "status": "pending",
        "attempt": 0,
        "started_at": None,
        "ended_at": None,
        "command": list(step.cmd),
        "inventory_digest": None,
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


def _step_entry(manifest: dict, step: Step) -> dict:
    """The manifest entry for ``step``, created with defaults if absent."""
    defaults = _new_entry(step)
    entry = manifest["steps"].setdefault(step.id, defaults)
    for key, value in defaults.items():
        entry.setdefault(key, value)
    return entry


def _inventory_digest(step: Step) -> str:
    """Digest of the inventory file named by ``--inventory`` in ``step.cmd``."""
    digest = hashlib.sha256()
    cmd = list(step.cmd)
    if "--inventory" in cmd:
        index = cmd.index("--inventory")
        if index + 1 < len(cmd):
            path = Path(cmd[index + 1])
            if not path.is_absolute():
                path = ROOT / path
            try:
                digest.update(path.read_bytes())
            except OSError:
                digest.update(b"missing")
    return digest.hexdigest()


def _run_command(argv: list[str], timeout: int) -> CommandResult:
    """Run ``argv`` in ROOT in its own process group; kill the group on timeout."""
    proc = subprocess.Popen(
        argv,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            proc.wait()
            stdout, stderr = "", ""
        return CommandResult(124, stdout or "", stderr or "", timed_out=True)
    return CommandResult(proc.returncode, stdout or "", stderr or "")


def execute(step: Step) -> CommandResult:
    """Run one step command in the repository root with its timeout."""
    try:
        argv = [_resolve(step.cmd[0]), *step.cmd[1:]]
    except FileNotFoundError as exc:
        return CommandResult(127, "", str(exc), missing_program=True)
    result = _run_command(argv, step.timeout)
    if result.timed_out:
        return CommandResult(
            124,
            result.stdout,
            result.stderr + f"\nTIMEOUT after {step.timeout}s",
            timed_out=True,
        )
    return result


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


def _git_bytes(*args: str) -> bytes | None:
    """Best-effort git stdout; ``None`` when git is missing or fails."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            check=False,
            capture_output=True,
        )
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _file_fingerprint(path: Path) -> str:
    """Content hash of a small file, else its size and mtime."""
    info = path.stat()
    if info.st_size > MAX_HASHED_FILE_BYTES:
        return f"{info.st_size}:{info.st_mtime_ns}"
    file_digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            file_digest.update(chunk)
    return file_digest.hexdigest()


def _diff_fingerprint() -> str:
    """Digest of the working-tree diff, including untracked file contents.

    Feeds the circuit breaker so an oscillating repair (the same error coming
    back with the same tree) trips instead of looping. Git failures degrade
    to a fixed marker rather than aborting the run.
    """
    status = _git_bytes("status", "--porcelain=v1", "-z")
    diff = _git_bytes("diff", "--no-color")
    untracked = _git_bytes("ls-files", "--others", "--exclude-standard", "-z")
    digest = hashlib.sha256()
    digest.update(status if status is not None else b"status-unavailable")
    digest.update(b"\0" + (diff if diff is not None else b"diff-unavailable"))
    if untracked is not None:
        for rel_bytes in sorted(path for path in untracked.split(b"\0") if path):
            digest.update(b"\0" + rel_bytes)
            rel = rel_bytes.decode("utf-8", "surrogateescape")
            try:
                digest.update(_file_fingerprint(ROOT / rel).encode())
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
        "3. For code/data bugs, edit only the module, wave and example files "
        "relevant to this step under src/reemote/ and examples/. Never modify "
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
    result = _run_command(argv, REPAIR_TIMEOUT)
    if result.timed_out:
        reply = _tail(result.stdout + result.stderr, lines=40)
        return 124, f"repair agent timed out after {REPAIR_TIMEOUT}s\n{reply}"
    return result.returncode, _tail(result.stdout + result.stderr, lines=40)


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
        "Fix the root cause, then restart the module from its provisioning step",
        "with `uv run python scripts/examples.py --module <name>` (or",
        "`--module all` to restart every incomplete module), or discard recorded",
        "status with `--reset <name>` or `--reset all`.",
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
        entry["inventory_digest"] = _inventory_digest(step)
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
            previous_escalation = entry.get("escalation")
            entry["escalation"] = None
            entry["escalation_reason"] = None
            if (
                previous_escalation
                and manifest.get("escalation") == previous_escalation
            ):
                manifest["escalation"] = None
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

        if result.missing_program:
            return _escalate(
                step,
                entry,
                manifest,
                state_path,
                result,
                "step program not found (cannot be repaired in code)",
            )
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
        manifest["seen"].append(seen_key)
        _save(manifest, state_path)


def steps_all_passed(state_path: Path, steps: tuple[Step, ...]) -> bool:
    """Whether every step is recorded as passed in the manifest."""
    manifest = _read_manifest(state_path)
    if manifest is None:
        return False
    entries = manifest["steps"]
    for step in steps:
        entry = entries.get(step.id)
        if not isinstance(entry, dict) or entry.get("status") != "passed":
            return False
    return True


def reset_step_status(
    state_path: Path,
    steps: tuple[Step, ...],
    reason: str,
    stale_prefixes: tuple[str, ...] = (),
) -> int:
    """Drop recorded progress and breaker keys for ``steps`` from the manifest.

    Recorded entries whose id starts with ``stale_prefixes`` and is not in
    ``steps`` are obsolete for the same scope and are dropped too. Returns the
    number of step entries removed.
    """
    manifest = _read_manifest(state_path)
    if manifest is None:
        return 0
    step_ids = [step.id for step in steps]
    current = set(step_ids)
    stale_ids = [
        step_id
        for step_id in manifest["steps"]
        if step_id not in current and step_id.startswith(stale_prefixes)
    ]
    removed_ids = [
        step_id
        for step_id in [*step_ids, *stale_ids]
        if step_id in manifest["steps"]
    ]
    removed = [manifest["steps"].pop(step_id) for step_id in removed_ids]
    prefixes = tuple(f"{step_id}|" for step_id in [*step_ids, *stale_ids])
    manifest["seen"] = [
        key for key in manifest.get("seen", [])
        if not key.startswith(prefixes)
    ]
    escalated = {entry.get("escalation") for entry in removed}
    if manifest.get("escalation") in escalated:
        manifest["escalation"] = None
    manifest["repairs_used"] = sum(
        len(entry.get("repairs", []))
        for entry in manifest["steps"].values()
    )
    _save(manifest, state_path)
    if removed:
        print(
            f"[run] reset status for {len(removed)} steps ({reason})",
            flush=True,
        )
    return len(removed)


def run_pipeline(
    args: argparse.Namespace,
    state_path: Path,
    steps: tuple[Step, ...],
    before_step: (
        Callable[[argparse.Namespace, Path, Step], None] | None
    ) = None,
) -> int:
    """Drive the steps in order, resuming a manifest that already exists."""
    manifest = _read_manifest(state_path)
    if manifest is not None:
        print(f"[run] resuming {manifest['run_id']} from {state_path}")
    else:
        if state_path.exists():
            print(
                f"[run] unreadable manifest at {state_path}; starting a new run"
            )
        manifest = _new_manifest()
        _save(manifest, state_path)
        print(f"[run] started {manifest['run_id']} at {state_path}")
    if not steps:
        print("[run] nothing to do; all selected steps already passed.")
        return 0
    for step in steps:
        if before_step is not None:
            before_step(args, state_path, step)
            refreshed = _read_manifest(state_path)
            if refreshed is not None:
                manifest = refreshed
        entry = _step_entry(manifest, step)
        if entry["status"] == "passed":
            print(f"[{step.id}] already passed; skipping", flush=True)
            continue
        code = _drive_step(step, entry, manifest, state_path, args)
        if code != 0:
            return code
    print(f"[run] all {len(steps)} steps passed.")
    return 0


def show_status(state_path: Path, steps: tuple[Step, ...]) -> int:
    """Print the status of ``steps`` and return an exit code."""
    manifest = _read_manifest(state_path)
    if manifest is None and manifest_unreadable(state_path):
        print(f"manifest at {state_path} is unreadable")
        return 1
    if manifest is None:
        print(f"no manifest at {state_path}")
        manifest = {
            "run_id": "-",
            "repairs_used": 0,
            "escalation": None,
            "steps": {},
        }
    entries = manifest["steps"]
    shown_entries = [entries.get(step.id) for step in steps]
    shown_repairs = sum(
        len(entry.get("repairs", []))
        for entry in shown_entries
        if isinstance(entry, dict)
    )
    shown_escalations = sorted(
        entry.get("escalation")
        for entry in shown_entries
        if isinstance(entry, dict) and entry.get("escalation")
    )
    escalation = manifest.get("escalation")
    if escalation not in shown_escalations:
        escalation = shown_escalations[-1] if shown_escalations else None
    print(f"run_id: {manifest.get('run_id', '-')}")
    print(f"manifest: {state_path}")
    print(f"repairs_used: {shown_repairs}")
    print(f"escalation: {escalation or '-'}")
    print()
    step_width = max(34, len("step"), *(len(step.id) for step in steps))
    print(
        f"{'step':<{step_width}} {'status':<10} {'attempt':>7} "
        f"{'exit':>5}  escalation"
    )
    for step, entry in zip(steps, shown_entries, strict=True):
        if not isinstance(entry, dict):
            print(
                f"{step.id:<{step_width}} {'pending':<10} {0:>7} {'-':>5}  -"
            )
            continue
        exit_code = entry.get("exit_code")
        exit_text = "-" if exit_code is None else str(exit_code)
        print(
            f"{step.id:<{step_width}} {entry.get('status', 'pending'):<10} "
            f"{entry.get('attempt', 0):>7} {exit_text:>5}  "
            f"{entry.get('escalation') or '-'}"
        )
    return 0


def build_parser(description: str) -> argparse.ArgumentParser:
    """The command-line interface shared by the suite scripts."""
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST,
        metavar="PATH",
        help=f"state manifest (default: {DEFAULT_MANIFEST})",
    )
    cli.add_argument(
        "--inventory",
        default=DEFAULT_INVENTORY,
        metavar="PATH",
        help=(
            "inventory file passed to every step "
            f"(default: {DEFAULT_INVENTORY})"
        ),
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
        help=(
            "repair invocations allowed across the run "
            f"(default: {MAX_TOTAL_REPAIRS})"
        ),
    )
    return cli


def cli(
    steps_factory: Callable[[argparse.Namespace], tuple[Step, ...]],
    description: str,
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None,
    before_run: (
        Callable[
            [argparse.Namespace, Path, tuple[Step, ...]],
            tuple[Step, ...] | None,
        ]
        | None
    ) = None,
    handle_action: Callable[[argparse.Namespace, Path], int | None] | None = None,
    before_step: (
        Callable[[argparse.Namespace, Path, Step], None] | None
    ) = None,
    validate_args: (
        Callable[[argparse.ArgumentParser, argparse.Namespace], None] | None
    ) = None,
) -> int:
    """Parse arguments, build the suite's steps and run or inspect."""
    parser = build_parser(description)
    if add_arguments is not None:
        add_arguments(parser)
    args = parser.parse_args()
    if validate_args is not None:
        validate_args(parser, args)
    steps = steps_factory(args)
    state_path = Path(args.manifest)
    if not state_path.is_absolute():
        state_path = ROOT / state_path
    if getattr(args, "status", None) is not None:
        return show_status(state_path, steps)
    with _manifest_lock(state_path):
        if handle_action is not None:
            code = handle_action(args, state_path)
            if code is not None:
                return code
        if before_run is not None:
            selected = before_run(args, state_path, steps)
            if selected is not None:
                steps = selected
        return run_pipeline(args, state_path, steps, before_step)
