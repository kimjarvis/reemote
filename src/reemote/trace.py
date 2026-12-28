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


TraceEvent = CommandTrace | FactTrace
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
    "CommandTrace",
    "FactTrace",
    "TraceCallback",
    "TraceEvent",
    "emit_command",
    "fact_name",
    "load_fact",
    "notify_command",
    "notify_fact_loaded",
    "trace_events",
)
