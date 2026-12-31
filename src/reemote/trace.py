# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execution trace hooks for commands and fact loads.

The library has no logger and no output of its own; a front end (the
``reemote-cli`` ``-v``/``-vv``/``-vvv`` flags, or any other caller) can
install a trace callback for the duration of a run with :func:`trace_events`
and receive one :class:`CommandTrace` per command the host executes (shell
commands, transfers and waits) and one :class:`FactTrace` per fact load
(nested and directly-read facts included). The callback rides a
:class:`ContextVar`,
so it propagates into the asyncio tasks the drivers fan out with
``asyncio.gather`` without any driver signature changing.

Every ``CommandTrace.command`` is the credential-free rendering of the command
-- for an elevated command it is the ``safe`` string ``_build_privileged_command``
produces, never the execution string that may carry an askpass password -- so
a tracer may print it verbatim.

The wave driver also emits stage progress events around every step, barrier
rendezvous and closed wave: :class:`StepStartTrace` / :class:`StepTrace`,
:class:`BarrierStartTrace` / :class:`BarrierTrace`, :class:`PreviewStopTrace`
and :class:`WaveTrace`. They carry the wave number, scope path, host, display
name/label, outcome flags and elapsed wall-clock seconds, so a front end can
show live progress without the library rendering anything itself.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CommandTrace:
    """One shell command a host executed.

    ``command`` is credential-free; ``stdout``/``stderr`` are the transport's
    text output (empty when the command produced none) and ``exit_status`` is
    the command's exit code (``None`` when the transport did not report one).
    ``tolerated`` marks a non-zero exit the caller explicitly absorbs without
    raising (a ``check=False`` fact read or an opted-in raw-result probe such as
    a MySQL login-tier read before an elevated re-read); front ends may leave
    those probes out of failure-style trace at low verbosity while still
    showing untolerated failures. Exit 127 never sets ``tolerated``.
    """

    host: str
    command: str
    exit_status: int | None
    stdout: str
    stderr: str
    tolerated: bool = False


@dataclass(frozen=True)
class FactTrace:
    """One fact loaded for a host, named ``module.Class`` (e.g. ``cargo.CargoPackages``)."""

    host: str
    fact: str


@dataclass(frozen=True)
class StepStartTrace:
    """A request step started for one host in the wave driver.

    ``scope`` is the request's scope path (empty for root) and ``name`` its
    display name; ``estimated`` marks a step reached downstream of an assumed
    preview barrier.
    """

    host: str
    wave: int
    scope: tuple[str, ...]
    name: str
    estimated: bool = False


@dataclass(frozen=True)
class StepTrace:
    """A request step finished for one host in the wave driver.

    ``changed``/``skipped``/``reason`` mirror the planned operation (dry) or
    log entry (apply) the step produced; ``elapsed`` is the wall-clock seconds
    the step took, and ``estimated`` marks a step reached downstream of an
    assumed preview barrier.
    """

    host: str
    wave: int
    scope: tuple[str, ...]
    name: str
    changed: bool
    skipped: bool
    reason: str
    elapsed: float
    estimated: bool = False


@dataclass(frozen=True)
class BarrierStartTrace:
    """A parked barrier started running for one host in the wave driver.

    ``label`` is the report label (``name`` else a type-derived label) and
    ``estimated`` marks a barrier reached downstream of an assumed preview
    barrier.
    """

    host: str
    wave: int
    scope: tuple[str, ...]
    label: str
    estimated: bool = False


@dataclass(frozen=True)
class BarrierTrace:
    """A barrier finished, or was recorded without running, for one host.

    ``elapsed`` is the wall-clock seconds a run barrier took (``0.0`` for a
    barrier recorded without running). ``unknown`` marks a dry-preview
    barrier that was never run, ``assumed`` a derived or synthesized preview
    outcome, and ``estimated`` a barrier reached downstream of an earlier
    assumption. ``outcome`` is the barrier's raw result (``None`` for an
    unknown barrier).
    """

    host: str
    wave: int
    scope: tuple[str, ...]
    label: str
    elapsed: float
    outcome: Any = None
    unknown: bool = False
    assumed: bool = False
    estimated: bool = False


@dataclass(frozen=True)
class PreviewStopTrace:
    """A full preview stopped one host after an assumed barrier.

    ``reason`` is the flattened ``TypeName: message`` text recorded as the
    host's terminal truncation line.
    """

    host: str
    wave: int
    scope: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class WaveTrace:
    """One wave closed in the wave driver, with the records it appended."""

    wave: int
    records: int


TraceEvent = (
    CommandTrace
    | FactTrace
    | StepStartTrace
    | StepTrace
    | BarrierStartTrace
    | BarrierTrace
    | PreviewStopTrace
    | WaveTrace
)
TraceCallback = Callable[[TraceEvent], None]

_TRACER: ContextVar[TraceCallback | None] = ContextVar(
    "reemote_trace_callback", default=None
)


@contextmanager
def trace_events(callback: TraceCallback) -> Iterator[None]:
    """Install ``callback`` as the trace sink for the duration of the ``with`` block.

    The sink is a ``ContextVar``, so it reaches every coroutine/task created
    inside the block (the drivers' ``asyncio.gather`` fan-outs included) and
    is restored on exit -- including on an exception -- so a failed run never
    leaves a tracer behind. Nested blocks are allowed: the innermost callback
    receives events until it exits.
    """
    token = _TRACER.set(callback)
    try:
        yield
    finally:
        _TRACER.reset(token)


def fact_name(fact_cls: type) -> str:
    """The display name of a fact class: ``<last module part>.<ClassName>``."""
    module = getattr(fact_cls, "__module__", "") or ""
    short = module.rsplit(".", 1)[-1] if module else ""
    name = getattr(fact_cls, "__name__", str(fact_cls))
    return f"{short}.{name}" if short else name


def emit_command(
    host: str,
    command: str,
    *,
    exit_status: int | None,
    stdout: str = "",
    stderr: str = "",
    tolerated: bool = False,
) -> None:
    """Emit a :class:`CommandTrace` from explicit values, if a sink is installed."""
    callback = _TRACER.get()
    if callback is None:
        return
    callback(
        CommandTrace(
            host=host,
            command=command,
            exit_status=exit_status,
            stdout=stdout or "",
            stderr=stderr or "",
            tolerated=tolerated,
        )
    )


def notify_command(
    host: str, command: str, result: Any, *, tolerated: bool = False
) -> None:
    """Emit a :class:`CommandTrace` for an executed command, if a sink is installed."""
    emit_command(
        host,
        command,
        exit_status=getattr(result, "exit_status", None),
        stdout=getattr(result, "stdout", "") or "",
        stderr=getattr(result, "stderr", "") or "",
        tolerated=tolerated,
    )


def notify_fact_loaded(host: str, fact_cls: type) -> None:
    """Emit a :class:`FactTrace` for one loaded fact, if a sink is installed."""
    callback = _TRACER.get()
    if callback is None:
        return
    callback(FactTrace(host=host, fact=fact_name(fact_cls)))


def notify_stage(event: TraceEvent) -> None:
    """Emit a wave-stage trace event, if a sink is installed."""
    callback = _TRACER.get()
    if callback is None:
        return
    callback(event)


async def load_fact(fact_cls: type, host: Any, *args: Any, **kwargs: Any) -> Any:
    """Run ``fact_cls.process(host, ...)`` and emit a :class:`FactTrace` on success.

    Every fact load the library performs -- the per-host ``FactCache``, the
    ``gather_fact`` fan-out, wave fact barriers, wait-command polls, and facts
    or operations that read another fact directly -- goes through this helper,
    so each loaded fact is traced once with the fact actually loaded. A failed
    load raises before any trace is emitted.
    """
    value = await fact_cls.process(host, *args, **kwargs)
    notify_fact_loaded(host.name, fact_cls)
    return value


__all__ = (
    "BarrierStartTrace",
    "BarrierTrace",
    "CommandTrace",
    "FactTrace",
    "PreviewStopTrace",
    "StepStartTrace",
    "StepTrace",
    "TraceCallback",
    "TraceEvent",
    "WaveTrace",
    "emit_command",
    "fact_name",
    "load_fact",
    "notify_command",
    "notify_fact_loaded",
    "notify_stage",
    "trace_events",
)
