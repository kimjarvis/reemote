# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Actions: immediate execution, deliberately outside the deploy model.
#
# An action acts on the target servers *now* and hands back what happened. It
# exists for the pragmatic cases the library cannot serve: software on the
# user's servers that reemote knows nothing about, with no fact to read it and
# no operation to manage it (``Shell``), a script file already staged on the
# host that just needs running (``Script``, also reachable as ``server.script``
# from the server namespace), and connectivity itself -- waiting for
# hosts to come back after a reboot, between one deploy and the next
# (``WaitForConnection``).
#
# Actions are conceptually orthogonal to the prepare/apply model, and the split
# is enforced rather than conventional:
#
# - An action CANNOT run inside a deploy. Deploy generators are re-invoked per
#   phase (an action would execute twice), the prepare phase must never send
#   (an action would mutate the host mid-plan), and the determinism guard pairs
#   requests by value (an action has no plan-phase counterpart). ``gather_action``
#   therefore raises ``ActionInDeployError`` the moment it is *called* while a
#   deploy is being prepared or applied -- the check is synchronous, so even the
#   un-awaited call inside a sync deploy generator fails immediately. The flag
#   behind it is a ``ContextVar`` that only the drivers set (``_deploy_phase``
#   wraps ``run_prepare`` and ``run_apply``), keeping phase awareness in the
#   driver layer exactly as the model requires.
# - Users call actions BEFORE, BETWEEN and AFTER deploys. The awaited
#   ``gather_action`` is the barrier: every host's command has completed before
#   the next deploy starts or the next fact is read.
# - Composed deploys never contain an action; composition operates on
#   ``OperationRequest`` sequences, which actions are not.
#
# The shape mirrors fact gathering on purpose: ``Shell.process`` and
# ``WaitForConnection.process`` are single-host coroutines (like a fact's
# ``process``), and ``gather_action`` is the driver-level fan-out (like
# ``gather_fact``) returning a ``{host.name: value}`` mapping -- a ``Result``
# per host for ``Shell``, ``None`` for ``WaitForConnection`` (the key's presence
# is the success signal) -- gathered concurrently with ``asyncio.gather`` in
# input order. The fan-out also selects hosts: its ``tags`` keyword
# filters the inventory's static classifiers before anything runs, so an action
# can target a subset of the inventory exactly as a deploy branches on them.
#
# ``Result`` is a tiny library-owned ``TypedDict`` -- ``exit_status``, ``stdout``,
# ``stderr`` -- copied from the transport's own completion record. No asyncssh
# type reaches the public API, and the test framework can produce a ``Result``
# without importing asyncssh. The bespoke command's own exit status travels back
# in the result (even 127): the caller decides what a failure means. Library-level
# failures still RAISE: ``HostConnectionError`` for an unreachable host,
# ``PrivilegeError`` for doas's/sudo's/su's own authentication rejection, and
# ``ConnectionTimeoutError`` when ``WaitForConnection`` exhausts its timeout --
# each aggregated across hosts exactly as ``gather_fact`` and ``run_apply``
# aggregate them.
#
# Privilege escalation is honoured with plain ``doas``/``sudo``/``su`` bools -- the
# execution-layer spelling, not the plan layer's ``Privilege`` tri-state -- and
# the run-as users and passwords come from the inventory's ``privilege`` section,
# never from the call.
#
# Connection lifecycle: outside a deploy, each ``gather_action`` call re-connects.
# The fan-out closes every host's connection when it finishes (removing any
# askpass helpers), so the next call -- action or fact -- opens a fresh one.
# This keeps actions self-contained and leaves no long-lived state behind for
# future action kinds to inherit. ``WaitForConnection`` relies on it twice: it
# discards any cached connection up front (a pre-reboot one is stale), and the
# fan-out's teardown means the next deploy re-connects to the freshly booted
# hosts rather than inheriting the wait's sockets.

import asyncio
import shlex
from collections.abc import Coroutine, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any, TypedDict

from .hosts import Host, HostConnectionError, PrivilegeError

# Set only by the drivers (via ``_deploy_guard``) while a deploy is being
# prepared or applied. A ContextVar so the flag propagates into the per-host
# tasks ``asyncio.gather`` spawns, and resets cleanly even when a phase raises.
_deploy_active: ContextVar[bool] = ContextVar("reemote_deploy_active", default=False)


@contextmanager
def _deploy_guard() -> Iterator[None]:
    """Mark the enclosed execution as inside a deploy (drivers only).

    The one toggle behind ``ActionInDeployError``: ``_deploy_phase`` holds it
    for a whole legacy phase, and the wave driver's ``_stage_pull`` holds it
    around a single generator pull (design doc section 5.3). Both drive paths
    share this one context manager so the guard cannot drift between them.
    """
    token = _deploy_active.set(True)
    try:
        yield
    finally:
        _deploy_active.reset(token)


def _deploy_phase(func):
    """Wrap a driver coroutine so the in-deploy guard holds for its duration.

    Applied by ``drivers`` to ``run_prepare`` and ``run_apply`` -- the two
    places deploy generators are invoked or advanced. The mechanism lives
    here beside the check it feeds, but only the drivers toggle it, so facts,
    operations and actions themselves stay phase-unaware.
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        with _deploy_guard():
            return await func(*args, **kwargs)

    return wrapper


class ActionInDeployError(RuntimeError):
    """Raised when an action is called while a deploy is running.

    Actions execute immediately and cannot be replayed, so they have no place
    in a deploy generator: prepare must never send, a deploy generator runs
    once per phase, and the determinism guard pairs requests by value. The
    error is raised synchronously at the
    [`gather_action`][reemote.actions.gather_action] call site -- before any
    coroutine is created -- so the misuse is reported where it happens, not
    silently swallowed as a never-awaited coroutine.

    Note: Implementation details
        The flag behind the check is the ``_deploy_active`` ``ContextVar``,
        set only by the drivers: ``_deploy_phase`` wraps ``run_prepare`` and
        ``run_apply``, and the wave driver's ``_stage_pull`` wraps each single
        generator pull through the shared ``_deploy_guard`` context manager,
        so the guard cannot drift between the two drive paths.
    """


class ConnectionTimeoutError(RuntimeError):
    """Raised when [`WaitForConnection`][reemote.actions.WaitForConnection]
    exhausts its timeout on a host.

    Fatal by design: the wait exists to guarantee every selected host is
    reachable before the next deploy starts, so a host that never came back
    must abort the script rather than let the deploy proceed against a dead
    machine. The message names the affected host(s) and the timeout that
    elapsed; the last per-host connection failure is preserved as ``__cause__``
    (and per host in ``failures``) for diagnosis.

    Because hosts are waited for concurrently, several may time out at once:
    [`gather_action`][reemote.actions.gather_action] merges the per-host errors
    into one aggregate, the same treatment ``run_prepare`` gives
    ``HostConnectionError``. ``failures`` is a tuple of
    ``(host_name, timeout_seconds, cause)`` triples; ``host_names`` returns
    just the timed-out host names.

    Note: Implementation details
        ``aggregate`` flattens every collected error's ``failures`` into one
        instance and sets ``__cause__`` to the first non-``None`` underlying
        connection error. ``failures``, ``host_names`` and ``aggregate`` are
        hidden from the rendered page by its member filters; their contract is
        described here instead.
    """

    def __init__(
        self, failures: Iterable[tuple[str, float, BaseException | None]]
    ) -> None:
        self.failures: tuple[tuple[str, float, BaseException | None], ...] = tuple(
            failures
        )
        hosts = ", ".join(name for name, _, _ in self.failures)
        label = "host" if len(self.failures) == 1 else "hosts"
        timeout = self.failures[0][1] if self.failures else 0.0
        super().__init__(
            f"timed out after {timeout:g}s waiting for a connection on "
            f"{len(self.failures)} {label}: {hosts}"
        )

    @property
    def host_names(self) -> tuple[str, ...]:
        """Names of the hosts that never became reachable within the timeout."""
        return tuple(name for name, _, _ in self.failures)

    @classmethod
    def aggregate(
        cls, errors: Iterable["ConnectionTimeoutError"]
    ) -> "ConnectionTimeoutError":
        """Merge several per-host errors into one naming every timed-out host."""
        collected = list(errors)
        failures = [failure for error in collected for failure in error.failures]
        merged = cls(failures)
        # Keep the first underlying connection error reachable for diagnosis.
        for _, _, cause in failures:
            if cause is not None:
                merged.__cause__ = cause
                break
        return merged


class Result(TypedDict):
    """``Result`` (``TypedDict``) outcome fields.

    Attributes:
        exit_status (int | None): The command's own exit code (``None`` when
            the transport reports none). Success is ``exit_status == 0``; a
            non-zero exit -- including 127, command not found -- is data here,
            not an exception.
        stdout (str): Captured standard output as text (bytes are decoded
            UTF-8, with replacement characters on invalid byte sequences).
        stderr (str): Captured standard error as text (bytes are decoded
            UTF-8, with replacement characters on invalid byte sequences).

    Note: Implementation details
        A library-owned ``TypedDict`` copy of the transport's completion
        record (asyncssh's ``SSHCompletedProcess``): no asyncssh type leaks
        into the public API, and the test framework can produce a ``Result``
        without importing asyncssh. Fields are read by key
        (``result["exit_status"]``, ``result["stdout"]``,
        ``result["stderr"]``), and the value is an ordinary dict that compares
        by value and serializes with ``json.dumps``. Its fields mirror
        ``reemote.modules.core.core.ShellResponse`` exactly, so a fact outcome
        and an action outcome compare equal when their fields match; the two
        types stay separate so a fact result never imports the actions
        namespace.
    """

    # A library-owned ``TypedDict`` copy of the transport's completion record
    # (asyncssh's ``SSHCompletedProcess``): no asyncssh type leaks into the
    # public API, and the test framework can produce a ``Result`` without
    # importing asyncssh. The caller knows what their bespoke command's
    # failure means, so the outcome travels back whole instead of raising.

    exit_status: int | None
    stdout: str
    stderr: str


def _as_text(value: Any) -> str:
    """Normalize a transport output field to text (bytes decode UTF-8)."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _env_prefix(
    env: Mapping[str, str] | Iterable[tuple[str, str]] | None,
) -> str:
    """Render a shell-quoted ``env K=V ...`` prefix, or ``""`` when unset.

    Each key and value is shell-quoted individually so spaces, quotes and
    metacharacters are safe. An empty or ``None`` mapping yields no prefix,
    leaving the command unchanged. Besides a mapping this accepts a sequence of
    ``(key, value)`` pairs, which is the normalized form an
    ``OperationRequest.env`` stores -- so the deploy path (``command_shell``)
    and the action path (``Shell``/``Script``) render an environment through
    one helper and cannot drift apart on quoting.
    """
    if not env:
        return ""
    items = env.items() if isinstance(env, Mapping) else env
    assignments = " ".join(
        f"{shlex.quote(key)}={shlex.quote(value)}" for key, value in items
    )
    return f"env {assignments} "


class Shell:
    """Run an arbitrary shell command on a host and return its ``Result``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `command` | `str` | The shell command text, sent verbatim -- nothing is interpreted or escaped. | <em>required</em> |
    | `env` | <code>Mapping[str, str] &#124; None</code> | Environment variables to set for the command, rendered as a shell-quoted `env K=V ...` prefix directly before the command. Each key and value is quoted individually. `None` or an empty mapping leaves the command unchanged. | `None` |
    | `sudo` | `bool` | Elevate with `sudo`, using the run-as user and password from the host's inventory `privilege` section. | `False` |
    | `su` | `bool` | Elevate with `su`, using the run-as user and password from the host's inventory `privilege` section. | `False` |
    | `doas` | `bool` | Elevate with `doas` (passwordless `doas -n`). The escalations combine in the fixed order `doas` then `sudo` then `su`. | `False` |

    An action: it acts on the host immediately, outside the deploy model, and
    is driven by [`gather_action`][reemote.actions.gather_action], which runs
    it on the selected hosts concurrently and maps each host name to its
    ``Result``. The command is sent verbatim -- nothing is interpreted or
    escaped beyond the optional ``env`` prefix -- and the outcome travels back
    whole: a non-zero exit status, including 127 (command not found), is data
    in the ``Result``, never an exception. The caller, not the library,
    decides what the command's failure means. Library-level failures still
    raise (see ``Raises`` below). The run-as users and passwords for
    ``doas``/``sudo``/``su`` come from the host's inventory ``privilege``
    section, never from the call, and a rejected credential raises
    ``PrivilegeError`` rather than travelling back as an exit status.

    **Commands:**

    ```bash
    [env K=V ... ]<command>
    ```

    With ``doas``, ``sudo`` and/or ``su`` the command is wrapped in the
    escalation in the fixed order ``doas`` then ``sudo`` then ``su``; a
    password is supplied through an askpass helper and never reaches the
    returned ``Result`` or a log.

    **Returns:**

    ::: reemote.actions.Result
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When sudo's, su's or doas's own authentication is rejected -- a wrong or missing password, a denied doas rule, or a forbidden run-as user.

    Examples:
        Examples can be found in ``examples/core/actions/action_shell.py`` and
        ``examples/core/actions/action_shell_sudo.py``.

    Note: Implementation details
        ``process`` mirrors a fact's single-host signature so
        [`gather_action`][reemote.actions.gather_action] can fan it out
        identically, but unlike a fact it interprets nothing: the command text
        is sent verbatim and the outcome comes back whole. It rides the
        raw-result transport seams (``run_shell_result`` /
        ``run_shell_privileged_result``), so no exit status is interpreted on
        the way out; library-level connection and privilege failures still
        raise.

        ``env`` renders a shell-quoted ``env K=V ...`` prefix through the
        shared ``_env_prefix`` helper -- the same helper the deploy path
        (``command_shell``) renders an environment through -- so the action
        path and the deploy path cannot drift apart on quoting. ``doas``,
        ``sudo`` and ``su`` ask for elevation with the host's inventory
        privilege data (run-as users, passwords via askpass helpers, fixed
        ``doas`` then ``sudo`` then ``su`` order, doas passwordless); a
        rejected credential raises ``PrivilegeError`` rather than travelling
        back as an exit status.

        ``preview_result`` is the synchronous, pure, host-free hook
        ``run_waves`` calls when a ``preview_barriers=True`` dry preview
        crosses an ``act(Shell, ...)`` barrier: it returns
        ``Result(exit_status=0, stdout="", stderr="")`` and never calls
        ``process``.
    """

    # The parameters are documented as a ``**Parameters:**`` table rather than
    # ``Args``: they are ``process``'s keywords (forwarded by
    # ``gather_action``), not constructor arguments, and griffe cross-checks
    # an ``Args`` section against the class signature -- which has none.
    # The first action kind. ``process`` mirrors a fact's single-host signature
    # so ``gather_action`` can fan it out identically, but unlike a fact it
    # interprets nothing: the command text is sent verbatim and the outcome
    # comes back whole. ``env`` renders a shell-quoted ``env K=V ...`` prefix
    # so environment variables can be set for the command without inlining
    # them into the command string. ``doas``/``sudo``/``su`` ask for elevation
    # with the host's inventory privilege data (run-as users, passwords via
    # askpass helpers, fixed ``doas`` then ``sudo`` then ``su`` order); a
    # rejected credential raises ``PrivilegeError`` rather than travelling back
    # as an exit status.

    @classmethod
    async def process(
        cls,
        host: Host,
        *,
        command: str,
        env: Mapping[str, str] | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Result:
        """Execute ``command`` on ``host`` and capture its outcome.

        Rides the raw-result transport seams (``run_shell_result`` /
        ``run_shell_privileged_result``), so no exit status is interpreted on
        the way out. Connection and privilege failures still raise.
        """
        full_command = f"{_env_prefix(env)}{command}"
        if sudo or su or doas:
            raw = await host.run_shell_privileged_result(
                full_command, sudo=sudo, su=su, doas=doas
            )
        else:
            raw = await host.run_shell_result(full_command)
        return Result(
            exit_status=raw.exit_status,
            stdout=_as_text(raw.stdout),
            stderr=_as_text(raw.stderr),
        )

    @classmethod
    def preview_result(
        cls,
        *,
        command: str,
        env: Mapping[str, str] | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Result:
        """Return the stand-in ``Result`` a full preview assumes for this command.

        A synchronous, pure, host-free hook called by ``run_waves`` when a
        ``preview_barriers=True`` dry preview crosses an ``act(Shell, ...)``
        barrier. Nothing connects to a host, no command is sent, and
        ``process`` is never called. The signature mirrors ``process`` without
        ``host`` so a barrier's arguments are accepted verbatim and ignored.

        Returns:
            ``Result(exit_status=0, stdout="", stderr="")`` -- an assumed
            success with empty output. The preview takes the exit-0 branch and
            marks every downstream step and barrier ``estimated``. At ``-v``
            (``show_outcomes=True``), custom ``control`` ``preview=`` values
            and custom action stand-ins render as ``assumed <repr> (not run)``
            (``assumed exit <code> (not run)`` when ``exit_status`` is present),
            so choose non-secret stand-in values.
        """
        return Result(exit_status=0, stdout="", stderr="")


class Script:
    """Run an existing script file on a host and return its ``Result``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the script file on the host, used as given -- an absolute path is recommended, since a bare name would be looked up in `PATH` when the file is executed directly. | <em>required</em> |
    | `args` | `Iterable[str]` | Arguments passed to the script, each shell-quoted individually. A single string is rejected -- pass a sequence of arguments, not one joined string. | `()` |
    | `interpreter` | <code>str &#124; None</code> | Explicit interpreter command, e.g. `"bash"` or `"python3 -u"` (split into words, each shell-quoted), run as `<interpreter> <path> <args>` regardless of the file's executable bit. `None` chooses per file: an executable file runs directly (the kernel honours its shebang), a non-executable file runs through `sh`. | `None` |
    | `env` | <code>Mapping[str, str] &#124; None</code> | Environment variables to set for the script, rendered as a shell-quoted `env K=V ...` prefix on the `sh -c` carrier. Each key and value is quoted individually. `None` or an empty mapping leaves the command unchanged. | `None` |
    | `sudo` | `bool` | Elevate with `sudo`, using the run-as user and password from the host's inventory `privilege` section. | `False` |
    | `su` | `bool` | Elevate with `su`, using the run-as user and password from the host's inventory `privilege` section. | `False` |
    | `doas` | `bool` | Elevate with `doas` (passwordless `doas -n`). The escalations combine in the fixed order `doas` then `sudo` then `su`. | `False` |

    The file must already be on the host -- ``Script`` never transfers it;
    stage it with ``files.put`` in a deploy first. A missing file is an error
    ``Result``, not an exception: the wrapper exits 127 with a
    ``server.script: no such file: <path>`` message on stderr, read from the
    ``Result`` like any other non-zero exit. Also reachable as
    ``server.script`` -- an alias in the ``server`` namespace for this same
    action class. An action: it acts on the host immediately, outside the
    deploy model, and is driven by
    [`gather_action`][reemote.actions.gather_action].

    How the file is executed depends on its executable bit, tested per run:
    an executable file runs directly, so the kernel honours its shebang; a
    non-executable file runs through ``sh``, which needs only read
    permission; an explicit ``interpreter`` overrides both branches and runs
    ``<interpreter> <path> <args>`` whatever the bit says. Each argument in
    ``args`` is shell-quoted individually, and the ``env`` prefix lands on the
    ``sh -c`` carrier so the variables reach the script's process. Elevation
    works exactly as for [`Shell`][reemote.actions.Shell].

    **Commands:**

    ```bash
    [env K=V ... ]sh -c 'if [ ! -f <path> ]; then echo "server.script: no such file: <path>" >&2; exit 127; fi; if [ -x <path> ]; then <path> <args>; else sh <path> <args>; fi'
    ```

    With an explicit ``interpreter`` the ``-x`` branch is replaced by
    ``<interpreter> <path> <args>``.

    **Returns:**

    ::: reemote.actions.Result
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When sudo's, su's or doas's own authentication is rejected.
        TypeError: When ``args`` is a single string rather than an iterable of strings.
        ValueError: When ``interpreter`` is given but empty.

    Examples:
        Examples can be found in ``examples/core/actions/action_script.py``.

    Note: Implementation details
        The existence check, the executable-bit branch and the invocation are
        one compound shell wrapper so a single round-trip decides everything.
        The wrapper always rides an explicit ``sh -c``: sudo and doas exec
        their command directly rather than through a shell, so a bare
        ``sudo if ...`` would fail -- the ``sh -c`` carrier keeps the rendering
        identical unprivileged and under any escalation. ``env`` renders a
        shell-quoted ``env K=V ...`` prefix on the carrier so environment
        variables reach the script. Execution itself delegates to
        ``Shell.process``, so the raw-result seams, privilege handling and the
        ``Result`` copy are shared, never duplicated.

        The path, each argument and each interpreter word are quoted with
        ``shlex.quote``; ``interpreter`` is split with ``shlex.split`` and an
        empty result raises ``ValueError``. The missing-file message is quoted
        into the wrapper and written to stderr before ``exit 127``.
        ``preview_result`` is the synchronous, pure, host-free hook
        ``run_waves`` calls when a ``preview_barriers=True`` dry preview
        crosses an ``act(Script, ...)`` barrier: it returns
        ``Result(exit_status=0, stdout="", stderr="")`` and never calls
        ``process``.
    """

    # The ``server.script`` action: no transfer, no plan-phase counterpart,
    # the outcome travels back whole. The existence check, the executable-bit
    # branch and the invocation are ONE compound shell wrapper so a single
    # round-trip decides everything,
    # and the wrapper always rides an explicit ``sh -c``: sudo and doas exec
    # their command directly rather than through a shell, so a bare ``sudo if
    # ...`` would fail -- the ``sh -c`` carrier keeps the rendering identical
    # unprivileged and under any escalation. ``env`` renders a shell-quoted
    # ``env K=V ...`` prefix on the carrier so environment variables reach the
    # script. Execution itself delegates to ``Shell.process``, so the
    # raw-result seams, privilege handling and the ``Result`` copy are shared,
    # never duplicated.

    @classmethod
    async def process(
        cls,
        host: Host,
        *,
        path: str,
        args: Iterable[str] = (),
        interpreter: str | None = None,
        env: Mapping[str, str] | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Result:
        """Execute the script at ``path`` on ``host`` and capture its outcome.

        Raises:
            TypeError: If ``args`` is a single string rather than an iterable
                of strings.
            ValueError: If ``interpreter`` is given but empty. A missing
                script file is NOT an exception -- it comes back as a
                ``Result`` with ``exit_status`` 127.
        """
        if isinstance(args, str):
            raise TypeError("args must be an iterable of strings, not one string")
        quoted_path = shlex.quote(path)
        arg_text = "".join(f" {shlex.quote(arg)}" for arg in args)
        if interpreter is not None:
            words = shlex.split(interpreter)
            if not words:
                raise ValueError("interpreter must be a non-empty command")
            invocation = (
                " ".join(shlex.quote(word) for word in words)
                + f" {quoted_path}{arg_text}"
            )
        else:
            # Executable: run it directly so its shebang picks the
            # interpreter; otherwise fall back to sh, which needs no
            # executable bit (only read permission).
            invocation = (
                f"if [ -x {quoted_path} ]; then {quoted_path}{arg_text}; "
                f"else sh {quoted_path}{arg_text}; fi"
            )
        missing = shlex.quote(f"server.script: no such file: {path}")
        wrapper = (
            f"if [ ! -f {quoted_path} ]; then echo {missing} >&2; exit 127; fi; "
            f"{invocation}"
        )
        command = f"sh -c {shlex.quote(wrapper)}"
        return await Shell.process(
            host, command=command, env=env, sudo=sudo, su=su, doas=doas
        )

    @classmethod
    def preview_result(
        cls,
        *,
        path: str,
        args: Iterable[str] = (),
        interpreter: str | None = None,
        env: Mapping[str, str] | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Result:
        """Return the stand-in ``Result`` a full preview assumes for this script.

        A synchronous, pure, host-free hook called by ``run_waves`` when a
        ``preview_barriers=True`` dry preview crosses an ``act(Script, ...)``
        barrier. Nothing connects to a host, the script file is not inspected
        or executed, and ``process`` is never called. The signature mirrors
        ``process`` without ``host`` so a barrier's arguments are accepted
        verbatim and ignored.

        Returns:
            ``Result(exit_status=0, stdout="", stderr="")`` -- an assumed
            success with empty output. The preview takes the exit-0 branch and
            marks every downstream step and barrier ``estimated``. At ``-v``
            (``show_outcomes=True``), custom ``control`` ``preview=`` values
            and custom action stand-ins render as ``assumed <repr> (not run)``
            (``assumed exit <code> (not run)`` when ``exit_status`` is present),
            so choose non-secret stand-in values.
        """
        return Result(exit_status=0, stdout="", stderr="")


class WaitForConnection:
    """Wait until a host accepts an SSH connection again, or time out fatally.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `timeout` | `float` | Overall wait budget in seconds (must be positive). Each host gets its own budget, started when its wait begins; exhausting it raises the fatal `ConnectionTimeoutError`. | `300.0` |
    | `retry` | `float` | Pause in seconds between failed attempts (must be positive). The final pause is clamped so the wait never sleeps past its deadline. | `5.0` |

    The reboot companion to [`Shell`][reemote.actions.Shell]: after a deploy
    configures hosts and a ``Shell`` action reboots them, it waits for every
    selected host to accept an SSH connection again before the next deploy
    starts. An action, driven by
    [`gather_action`][reemote.actions.gather_action]: the hosts are waited for
    concurrently and the awaited gather is the barrier -- it returns only once
    every selected host has connected.

    Each attempt is a full ``Host.connect`` -- the SSH handshake and
    authentication, not a bare TCP probe -- and is bounded by the time
    remaining, so a hanging handshake cannot outlive the timeout. Any cached
    connection is discarded first: a pre-reboot one is stale, and ``connect``
    would hand it back without touching the network. A host that never comes
    back raises the fatal ``ConnectionTimeoutError``; across hosts the per-host
    errors merge into one aggregate naming every timed-out host, with the last
    connection failure chained as its cause.

    **Commands:**

    ```bash
    # none -- each attempt is a full SSH connection (Host.connect), no command runs
    ```

    **Returns:**

    ``None`` -- the host's key in the mapping
    [`gather_action`][reemote.actions.gather_action] resolves to is the success
    signal; no command is run.

    Raises:
        ConnectionTimeoutError: When no attempt succeeded within the timeout; the last connection failure is chained as its cause.
        ValueError: When ``timeout`` or ``retry`` is not positive.

    Examples:
        Examples can be found in ``examples/core/actions/action_wait_for_connection.py``.

    Note: Implementation details
        ``process`` mirrors a fact's single-host signature so
        [`gather_action`][reemote.actions.gather_action] fans it out
        identically. Before polling it awaits ``host.aclose()`` when the host
        exposes one, discarding the cached pre-reboot connection (``connect``
        would otherwise hand it back without touching the network). The
        deadline is measured with the event loop clock and each attempt runs
        inside ``asyncio.timeout(remaining)`` so a hanging handshake cannot
        outlive the overall timeout; ``HostConnectionError`` and
        ``TimeoutError`` are retried after ``min(retry, remaining)`` seconds
        until no time remains, when it raises
        ``ConnectionTimeoutError([(host.name, timeout, last_error)])`` chained
        from the last error for ``_aggregate_action_errors`` to merge across
        hosts. ``preview_result`` returns ``None`` -- the same value a
        successful ``process`` returns -- for an
        ``act(WaitForConnection, ...)`` barrier in a ``preview_barriers=True``
        dry preview.
    """

    # The reboot companion to ``Shell``: after a deploy configures hosts and a
    # ``Shell`` action reboots them, this action waits for every selected host
    # to become reachable before the next deploy starts. ``process`` mirrors a
    # fact's single-host signature so ``gather_action`` fans it out identically;
    # all hosts are waited for concurrently, and the awaited gather is the
    # barrier -- it returns only once every host has connected.
    #
    # Each attempt rides ``Host.connect`` (the full SSH handshake and
    # authentication, not a bare TCP probe). Any cached connection is discarded
    # first: a pre-reboot one is stale, and ``connect`` would hand it back
    # without touching the network. A failed attempt -- ``HostConnectionError``
    # or an attempt that outlives the remaining timeout -- is retried after
    # ``retry`` seconds until the per-host ``timeout`` (seconds, measured from
    # the start of the wait) is exhausted; each attempt is itself bounded by the
    # time remaining, so a hanging handshake cannot outlive the timeout. On
    # exhaustion a fatal ``ConnectionTimeoutError`` is raised, aggregated across
    # hosts by ``gather_action``. Success returns ``None`` -- the host's key in
    # the gathered mapping is the success signal; no command is run.

    @classmethod
    async def process(
        cls,
        host: Host,
        *,
        timeout: float = 300.0,
        retry: float = 5.0,
    ) -> None:
        """Poll ``host.connect`` until it succeeds or ``timeout`` seconds elapse.

        Args:
            host (Host): The host to wait for.
            timeout (float): Overall wait budget in seconds (must be positive).
                Each host gets its own budget, started when its wait begins.
            retry (float): Pause in seconds between failed attempts (must be
                positive). The final pause is clamped so the wait never sleeps
                past its deadline.

        Raises:
            ValueError: If ``timeout`` or ``retry`` is not positive.
            ConnectionTimeoutError: If no attempt succeeded within the
                timeout; the last connection failure is chained as its cause.
        """
        if timeout <= 0:
            raise ValueError("timeout must be a positive number of seconds")
        if retry <= 0:
            raise ValueError("retry must be a positive number of seconds")
        # Discard any cached connection before polling: after a reboot it is
        # stale, and Host.connect would return it without touching the network.
        aclose = getattr(host, "aclose", None)
        if aclose is not None:
            await aclose()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        last_error: BaseException | None = None
        while True:
            remaining = deadline - loop.time()
            try:
                # Bound the attempt itself so a hanging handshake cannot
                # outlive the overall timeout.
                async with asyncio.timeout(remaining):
                    await host.connect()
                return
            except (HostConnectionError, TimeoutError) as exc:
                last_error = exc
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ConnectionTimeoutError(
                    [(host.name, timeout, last_error)]
                ) from last_error
            await asyncio.sleep(min(retry, remaining))

    @classmethod
    def preview_result(
        cls,
        *,
        timeout: float = 300.0,
        retry: float = 5.0,
    ) -> None:
        """Return the stand-in outcome a full preview assumes for this wait.

        A synchronous, pure, host-free hook called by ``run_waves`` when a
        ``preview_barriers=True`` dry preview crosses an
        ``act(WaitForConnection, ...)`` barrier. Nothing connects to a host and
        ``process`` is never called. The signature mirrors ``process`` without
        ``host`` so a barrier's arguments are accepted verbatim and ignored.

        Returns:
            ``None`` -- the same value a successful ``process`` returns, so
            the preview assumes the host came back reachable. At ``-v``
            (``show_outcomes=True``), custom ``control`` ``preview=`` values
            and custom action stand-ins render as ``assumed <repr> (not run)``
            (``assumed exit <code> (not run)`` when ``exit_status`` is present),
            so choose non-secret stand-in values.
        """
        return


def _select_hosts(
    hosts: Iterable[Host], tags: Iterable[str] | None
) -> list[Host]:
    """Filter hosts by the inventory's static ``tags`` classifier.

    ``tags`` selects hosts carrying EVERY listed tag; ``None`` means "no filter".
    An empty selection is legal: the fan-out then runs nothing and returns an
    empty mapping.
    """
    required = frozenset(tags) if tags is not None else frozenset()
    return [host for host in hosts if required.issubset(host.tags)]


def gather_action(
    hosts: Iterable[Host],
    action_cls: type,
    *args: Any,
    tags: Iterable[str] | None = None,
    **kwargs: Any,
) -> Coroutine[Any, Any, dict[str, Any]]:
    """Run one action across the selected hosts concurrently; await the dict.

    The action counterpart of ``gather_fact``: ``action_cls.process`` runs for
    every selected host at once via ``asyncio.gather``, and the coroutine this
    call returns resolves to a mapping of ``host.name`` to that host's outcome
    in input order -- a ``Result`` per host for
    [`Shell`][reemote.actions.Shell] and [`Script`][reemote.actions.Script],
    ``None`` for [`WaitForConnection`][reemote.actions.WaitForConnection] (the
    key's presence is the success signal). The gather join is the barrier:
    every host's action has completed before the caller's next deploy or fact
    read begins.

    Users call actions **before, between and after deploys -- never inside
    one**. Every ``gather_action`` call re-connects: the fan-out closes every
    host's connection when it finishes, so the next call -- action or fact --
    opens a fresh one.

    Args:
        hosts (Iterable[Host]): Hosts to run the action on; only those
            selected by ``tags`` run.
        action_cls (type): The action class exposing an
            ``async def process(host, ...)`` classmethod -- ``Shell``,
            ``Script`` (also ``server.script``) or ``WaitForConnection``, or a
            custom action class.
        *args: Positional arguments forwarded verbatim to
            ``action_cls.process``.
        tags (Iterable[str] | None, optional): Keep hosts carrying EVERY
            listed tag, from the inventory's static classifier. ``None`` means
            no filter; an empty selection runs nothing and returns an empty
            mapping. The filter is consumed here, never forwarded to
            ``process``. Defaults to None.
        **kwargs: Keyword arguments forwarded verbatim to
            ``action_cls.process`` (``command=``, ``env=``, ``sudo=``,
            ``su=``, ``doas=`` for ``Shell``; ``path=``, ``args=``,
            ``interpreter=``, ``env=``, ``sudo=``, ``su=``, ``doas=`` for
            ``Script``; ``timeout=``, ``retry=`` for ``WaitForConnection``).

    **Returns:**

    A coroutine that resolves to a ``dict[str, Any]`` mapping each selected
    host's name to that host's outcome, in input order.

    Raises:
        ActionInDeployError: When called while a deploy is being prepared or applied.
        ConnectionTimeoutError: When one or more hosts time out (``WaitForConnection``), merged into one error naming every affected host.
        HostConnectionError: When one or more hosts cannot be reached, merged into one error naming every affected host (reported before timeouts and privilege failures).
        PrivilegeError: When an escalation's credential is rejected on one or more hosts, merged into one error naming every affected host.

    Examples:
        Examples can be found in ``examples/core/actions/action_shell.py``,
        ``examples/core/actions/action_script.py`` and
        ``examples/core/actions/action_wait_for_connection.py``.

    Note: Implementation details
        The in-deploy check reads the ``_deploy_active`` ``ContextVar`` that
        only the drivers set (``_deploy_guard`` wraps ``run_prepare``,
        ``run_apply`` and every wave-driver pull), so a call inside a deploy
        raises before any coroutine is created -- even in a sync generator
        that could never await it. This function is deliberately synchronous
        and returns the coroutine to await. ``_select_hosts`` filters with
        ``frozenset(tags)`` (every tag must be present; ``None`` is no
        filter). ``_gather_action`` awaits
        ``asyncio.gather(..., return_exceptions=True)``, closes every selected
        host in a ``finally`` block (a no-op for a host that never connected,
        removing askpass helpers too), then ``_aggregate_action_errors`` merges
        the three library-level failures across hosts -- ``HostConnectionError``,
        then ``ConnectionTimeoutError``, then ``PrivilegeError``, in that
        precedence -- raising one aggregate per class; any other exception is
        re-raised unchanged. The wave driver's ``_collect_barriers`` shares
        the same aggregation helper.
    """
    if _deploy_active.get():
        raise ActionInDeployError(
            f"{getattr(action_cls, '__name__', action_cls)} cannot run inside a "
            "deploy: actions execute immediately and would run once per phase, "
            "mutating hosts during prepare. Call gather_action before, between "
            "or after deploys instead."
        )
    return _gather_action(hosts, action_cls, *args, tags=tags, **kwargs)


def _aggregate_action_errors(results: Iterable[Any]) -> None:
    """Raise the aggregated per-host error a concurrent fan-out produced, if any.

    Scans the ``return_exceptions=True`` results of an action or barrier
    fan-out and merges the three library-level failures across hosts --
    ``HostConnectionError`` then ``ConnectionTimeoutError`` then
    ``PrivilegeError``, in that precedence -- raising one aggregate per class
    that names every affected host. Any other exception is a genuine error and
    is re-raised unchanged at once. Returns silently when every result is a
    plain value, so the caller may then treat its results as data.

    Shared by ``_gather_action`` (the control-side fan-out) and the wave
    driver's ``_collect_barriers`` (the rendezvous fan-out) so both aggregate
    identically and cannot drift (design doc sections 5.6, 11.4).
    """
    connection_errors: list[HostConnectionError] = []
    timeout_errors: list[ConnectionTimeoutError] = []
    privilege_errors: list[PrivilegeError] = []
    for result in results:
        if isinstance(result, HostConnectionError):
            connection_errors.append(result)
        elif isinstance(result, ConnectionTimeoutError):
            timeout_errors.append(result)
        elif isinstance(result, PrivilegeError):
            privilege_errors.append(result)
        elif isinstance(result, BaseException):
            raise result
    if connection_errors:
        raise HostConnectionError.aggregate(connection_errors)
    if timeout_errors:
        raise ConnectionTimeoutError.aggregate(timeout_errors)
    if privilege_errors:
        raise PrivilegeError.aggregate(privilege_errors)


async def _gather_action(
    hosts: Iterable[Host],
    action_cls: type,
    *args: Any,
    tags: Iterable[str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """The concurrent fan-out ``gather_action`` hands back for awaiting."""
    host_list = _select_hosts(hosts, tags)
    try:
        results = await asyncio.gather(
            *(action_cls.process(host, *args, **kwargs) for host in host_list),
            return_exceptions=True,
        )
    finally:
        # Each call re-connects: tear down what this call opened (a no-op for
        # a host that never connected), removing any askpass helpers too.
        for host in host_list:
            aclose = getattr(host, "aclose", None)
            if aclose is not None:
                await aclose()
    _aggregate_action_errors(results)
    return {host.name: value for host, value in zip(host_list, results)}


__all__ = [
    "ActionInDeployError",
    "ConnectionTimeoutError",
    "Result",
    "Script",
    "Shell",
    "WaitForConnection",
    "gather_action",
]
