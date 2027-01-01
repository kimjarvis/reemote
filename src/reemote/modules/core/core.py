# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``core`` module: the ``Shell`` fact.
#
# Fact side: ``Shell`` runs one read-only shell command on the host and
# returns its outcome as a ``ShellResponse`` (exit status, stdout and
# stderr), the same fields as ``reemote.actions.Result``. Like every fact
# it is phase-unaware: the ``process`` coroutine just gathers the raw value.
# The command is assumed to be read-only -- ``core.Shell`` never changes
# the host; use ``reemote.actions.Shell`` to run a mutating command.
# An optional ``env`` mapping sets command environment variables as a
# shell-quoted ``env K=V ...`` prefix. The namespace holds no operations.

import shlex
from collections.abc import Mapping
from typing import Any, TypedDict

from ...hosts import Host


def _as_text(value: Any) -> str:
    """Normalize a transport output field to text (bytes decode UTF-8).

    Args:
        value (Any): The raw stdout/stderr field from the transport result;
            ``None`` reads as the empty string and bytes decode UTF-8 with
            replacement characters on invalid sequences.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _env_prefix(env: Mapping[str, str] | None) -> str:
    """Render a shell-quoted ``env K=V ...`` prefix, or ``""`` when unset.

    Each key and value is shell-quoted individually so spaces, quotes and
    metacharacters are safe. An empty or ``None`` mapping yields no prefix,
    leaving the command unchanged.
    """
    if not env:
        return ""
    assignments = " ".join(
        f"{shlex.quote(key)}={shlex.quote(value)}" for key, value in env.items()
    )
    return f"env {assignments} "


class ShellResponse(TypedDict):
    """``ShellResponse`` (``TypedDict``) response fields.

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
        A ``TypedDict`` value, so entries are ordinary dicts that compare by
        value and serialize directly with ``json.dumps`` when their field
        values do. Its fields mirror ``reemote.actions.Result`` exactly, so
        a fact outcome and an action outcome compare equal when their fields
        match; the two types stay separate so a fact result never imports the
        actions namespace.
    """

    exit_status: int | None
    stdout: str
    stderr: str


class Shell:
    """Run a read-only shell command on a host and return its ``ShellResponse``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `command` | `str` | The shell command text, sent verbatim behind the optional `env` prefix -- nothing is interpreted or escaped. | <em>required</em> |
    | `env` | <code>Mapping[str, str] &#124; None</code> | Environment variables to set for the command, rendered as a shell-quoted `env K=V ...` prefix directly before the command. Each key and value is quoted individually. `None` or an empty mapping leaves the command unchanged. | `None` |

    ``core.Shell`` is a fact, so the command is assumed to be read-only and
    must not change host state; to run a mutating command use the
    ``reemote.actions.Shell`` action instead. The command is sent verbatim --
    nothing is interpreted or escaped beyond the optional ``env`` prefix -- and
    the outcome comes back whole: a non-zero exit status is data, never an
    exception. There are no ``sudo``, ``su`` or ``doas`` options on the fact;
    the command runs as the login user, and the result is cached per phase step
    by the fact cache.

    **Commands:**

    ```bash
    [env K=V ... ]<command>
    ```

    **Returns:**

    ::: reemote.modules.core.core.ShellResponse
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``process`` rides ``host.run_shell_result(command)`` -- prefixed with
        ``_env_prefix(env)`` when ``env`` is set -- the raw-result transport
        seam: no exit status is interpreted on the way out, so even exit status
        127 (command not found) travels back in ``exit_status`` rather than
        raising ``CommandNotFoundError``. Connection failures still raise
        ``HostConnectionError``. The copy into ``ShellResponse`` normalizes
        ``stdout``/``stderr`` through ``_as_text`` (``None`` becomes ``""``,
        bytes decode UTF-8 with errors replaced).

        ``_env_prefix`` mirrors ``actions._env_prefix`` without importing the
        actions namespace: ``shlex.quote`` on each key and value, joined as
        ``env K=V ... `` and prepended to the command verbatim, so the prefix
        stays order-sensitive (the mapping's iteration order is kept).

        ``command`` and ``env`` form the fact's cache key. ``FactCache.get``
        keys a fact by its class plus its arguments and freezes a mapping
        argument into its ordered ``(key, value)`` pairs for the key, so a
        plain ``dict`` env is hashable there while each distinct
        command/environment outcome is cached separately.

        On ``SimulatedHost`` the ``_run_shell`` transport override answers
        offline from its ``shell_results`` mapping keyed by the exact rendered
        command string (including the ``env K=V ... `` prefix when set),
        appends the command to ``ran_shells`` for assertions, and raises
        ``UnseededShellResult`` when the command was not seeded.

        ``reemote.modules.core`` is not re-exported as ``reemote.core`` (the
        framework core submodule owns that name) and its ``Shell`` is not
        re-exported as ``reemote.Shell`` (the actions class owns that name);
        only ``ShellResponse`` is re-exported at the package root.
    """

    @classmethod
    async def process(
        cls,
        host: Host,
        command: str,
        env: Mapping[str, str] | None = None,
    ) -> ShellResponse:
        """Run ``command`` on ``host`` and capture its outcome as ``ShellResponse``.

        The command text is sent verbatim (behind a shell-quoted ``env K=V ...``
        prefix when ``env`` is set) and no exit status is interpreted; only
        connection failures raise.
        """
        raw = await host.run_shell_result(f"{_env_prefix(env)}{command}")
        return ShellResponse(
            exit_status=raw.exit_status,
            stdout=_as_text(raw.stdout),
            stderr=_as_text(raw.stderr),
        )


__all__ = ["Shell", "ShellResponse"]
