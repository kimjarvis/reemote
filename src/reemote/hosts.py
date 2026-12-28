# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hosts: the library-side ``Host``, materialized from an inventory entry.

Hosts and their SSH connection information are specified by the user as a
simple *inventory*: a list of dictionaries, each describing one host, e.g.::

    [
        {"host": "web1",
         "family": "Ubuntu",
         "connection": {"key_path": "~/.ssh/id_ed25519"},
         "tags": ["ubuntu_host", "web"]},
        {"host": "web2",
         "family": "RedHat",
         "connection": {"key_path": "~/.ssh/id_ed25519"},
         "privilege": {"sudo_user": "deploy"}},
    ]

``Host.from_inventory`` materializes one entry into a ``Host`` carrying the
connection, privilege (and optional extra) data, which the operations
(``send_command``) and the facts (each ``process``) use to run over asyncssh.

Every entry is validated with pydantic before it is materialized: the
inventory must be a list of dictionaries and each entry must carry at least
a ``host`` (its name), a ``family`` (the OS family, one of ``"RedHat"``,
``"Ubuntu"`` or ``"Alpine"``) and a ``connection`` (the SSH connection data),
while ``privilege`` and ``tags`` are optional and any other keys are
preserved. ``family`` (the OS family, so a deploy script can pick the right
package manager without gathering facts) and ``tags`` (an unordered list of
string labels) are static classifiers a deploy script reads off the host to
branch per host (``host.family``, ``host.tags``). The one key the format once
carried and has dropped -- ``group`` -- is refused outright rather than kept as
an extra, so a stale inventory fails with the reason instead of branching on an
attribute that no longer exists.
``Host.from_inventory`` validates a single entry; ``validate_inventory``
validates a whole inventory up front (``drivers.run`` calls it before
materializing any host). Both raise ``InventoryError`` on bad input.
An entry may also carry a ``roles`` mapping -- role name to that role's
variables, spelled with the model's bare field names -- which
``reemote.rolevars.resolve_vars`` binds per host; it is a claimed schema
field, not an ``extra`` key.

A plain ``Host`` owns a lazily-established asyncssh connection built from its
``connection`` data: ``connect`` opens it, ``run_shell`` runs one
command over it, ``upload_file`` copies an IO-like source to the remote host
and ``download_file`` copies a remote file into an IO-like destination (both
over asyncssh's scp), and ``aclose`` tears it down. The library calls
those from ``send_command`` and the facts, so a real inventory entry (one whose
``connection`` carries an address) executes for real, while the test
framework's ``SimulatedHost`` overrides the ``execute_command``/``packages``/
``links``/``remote_files`` seams and never connects. Hosts that stand in for a
real machine --
holding the state facts read and the mutations commands apply -- belong to the
*test framework* and live in ``tests/``, never in this package.

An entry may also select an alternative transport with
``connection.connector``: the default ``"ssh"`` builds a plain ``Host``,
while ``"docker"`` builds a ``DockerHost`` (``reemote.connectors.docker``)
that drives a local Docker/Podman container through the very same seams.
Any other connector value is rejected with ``InventoryError``.
"""

import asyncio
import contextlib
import os
import shlex
import tempfile
import warnings
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from .trace import notify_command

# asyncssh's crypto helper references cryptography's deprecated DSA key classes
# in its type aliases (asyncssh/crypto/misc.py), so cryptography 51+ emits two
# CryptographyDeprecationWarnings (a UserWarning subclass) the first time
# asyncssh is imported. The DSA classes are not used by the SSH transport
# itself, so silence just that warning, keyed to asyncssh's module and message,
# leaving every other warning intact.
warnings.filterwarnings(
    "ignore",
    message=r"DSA is deprecated",
    category=UserWarning,
    module=r"asyncssh\.crypto\.misc",
)

# asyncssh.connect options forwarded verbatim from an inventory ``connection``
# mapping when present. The names match asyncssh's own kwargs exactly -- the
# library keeps asyncssh key names rather than inventing reemote aliases --
# and cover the high-value knobs real deployments touch (jump hosts, algorithm
# pinning, keepalives and login timeouts). The rarely-used asyncssh machinery
# (GSSAPI,
# X.509, socket plumbing, rekeying, ...) is deliberately not first-class here;
# pass it through the ``asyncssh_connect_kwargs`` mapping instead. Options
# reemote refuses to support at all live in ``_FORBIDDEN_OPTIONS`` below.
_FORWARDED_OPTIONS: tuple[str, ...] = (
    "port",
    "password",
    "passphrase",
    "identities",
    "agent_path",
    "agent_forwarding",
    "config",
    "known_hosts",
    "proxy_command",
    "tunnel",
    "kex_algs",
    "encryption_algs",
    "mac_algs",
    "server_host_key_algs",
    "preferred_auth",
    "login_timeout",
    "keepalive_interval",
    "keepalive_count_max",
    "tcp_keepalive",
)

# The forwarded options whose values are filesystem paths, so ``~`` should be
# expanded before they reach asyncssh.
_PATH_OPTIONS: frozenset[str] = frozenset(
    {"agent_path", "config", "identities", "known_hosts"}
)

# asyncssh.connect options reemote expressly forbids: kept out of the curated
# set above AND rejected outright rather than silently ignored, so an inventory
# that requests one fails fast with a clear ``InventoryError`` instead of
# reaching asyncssh. ``kbdint_auth`` turns on keyboard-interactive
# authentication -- interactive challenge/MFA prompts -- which cannot be
# answered over asyncssh's non-interactive channels and is out of scope for the
# library. Each value is the human-readable reason carried in the error.
_FORBIDDEN_OPTIONS: dict[str, str] = {
    "kbdint_auth": (
        "keyboard-interactive authentication is not supported: asyncssh "
        "channels are non-interactive and cannot answer its prompts"
    ),
}


def _expand_paths(value: Any) -> Any:
    """Expand ``~`` in a path-valued asyncssh option.

    Handles the forms asyncssh accepts -- a single path string or a list/tuple
    of them -- and leaves any other value (e.g. ``True`` for ``config``, meaning
    "use the default", or ``None`` for ``known_hosts``, meaning "skip host key
    checking") untouched.
    """
    if isinstance(value, str):
        return str(Path(value).expanduser())
    if isinstance(value, (list, tuple)):
        return [_expand_paths(item) for item in value]
    return value


def _reject_forbidden_options(conn: dict[str, Any]) -> None:
    """Raise ``InventoryError`` if a forbidden asyncssh option is requested.

    Both the top-level ``connection`` mapping and the ``asyncssh_connect_kwargs``
    passthrough are checked, since the passthrough is merged last and could
    otherwise smuggle a forbidden option through to ``asyncssh.connect``. See
    ``_FORBIDDEN_OPTIONS``.
    """
    sources: list[tuple[str, Any]] = [("connection", conn)]
    passthrough = conn.get("asyncssh_connect_kwargs")
    if isinstance(passthrough, dict):
        sources.append(("asyncssh_connect_kwargs", passthrough))
    for source, mapping in sources:
        for name, reason in _FORBIDDEN_OPTIONS.items():
            if name in mapping:
                raise InventoryError(
                    f"{source} option {name!r} is forbidden: {reason}"
                )


# sudo askpass plumbing. ``sudo -A``
# reads the password from the program named by ``SUDO_ASKPASS`` instead of a
# TTY, which asyncssh's non-interactive channels do not provide. The helper is
# a tiny static script that echoes ``$REEMOTE_SUDO_PASSWORD`` -- supplied
# through the environment at run time -- so the password itself is never
# written to the file. The helper is created once per host and removed by
# ``Host.aclose``.
_SUDO_ASKPASS_ENV_VAR = "REEMOTE_SUDO_PASSWORD"

# Shell snippet that creates the askpass helper and prints its path on stdout.
# The heredoc delimiter is quoted so the body (the password env var and the
# ``\n``) is written literally and only expanded when sudo runs the helper. It
# must echo the env var named by ``_SUDO_ASKPASS_ENV_VAR``.
_ASKPASS_SETUP = """\
f=$(mktemp "${TMPDIR:=/tmp}/reemote-askpass-XXXXXXXX") || exit 1
cat >"$f" <<'__REEMOTE_ASKPASS_EOF__'
#!/bin/sh
printf '%s\\n' "$REEMOTE_SUDO_PASSWORD"
__REEMOTE_ASKPASS_EOF__
chmod 700 "$f" || exit 1
printf '%s' "$f"
"""


def _build_sudo_command(
    shell: str,
    *,
    sudo_user: str | None = None,
    sudo_password: str | None = None,
    askpass_path: str | None = None,
) -> str:
    """Build the elevated shell command for ``shell`` (pure; performs no I/O).

    With a ``sudo_password``, runs ``sudo -A -k`` under
    ``env SUDO_ASKPASS=<helper> REEMOTE_SUDO_PASSWORD=<password>`` so sudo
    reads the password from the askpass helper without a TTY; both the helper
    path and the password are shell-quoted. The password lives only in this
    execution string -- the drivers log the credential-free ``command_shell``
    rendering instead, so it never reaches ``format_log``. Without a password,
    plain passwordless ``sudo`` is used. ``sudo_user`` becomes ``sudo -u
    <user>`` (shell-quoted), except that ``root`` -- ``sudo``'s own default
    run-as target -- collapses to a bare ``sudo`` rather than ``-u root``.
    """
    bits: list[str] = []
    sudo = ["sudo"]
    if sudo_password:
        if not askpass_path:
            raise ValueError("askpass_path is required when sudo_password is set")
        bits += [
            "env",
            f"SUDO_ASKPASS={shlex.quote(askpass_path)}",
            f"{_SUDO_ASKPASS_ENV_VAR}={shlex.quote(sudo_password)}",
        ]
        sudo += ["-A", "-k"]
    # ``sudo`` already defaults to running as root, so an explicit
    # ``sudo_user="root"`` collapses to a bare ``sudo`` instead of ``-u root``.
    if sudo_user and sudo_user != "root":
        sudo += ["-u", shlex.quote(sudo_user)]
    bits += sudo
    bits.append(shell)
    return " ".join(bits)


# su askpass plumbing. Unlike sudo, su has no ``SUDO_ASKPASS``/``-A``
# mechanism, so the password is fed to su's stdin through a pipe from a
# generated helper. The helper prints
# ``$REEMOTE_SU_PASSWORD`` -- supplied through the environment at run time --
# so the password itself is never written to the file. The helper is created
# once per host and removed by ``Host.aclose``. Only *default* su is supported
# here: no login shell (``su -l``), no environment preservation, no ``-s``
# shell override.
_SU_ASKPASS_ENV_VAR = "REEMOTE_SU_PASSWORD"

# Shell snippet that creates the su askpass helper and prints its path on
# stdout. Same shape as ``_ASKPASS_SETUP`` but echoes the su password env var.
# The heredoc delimiter is quoted so the body is written literally and only
# expanded when the helper runs. It must echo the env var named by
# ``_SU_ASKPASS_ENV_VAR``.
_SU_ASKPASS_SETUP = """\
f=$(mktemp "${TMPDIR:=/tmp}/reemote-su-askpass-XXXXXXXX") || exit 1
cat >"$f" <<'__REEMOTE_SU_ASKPASS_EOF__'
#!/bin/sh
printf '%s\\n' "$REEMOTE_SU_PASSWORD"
__REEMOTE_SU_ASKPASS_EOF__
chmod 700 "$f" || exit 1
printf '%s' "$f"
"""


def _build_su_command(
    shell: str,
    *,
    su_user: str | None = None,
    su_password: str | None = None,
    askpass_path: str | None = None,
) -> str:
    """Build the default-``su`` wrapped form of ``shell`` (pure; performs no I/O).

    Runs ``su <user> -c <shell>``, the user and the shell both shell-quoted.
    ``su``'s own default target is root, so a ``su_user`` of ``None`` or
    ``root`` collapses to ``su -c <shell>`` rather than naming root explicitly.
    No login shell is used.

    ``su`` has no askpass mechanism, so with a ``su_password`` the password is
    piped to su's stdin: the command becomes ``env
    REEMOTE_SU_PASSWORD=<password> <helper> | su ...``, where the generated
    helper prints the password; both the helper path and the password are
    shell-quoted. The password lives only in this execution string -- the
    drivers log the credential-free ``command_shell`` rendering instead, so it
    never reaches ``format_log``. Without a password, plain ``su`` is used
    (which assumes the caller may already become the target user, e.g. because
    it is running under ``sudo``).
    """
    su = ["su"]
    # ``su`` already defaults to running as root, so an explicit
    # ``su_user="root"`` collapses to a bare ``su`` instead of naming it.
    if su_user and su_user != "root":
        su.append(shlex.quote(su_user))
    su += ["-c", shlex.quote(shell)]
    if su_password:
        if not askpass_path:
            raise ValueError("askpass_path is required when su_password is set")
        return (
            f"env {_SU_ASKPASS_ENV_VAR}={shlex.quote(su_password)} "
            f"{shlex.quote(askpass_path)} | {' '.join(su)}"
        )
    return " ".join(su)


# doas (OpenBSD's ``doas``; ``opendoas`` on Linux) has no askpass/``-A``
# mechanism and reads a password only from a TTY, which asyncssh's
# non-interactive channels do not provide. reemote therefore supports doas
# PASSWORDLESS only: it always runs ``doas -n`` (non-interactive -- fail rather
# than prompt), so the host must grant the login user a ``permit nopass`` rule
# in ``/etc/doas.conf``. There is deliberately no ``doas_password`` inventory
# option and no doas askpass helper -- in this respect doas is simpler than both
# sudo and su.
def _build_doas_command(shell: str, *, doas_user: str | None = None) -> str:
    """Build the ``doas``-elevated form of ``shell`` (pure; performs no I/O).

    Runs ``doas -n [-u <user>] <shell>``, the run-as user shell-quoted. ``-n``
    makes doas non-interactive: it fails rather than prompts for a password, so
    the host must carry a ``permit nopass`` rule for the login user (doas has no
    askpass mechanism and asyncssh channels offer no TTY, so a password cannot
    be supplied -- reemote's doas support is passwordless only). ``doas``'s own
    default target is root, so a ``doas_user`` of ``None`` or ``root`` collapses
    to a bare ``doas -n`` rather than ``-u root``.
    """
    bits = ["doas", "-n"]
    # ``doas`` already defaults to running as root, so an explicit
    # ``doas_user="root"`` collapses to a bare ``doas -n`` instead of ``-u root``.
    if doas_user and doas_user != "root":
        bits += ["-u", shlex.quote(doas_user)]
    bits.append(shell)
    return " ".join(bits)


# stderr signatures identifying sudo's *own* authentication failure, as distinct
# from a failure of the command sudo successfully ran. ``sudo -A`` is invoked
# once, but sudo re-runs the askpass helper up to its ``passwd_tries`` limit
# (3 by default), emitting "Sorry, try again." between attempts before giving
# up -- so one wrong ``sudo_password`` costs three identical attempts and a
# wall of noise. Recognising these lines lets ``Host.run_shell_sudo`` report a
# single actionable ``PrivilegeError`` instead. The set covers both Todd
# Miller's sudo and sudo-rs (Trifecta Tech, the default on Ubuntu 25.10+).
_SUDO_AUTH_FAILURE_MARKERS: tuple[str, ...] = (
    "incorrect password attempts",
    "incorrect authentication attempt",
    "sorry, try again",
    "a password is required",
    "a terminal is required to read the password",
    "no askpass program specified",
    "interactive authentication is required",
)

# stderr signatures identifying su's *own* authentication failure. Unlike sudo,
# su does not retry up to a limit -- a wrong password fails at once -- so there
# is no retry noise to collapse, but the rejection is still classified so it
# surfaces as ``PrivilegeError`` rather than a generic ``CommandError``. The set
# covers shadow's su and util-linux's su.
_SU_AUTH_FAILURE_MARKERS: tuple[str, ...] = (
    "authentication failure",
    "su: incorrect password",
    "cannot make/remove an entry for the specified session",
)

# stderr signatures identifying doas's *own* authorization/authentication
# failure. doas never prompts under the ``-n`` reemote always passes, so these
# mark a host whose ``/etc/doas.conf`` does not grant the login user a matching
# ``permit`` (or ``permit nopass``) rule. The strings are opendoas's own (the
# OpenBSD doas port on Linux): a denied rule reports EPERM (``doas: Operation
# not permitted``), a rule that would require a password reports ``doas:
# Authentication required``, and a PAM rejection reports ``doas: Authentication
# failed``. Each is prefixed with ``doas:`` so a genuine failure of the command
# doas ran -- which might itself print "operation not permitted" -- is not
# misclassified as an escalation rejection.
_DOAS_AUTH_FAILURE_MARKERS: tuple[str, ...] = (
    "doas: operation not permitted",
    "doas: authentication required",
    "doas: authentication failed",
)


def _is_privilege_failure(*outputs: str) -> bool:
    """Whether sudo's, su's or doas's own output identifies an auth failure.

    Matched case-insensitively across every captured stream (sudo/su/doas write
    their prompts to stderr, but a pty-less channel is not the only shape a
    result can take). A miss is safe: the caller falls back to ``CommandError``,
    which already reports the command, exit status and stderr.
    """
    lowered = " ".join(output.lower() for output in outputs if output)
    markers = (
        _SUDO_AUTH_FAILURE_MARKERS
        + _SU_AUTH_FAILURE_MARKERS
        + _DOAS_AUTH_FAILURE_MARKERS
    )
    return any(marker in lowered for marker in markers)


# The escalation tools ``Host.privilege_method`` picks between, in preference
# order. ``sudo`` first, because it is the most common and the only one reemote
# can drive with a password (``sudo -A`` and its askpass helper); ``doas``
# next, because a stock Alpine image ships it -- and only it -- with a
# ``permit nopass`` rule for the login user; ``su`` last, because it has no
# non-interactive mode and is therefore a candidate only when the inventory
# supplies an ``su_password`` to pipe in. The order is a default rather than a
# constraint: an explicit ``privilege.method`` overrides it without probing.
PRIVILEGE_METHODS: tuple[str, ...] = ("sudo", "doas", "su")

# The non-interactive availability probe for each tool
# ``Host.privilege_tool_probe`` can actually run. ``-n`` makes both sudo and
# doas fail instead of prompting, so exit 0 means the tool is installed *and*
# the login user may elevate with it, exit 127 means the target does not ship
# it, and any other non-zero means it is installed but refused. su has no such
# flag -- a bare ``su -c true`` would block on a password prompt an asyncssh
# channel can never answer -- so it is not probed at all and is judged on
# whether an ``su_password`` is configured.
_PRIVILEGE_PROBES: dict[str, str] = {
    "sudo": "sudo -n true",
    "doas": "doas -n true",
}

#: The three answers ``Host.privilege_tool_probe`` gives for one escalation
#: tool: ``"usable"`` elevates non-interactively right now, ``"present"`` is
#: installed but refused the non-interactive probe (a password the inventory
#: may still supply, or a rule that does not cover ``true``), and ``"absent"``
#: is not installed on the target at all. The middle state matters: a
#: password-sudo host with no password configured is a credential problem the
#: elevated read should report, not a host with nothing to elevate with.
PrivilegeToolState = Literal["usable", "present", "absent"]


class InventoryError(ValueError):
    """Raised when an inventory or one of its entries fails validation.

    Wraps pydantic's ``ValidationError`` -- and the structural checks that
    the inventory is a list and each entry a dictionary -- so callers have a
    single, library-specific exception to catch, with a message naming the
    offending entry.
    """


class HostConnectionError(RuntimeError):
    """Raised when a connection to one or more hosts cannot be established.

    ``Host.connect`` wraps the underlying transport failure -- an ``OSError``
    such as a reset or timeout, or an ``asyncssh.Error`` such as a host-key or
    authentication rejection -- in this single, library-specific exception, so
    callers never have to catch asyncssh internals. ``DockerHost.connect``
    reuses it for container targets (a missing CLI binary, a failed
    ``run``/``start``), labelling the message with ``transport="docker"``
    instead of the default ``"SSH"``. The message names the unreachable
    host(s) and never copies detail out of the underlying exception, which is
    preserved as ``__cause__`` (and per host in ``failures``) for diagnosis --
    so a transport's own prose cannot become the user-facing error by accident.
    A transport may optionally supply ``hint``: explicit, credential-free
    guidance authored by the connector rather than scraped from stderr, which
    is appended to the message so the caller learns what to *do* about the
    failure. ``DockerHost.connect`` uses it to explain an identifier that is
    neither an existing container nor an image the CLI could start.
    ``drivers.run_prepare`` merges the per-host failures from a
    concurrent inventory into one aggregate via ``aggregate``, so every
    unreachable host is reported at once instead of only the first to fail.

    ``failures`` is a tuple of ``(host_name, address, cause)`` triples.
    """

    def __init__(
        self,
        failures: Iterable[tuple[str, str, BaseException]],
        *,
        transport: str = "SSH",
        hint: str | None = None,
    ) -> None:
        self.failures: tuple[tuple[str, str, BaseException], ...] = tuple(failures)
        self.transport = transport
        self.hint = hint
        hosts = ", ".join(f"{name} ({address})" for name, address, _ in self.failures)
        label = "host" if len(self.failures) == 1 else "hosts"
        message = (
            f"{transport} connectivity error on {len(self.failures)} {label}: {hosts}"
        )
        if hint:
            message = f"{message}\n{hint}"
        super().__init__(message)

    @property
    def host_names(self) -> tuple[str, ...]:
        """Names of the hosts that could not be reached."""
        return tuple(name for name, _, _ in self.failures)

    @classmethod
    def aggregate(
        cls, errors: Iterable["HostConnectionError"]
    ) -> "HostConnectionError":
        """Merge several per-host errors into one naming every failed host.

        The distinct ``hint`` guidance survives the merge in first-seen order,
        deduplicated, so several hosts missing the same container explain the
        remedy once instead of repeating it per host.
        """
        collected = list(errors)
        failures = [failure for error in collected for failure in error.failures]
        hints = list(dict.fromkeys(error.hint for error in collected if error.hint))
        merged = cls(
            failures,
            transport=collected[0].transport if collected else "SSH",
            hint="\n".join(hints) if hints else None,
        )
        # Keep the first underlying transport error reachable for diagnosis.
        if failures:
            merged.__cause__ = failures[0][2]
        return merged


class CommandError(RuntimeError):
    """Raised when an applied command exits non-zero on the real transport.

    Carries the host name, the credential-free command text (the same rendering
    ``format_log`` shows -- for an elevated command this is ``sudo -u <user>
    ...``, never the askpass string that carries the password), the exit status
    and the captured stderr, so a failed apply is reported instead of being
    silently logged as applied. Fact gathering tolerates other non-zero exits
    (e.g. ``readlink`` on an absent link), but exit 127 -- the shell's
    command-not-found status -- raises ``CommandNotFoundError`` on every path.
    """

    #: Message prefix naming the failure; ``CommandNotFoundError`` overrides it.
    _summary = "command failed"

    def __init__(
        self, host: str, command: str, exit_status: int | None, stderr: str
    ) -> None:
        self.host = host
        self.command = command
        self.exit_status = exit_status
        self.stderr = stderr or ""
        message = f"{self._summary} on {host} (exit {exit_status}): {command}"
        detail = self.stderr.strip()
        if detail:
            message = f"{message}\n{detail}"
        super().__init__(message)


class CommandNotFoundError(CommandError):
    """Raised when a command a fact or operation relies on is not installed.

    A shell that cannot find the command to run exits with status 127 (e.g.
    ``lsb_release`` on a minimal CentOS install). ``Host.run_shell`` raises
    this for *any* exit 127 -- even with ``check`` off -- so a fact never
    silently parses a missing command's empty output into its default value.
    It subclasses ``CommandError``, so a caller catching that also catches
    this, and carries the same host name, command text, exit status and
    captured stderr (the shell's own ``command not found`` line). A fact that
    deliberately tolerates an absent tool guards its command in the shell
    itself (``Which``'s ``command -v ... || true``, ``Last``'s fallback
    chain), which masks the 127 before it reaches the transport.

    ``drivers.gather_fact`` merges the per-host errors of a concurrent
    fan-out into one aggregate via ``aggregate`` -- the same treatment
    ``run_prepare`` gives ``HostConnectionError`` -- so every host missing
    the command is reported at once instead of only the first to fail.
    """

    _summary = "command not found"

    @classmethod
    def aggregate(
        cls, errors: Iterable["CommandNotFoundError"]
    ) -> "CommandNotFoundError":
        """Merge several per-host errors into one naming every affected host.

        A single error is returned unchanged. For several, the merged error
        names every host in place of one (``command not found on web1, web2
        ...``) and keeps the first error's command text, exit status and
        stderr -- the same fact runs the same command everywhere, so the
        detail is representative -- with the first error chained as
        ``__cause__`` for diagnosis.
        """
        collected = list(errors)
        if len(collected) == 1:
            return collected[0]
        first = collected[0]
        merged = cls(
            ", ".join(error.host for error in collected),
            first.command,
            first.exit_status,
            first.stderr,
        )
        # Keep the first per-host error reachable for diagnosis.
        merged.__cause__ = first
        return merged


class PrivilegeError(RuntimeError):
    """Raised when a host rejects the privilege escalation it was asked to perform.

    ``Host.run_shell_privileged`` recognises sudo's, su's and doas's *own*
    authentication failures -- a wrong password, a missing one where the tool
    demands it, a doas rule that denies the login user, or a run-as user the
    login user may not become -- and wraps them
    here instead of raising the generic ``CommandError`` any non-zero exit would
    otherwise produce. The report mirrors ``HostConnectionError``: the message
    stays generic, naming the affected host(s) and nothing else, so sudo's three
    "Sorry, try again" retries never become the user-facing error, and the
    password cannot reach it either. The detail is kept for diagnosis rather
    than discarded -- each ``failures`` entry carries the credential-free
    command text and the ``CommandError`` (exit status plus captured stderr) as
    its cause, and the first cause is chained as ``__cause__``.

    ``drivers.run_apply`` merges the per-host failures from a concurrent
    lockstep step into one aggregate via ``aggregate``, so every host whose
    elevation was rejected is reported at once instead of only the first to
    fail.

    ``failures`` is a tuple of ``(host_name, command, cause)`` triples.
    """

    def __init__(self, failures: Iterable[tuple[str, str, BaseException]]) -> None:
        self.failures: tuple[tuple[str, str, BaseException], ...] = tuple(failures)
        hosts = ", ".join(name for name, _, _ in self.failures)
        label = "host" if len(self.failures) == 1 else "hosts"
        super().__init__(
            f"privilege escalation failed on {len(self.failures)} {label}: {hosts}"
        )

    @property
    def host_names(self) -> tuple[str, ...]:
        """Names of the hosts that rejected the configured elevation."""
        return tuple(name for name, _, _ in self.failures)

    @classmethod
    def aggregate(cls, errors: Iterable["PrivilegeError"]) -> "PrivilegeError":
        """Merge several per-host errors into one naming every failed host."""
        failures = [failure for error in errors for failure in error.failures]
        merged = cls(failures)
        # Keep the first underlying failure reachable for diagnosis.
        if failures:
            merged.__cause__ = failures[0][2]
        return merged


class PrivilegeUnavailableError(RuntimeError):
    """Raised when a host ships no escalation tool an elevated read can use.

    ``Host.run_shell_privileged_auto`` raises this when ``privilege_method``
    finds nothing to elevate with: every tool in ``PRIVILEGE_METHODS`` was
    probed and none is even installed on the target, and the inventory names no
    explicit ``privilege.method`` to override the probe. A tool that *is*
    installed but refuses the login user is not this case -- it is selected
    anyway, so its own refusal reaches the caller as ``PrivilegeError``.

    It is deliberately *not* a ``CommandError``: nothing was run, so there is
    no exit status or stderr to report. The distinction is what lets the
    two-tier reads degrade instead of aborting -- a fact whose login-user probe
    could not see a path asks for one elevated re-read, and on a host with no
    escalation tool at all that re-read is simply *unobservable*. Callers catch
    this and answer with their own "absent" sentinel (``server``/``files``'
    ``_HIDDEN``, the firewall modules' ``_DENIED``) so the fact reports the
    path as not there. A literal ``sudo=True`` could not: on a sudo-less target
    the missing tool surfaced as exit 127, which ``run_shell_privileged``
    reports as ``CommandError``, aborting an otherwise converging run on its
    second pass.

    ``host`` is the affected host's name; ``tried`` is the tuple of tools that
    were considered, in preference order.
    """

    def __init__(self, host: str, tried: Iterable[str]) -> None:
        self.host = host
        self.tried: tuple[str, ...] = tuple(tried)
        super().__init__(
            f"no privilege escalation available on {host}: "
            f"none of {', '.join(self.tried)} is installed"
        )


# Inventory keys reemote used to support and has removed, mapped to the reason
# carried in the refusal. ``group`` is gone: a host's static classifiers are its
# ``family`` (the OS family) and its ``tags`` (any number of labels), and the
# host no longer exposes a ``group`` attribute.
_REMOVED_ENTRY_KEYS: dict[str, str] = {
    "group": (
        "the inventory 'group' field is no longer supported: classify hosts "
        "with 'family' and 'tags' instead"
    ),
}


class InventoryEntry(BaseModel):
    """Pydantic schema for one inventory entry.

    An entry must carry at least ``host`` (the host name), ``family`` (the OS
    family -- one of ``"RedHat"``, ``"Ubuntu"`` or ``"Alpine"``) and
    ``connection`` (the SSH connection data -- possibly an empty mapping for a
    host only ever driven through the test framework's ``SimulatedHost``);
    ``privilege``, ``tags`` and ``roles`` are optional. ``family`` is
    the declared distribution family a deploy script branches on to choose the
    package manager and service manager before gathering any facts;
    ``tags`` is an unordered list of string labels. Both are static,
    inventory-supplied values a deploy script can branch on
    (``host.family``, ``host.tags``). ``roles`` maps a role
    name to that role's variables, written with the model's bare (unprefixed)
    field names -- the channel ``resolve_vars`` binds from (see
    ``reemote.rolevars``). Any other keys are allowed and preserved:
    ``extra="allow"`` keeps them in ``model_extra``, which
    ``Host.from_inventory`` folds into ``Host.extra``, so the inventory
    format stays extensible without schema changes. Because ``roles`` is a
    claimed field it never lands in ``model_extra``; a malformed mapping (not
    role name -> mapping) fails schema validation as ``InventoryError``.
    The ``group`` key the format used to carry is no longer supported and is
    refused outright (see ``_REMOVED_ENTRY_KEYS``) rather than kept as an extra.
    """

    model_config = ConfigDict(extra="allow")

    host: str
    family: Literal["RedHat", "Ubuntu", "Alpine"]
    connection: dict[str, Any]
    privilege: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    roles: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_keys(cls, data: Any) -> Any:
        """Reject an entry carrying a key reemote has dropped.

        Runs before field validation, so the offending entry is reported with
        the reason the key went away instead of landing in ``extra`` and
        quietly leaving ``family``/``tags`` as the only classifiers a deploy can
        read. The pydantic ``ValidationError`` is wrapped as ``InventoryError``
        by ``_validate_entry`` and ``validate_inventory``.
        """
        if isinstance(data, dict):
            for key, reason in _REMOVED_ENTRY_KEYS.items():
                if key in data:
                    raise ValueError(f"{key!r} is not an inventory key: {reason}")
        return data


# Reusable adapter: validating the whole inventory in one call is clearer and
# faster than looping per entry, and pydantic reports every bad entry -- each
# identified by its list index in the error ``loc`` -- instead of stopping at
# the first.
InventoryListAdapter = TypeAdapter(list[InventoryEntry])


def _validate_entry(entry: Any) -> InventoryEntry:
    """Validate one inventory entry, raising ``InventoryError`` if invalid.

    Used by ``Host.from_inventory`` for the single-entry path; whole
    inventories go through ``validate_inventory`` (and its ``TypeAdapter``).
    """
    if not isinstance(entry, dict):
        raise InventoryError(
            f"inventory entry must be a dictionary, got {type(entry).__name__}"
        )
    try:
        return InventoryEntry.model_validate(entry)
    except ValidationError as exc:
        raise InventoryError(f"invalid inventory entry: {exc}") from exc


def validate_inventory(inventory: Any) -> list[InventoryEntry]:
    """Validate a whole inventory: a list of dictionaries, each carrying at
    least a ``host``, a ``family`` and a ``connection`` key.

    Returns the validated ``InventoryEntry`` models. Raises ``InventoryError``
    when ``inventory`` is not a list or an entry fails the ``InventoryEntry``
    schema (not a dictionary, missing a required key, or a wrong type); the
    wrapped pydantic error identifies each offending entry by its list index.
    ``drivers.run`` calls this up front so a malformed inventory fails before
    any host is materialized or connected.
    """
    if not isinstance(inventory, list):
        raise InventoryError(
            f"inventory must be a list of dictionaries, got {type(inventory).__name__}"
        )
    try:
        return InventoryListAdapter.validate_python(inventory)
    except ValidationError as exc:
        raise InventoryError(f"invalid inventory: {exc}") from exc


@dataclass
class Host:
    """One target host, materialized from an inventory entry.

    ``connection`` holds the SSH information passed to the asyncssh transport
    (and therefore reaching both operations and facts); ``privilege`` holds
    optional elevation settings: ``sudo_user``/``sudo_password`` (applied when
    an operation is flagged ``sudo=True``), ``su_user``/``su_password`` (applied
    when flagged ``su=True``) and ``doas_user`` (applied when flagged
    ``doas=True``). ``sudo_user`` is the run-as user the driver passes to
    ``sudo -u``; ``su_user`` is the target of a default ``su <user> -c``;
    ``doas_user`` is the target of a passwordless ``doas -n [-u <user>]`` (doas
    has no askpass, so it is passwordless-only -- the host must grant a
    ``permit nopass`` rule). When several flags are set the escalations combine
    in the fixed order ``doas`` then ``sudo`` then ``su``. Privilege parameters
    come from here, the inventory, and never from an operation: a deploy script
    can ask to elevate but cannot choose the run-as user. ``method`` is the one
    key that names a *tool* rather than a target: it selects the escalation the
    host-chosen elevated reads use (``run_shell_privileged_auto``, and so every
    fact's elevated re-read) and must be ``"sudo"``, ``"doas"`` or ``"su"``
    (``PRIVILEGE_METHODS``). With no ``method`` the tool is probed for instead
    -- sudo, then doas, then su -- once per host per run, so a target shipping
    no sudo still converges.
    ``family`` (one of ``"RedHat"``, ``"Ubuntu"`` or ``"Alpine"``) and ``tags``
    (an optional unordered list of string labels) are static,
    inventory-supplied classifiers a deploy script reads to branch per host --
    e.g. ``if host.family == "Alpine":`` or ``if "web" in host.tags:``.
    ``family`` is required by the inventory schema, so it is only ``None`` for a
    ``Host`` built directly rather than from an entry (as the test framework's
    ``SimulatedHost`` does).
    ``roles`` mirrors the entry's claimed ``roles`` mapping (role name -> that
    role's variables, written with the model's bare field names and bound by
    ``reemote.rolevars.resolve_vars``); it is a field of its own, never part
    of ``extra``.
    Any unrecognised inventory keys are
    preserved in ``extra``, so the inventory format is extensible without
    library changes.

    ``connection`` keys understood by the transport keep asyncssh's own names:
    ``_connect_options`` forwards a curated set of ``asyncssh.connect`` options
    verbatim (``port``, ``password``, ``passphrase``, ``client_keys``,
    ``identities``, ``agent_path``, ``agent_forwarding``, ``config``,
    ``known_hosts``, ``proxy_command``, ``tunnel``, the ``*_algs``/
    ``preferred_auth`` knobs and the ``keepalive_*``/``login_timeout``
    timeouts). Keyboard-interactive auth (``kbdint_auth``) is expressly
    forbidden rather than forwarded -- see ``_FORBIDDEN_OPTIONS``. Three
    friendly aliases are accepted for convenience:
    ``address``/``host``/``hostname`` for the SSH target,
    ``username``/``user`` for the login name and ``key_path`` as a single-key
    shorthand for ``client_keys``. Anything asyncssh supports that is not
    first-class can still be supplied through the ``asyncssh_connect_kwargs``
    mapping, which is merged last. A connection is opened lazily on first
    use and cached on the instance; ``SimulatedHost`` never triggers this
    because it overrides the ``execute_command``/``_run_shell``/
    ``packages``/``links`` seams instead.
    """

    name: str
    family: str | None = None
    connection: dict = field(default_factory=dict)
    privilege: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    roles: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_inventory(cls, entry: dict) -> "Host":
        """Build a host from one validated inventory dictionary.

        The entry is validated with pydantic (``InventoryEntry``) first, so
        it must carry at least ``host``, ``family`` and ``connection``;
        ``privilege``, ``tags`` and ``roles`` are optional and every
        other key lands in ``extra``. Raises ``InventoryError`` on invalid input,
        including an entry carrying the removed ``group`` key.

        The ``connection.connector`` key selects the transport: the default
        ``"ssh"`` builds this class, while ``"docker"`` builds a
        ``DockerHost`` (its connection mapping is validated by
        ``validate_docker_connection``). Any other value raises
        ``InventoryError``. The dispatch applies only to the plain ``Host``
        factory -- a subclass factory (e.g. the test framework's
        ``SimulatedHost.from_inventory``) always builds its own class.
        """
        validated = _validate_entry(entry)
        host_cls: type[Host] = cls
        if cls is Host:
            connector = validated.connection.get("connector", "ssh")
            if connector == "docker":
                # Imported lazily: connectors.docker imports this module, and
                # an SSH-only run never needs the docker connector at all.
                from .connectors.docker import DockerHost, validate_docker_connection

                validate_docker_connection(validated.connection)
                host_cls = DockerHost
            elif connector != "ssh":
                raise InventoryError(
                    f"unknown connector {connector!r}: expected 'ssh' or 'docker'"
                )
        return host_cls(
            name=validated.host,
            family=validated.family,
            connection=dict(validated.connection),
            privilege=dict(validated.privilege),
            tags=list(validated.tags),
            roles=dict(validated.roles),
            extra=dict(validated.model_extra or {}),
        )

    def __str__(self) -> str:
        return self.name

    # --- Real asyncssh transport -------------------------------------------
    #
    # A plain Host connects for real using its connection data. The
    # connection is opened lazily on first use and cached in ``_conn`` (a
    # non-field attribute, so it stays out of the dataclass constructor,
    # equality and repr). A cached transport can die between uses, so the
    # cache is liveness-checked on every read and transport errors surface
    # as ``HostConnectionError`` (see ``connect``/``_run_shell``). The test
    # framework's SimulatedHost provides the
    # execute_command/_run_shell/packages/links/remote_files seams instead,
    # so it never reaches here.

    def _connect_options(self) -> tuple[str, dict[str, Any]]:
        """Build ``(address, kwargs)`` for ``asyncssh.connect``.

        Recognised options keep asyncssh's own key names and are forwarded
        verbatim when present in the ``connection`` mapping (see
        ``_FORWARDED_OPTIONS``): a key that appears is passed through as-is,
        including an explicit ``None`` (e.g. ``known_hosts=None`` disables host
        key checking, ``client_keys=None`` loads no default identities). This
        covers ``port``, ``password``, ``passphrase``, ``identities``,
        ``agent_path``, ``agent_forwarding``, ``config``, ``known_hosts``,
        ``proxy_command``, ``tunnel``, the algorithm/``preferred_auth`` knobs
        and the ``keepalive_*``/``login_timeout`` timeouts. Three friendly
        aliases are also honoured for backward compatibility:
        ``address``/``host``/``hostname`` for the target, ``username``/``user``
        for the login name, and ``key_path`` as a single-key shorthand for
        ``client_keys``. Path-valued options have ``~`` expanded. Any other
        asyncssh.connect kwarg can be supplied via the
        ``asyncssh_connect_kwargs`` mapping, which is merged last and may
        therefore add to or override the options above.

        Raises ``InventoryError`` when the connection -- or its
        ``asyncssh_connect_kwargs`` passthrough -- requests an expressly
        forbidden option such as ``kbdint_auth`` (see ``_FORBIDDEN_OPTIONS``).
        Raises ``NotImplementedError`` when the connection carries no SSH
        address: that is how an inventory entry with no real target (e.g. one
        only ever driven through SimulatedHost) reports that there is nothing
        to connect to, rather than silently resolving the logical host name.
        """
        conn = self.connection
        _reject_forbidden_options(conn)
        address = conn.get("address") or conn.get("host") or conn.get("hostname")
        if not address:
            raise NotImplementedError(
                "cannot establish an SSH connection: the inventory connection "
                "carries no address to connect to"
            )
        kwargs: dict[str, Any] = {}

        username = conn.get("username") or conn.get("user")
        if username:
            kwargs["username"] = username

        # ``client_keys`` under its asyncssh name, or the legacy single-key
        # ``key_path`` shorthand; either way ``~`` is expanded. An explicit
        # ``client_keys=None`` is forwarded verbatim so asyncssh loads no
        # default identities.
        if "client_keys" in conn:
            kwargs["client_keys"] = _expand_paths(conn["client_keys"])
        elif conn.get("key_path"):
            kwargs["client_keys"] = _expand_paths([conn["key_path"]])

        # Curated asyncssh options: a key present in the mapping is forwarded
        # as-is (``~`` expanded for the path-valued ones), including when its
        # value is ``None``.
        for name in _FORWARDED_OPTIONS:
            if name in conn:
                value = conn[name]
                kwargs[name] = _expand_paths(value) if name in _PATH_OPTIONS else value

        # Escape hatch for anything asyncssh supports that is not first-class
        # above; merged last so it can add to or override those options.
        passthrough = conn.get("asyncssh_connect_kwargs")
        if passthrough:
            kwargs.update(passthrough)

        return address, kwargs

    async def connect(self) -> Any:
        """Lazily open (and cache) this host's asyncssh connection.

        A cached connection is handed back only while asyncssh still reports
        it not ``is_closed()``: a transport that died between uses -- a
        server-side restart or a dropped keepalive mid-transaction -- is
        dropped and reopened here, so one connection loss never strands the
        host for the rest of the run (issue #120).

        A transport-level failure -- an ``OSError`` (reset, timeout, host
        unreachable) or an ``asyncssh.Error`` (host-key or authentication
        rejection) -- is wrapped in ``HostConnectionError`` naming this host,
        so callers get one library-specific exception instead of a raw
        asyncssh traceback. The original error is chained as ``__cause__``.
        """
        conn = getattr(self, "_conn", None)
        if conn is not None:
            if not conn.is_closed():
                return conn
            # Dead since the last call: drop it and reopen below. The cached
            # askpass helper paths stay -- they name files on the remote
            # host's disk, which outlive the transport that created them.
            self._conn = None
        import asyncssh  # imported lazily: pytest never connects, so never imports it

        address, kwargs = self._connect_options()
        try:
            self._conn = await asyncssh.connect(address, **kwargs)
        except (OSError, asyncssh.Error) as exc:
            raise HostConnectionError([(self.name, address, exc)]) from exc
        self._conn_address = address
        return self._conn

    async def _run_shell(self, shell: str) -> Any:
        """Run one shell command and return the raw asyncssh result.

        The single transport seam ``run_shell`` and ``run_shell_sudo`` build on.
        ``check`` is left off so the *caller* decides how to treat a non-zero
        exit: fact gathering tolerates it (except exit 127, a missing command),
        the apply path raises ``CommandError``. The result carries
        ``exit_status``, ``stdout`` and ``stderr``.

        The channel's stdin is closed (``DEVNULL``): a non-interactive shell
        must never leave it an open pipe, or a command that reads stdin --
        ``lxc profile create``, ``lxc launch``, ``lxc snapshot`` -- blocks
        forever waiting for input that never comes. ``input=""`` is not a
        substitute: asyncssh only writes EOF for a *truthy* input, so the
        empty string leaves the pipe open too.

        A transport that dropped between ``connect``'s liveness check and
        this write -- asyncssh reports a closed connection as
        ``ConnectionLost`` (an ``OSError``) -- is raised as
        ``HostConnectionError`` naming the host, and the dead connection is
        dropped from the cache so the *next* call reconnects. The failed
        command is deliberately not retried here: it may already have reached
        the remote shell, and replaying a mutating command is worse than
        failing it once (issue #120).
        """
        import asyncssh  # lazy, like connect(): already imported by the time we run

        conn = await self.connect()
        try:
            return await conn.run(shell, check=False, stdin=asyncssh.DEVNULL)
        except (OSError, asyncssh.Error) as exc:
            address = getattr(self, "_conn_address", "?")
            self._conn = None
            raise HostConnectionError([(self.name, address, exc)]) from exc

    async def _run_setup_shell(self, shell: str) -> str:
        """Run an internal setup helper (the askpass script), untraced.

        Askpass setup is plumbing rather than a deploy command: tracing it
        would echo the whole generated helper script at ``-vv``/``-vvv``. The
        non-zero handling matches an unchecked ``run_shell`` -- exit 127
        raises ``CommandNotFoundError``, any other status returns stdout.
        """
        result = await self._run_shell(shell)
        if result.exit_status == 127:
            raise CommandNotFoundError(
                self.name, shell, result.exit_status, result.stderr
            )
        return result.stdout or ""

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        """Run one shell command over SSH and return its stdout as text.

        ``check`` defaults off so fact gathering tolerates a non-zero exit
        (e.g. ``readlink`` on an absent link exits non-zero with empty stdout).
        The apply path passes ``check=True``, so a command that exits non-zero
        raises ``CommandError`` instead of being silently treated as applied.
        Exit 127 is the exception on both paths: it is the shell's
        command-not-found status, so a command the caller relies on is not
        installed and ``CommandNotFoundError`` (a ``CommandError`` subclass)
        is raised regardless of ``check`` -- a missing tool must never parse
        as an empty fact default. A command that deliberately tolerates
        absence guards itself with ``|| true`` (``Which``, ``Last``), masking
        the 127 in the shell before it reaches here.

        A non-zero exit tolerated under ``check=False`` is traced with
        ``CommandTrace.tolerated=True`` so front ends need not render routine
        probe misses as failures at low verbosity; ``check=True`` failures and
        exit 127 raise and are traced with ``tolerated=False``.
        """
        result = await self._run_shell(shell)
        tolerated = not check and result.exit_status not in (0, 127)
        notify_command(self.name, shell, result, tolerated=tolerated)
        if result.exit_status == 127:
            raise CommandNotFoundError(
                self.name, shell, result.exit_status, result.stderr
            )
        if check and result.exit_status != 0:
            raise CommandError(self.name, shell, result.exit_status, result.stderr)
        return result.stdout or ""

    async def run_shell_result(
        self, shell: str, *, tolerated_exit: bool = False
    ) -> Any:
        """Run one shell command and return the raw transport result.

        The unchecked counterpart of ``run_shell``, and the seam actions
        (``reemote.actions``) ride: no exit status is interpreted here -- not
        even 127 -- so the caller receives ``exit_status``, ``stdout`` and
        ``stderr`` exactly as the bespoke command produced them. A connection
        failure still raises ``HostConnectionError`` from ``connect``. The
        returned record is the transport's own (asyncssh's
        ``SSHCompletedProcess``); ``Shell.process`` copies it into the
        library-owned ``Result`` TypedDict so no asyncssh type reaches the
        public API.

        ``tolerated_exit=True`` is for probe callers that absorb non-zero exits
        themselves (e.g. a login-tier MySQL read that re-reads elevated on
        access denied): a non-zero, non-127 exit is then traced with
        ``tolerated=True``. The default ``False`` leaves traces unchanged.
        """
        result = await self._run_shell(shell)
        tolerated = tolerated_exit and result.exit_status not in (0, 127)
        notify_command(self.name, shell, result, tolerated=tolerated)
        return result

    async def _build_privileged_command(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> tuple[str, str]:
        """Build ``(command, safe)`` for an elevated shell (no execution).

        ``command`` is the execution string -- it may carry passwords through
        the askpass helpers -- and ``safe`` is the credential-free rendering
        used in error reports. Shared by ``run_shell_privileged`` (fail-fast,
        stdout-only) and ``run_shell_privileged_result`` (raw result), so the
        escalation construction and its safe rendering can never diverge
        between the two paths.
        """
        sudo_user = self.privilege.get("sudo_user") if sudo else None
        sudo_password = self.privilege.get("sudo_password") if sudo else None
        su_user = self.privilege.get("su_user") if su else None
        su_password = self.privilege.get("su_password") if su else None
        doas_user = self.privilege.get("doas_user") if doas else None

        # Build the innermost escalation first (su), then wrap it with sudo,
        # then with doas, so the applied order is doas -> sudo -> su (doas is
        # the outermost wrapper, su the innermost payload).
        payload = shell
        if su:
            su_askpass = await self._ensure_su_askpass() if su_password else None
            payload = _build_su_command(
                shell,
                su_user=su_user,
                su_password=su_password,
                askpass_path=su_askpass,
            )
        if sudo:
            # An su password turns the payload into a shell pipeline
            # (``... | su ...``). sudo execs its command directly rather than
            # through a shell, so wrap the pipeline in ``sh -c`` to keep it
            # intact and running under sudo's elevation.
            sudo_payload = payload
            if su and su_password:
                sudo_payload = f"sh -c {shlex.quote(payload)}"
            sudo_askpass = (
                await self._ensure_sudo_askpass() if sudo_password else None
            )
            command = _build_sudo_command(
                sudo_payload,
                sudo_user=sudo_user,
                sudo_password=sudo_password,
                askpass_path=sudo_askpass,
            )
        else:
            command = payload
        if doas:
            # doas, like sudo, execs its command directly rather than through a
            # shell. When it is the outermost wrapper around an su-password
            # pipeline -- i.e. no sudo layer already wrapped it in ``sh -c`` --
            # wrap it here so the ``... | su ...`` pipe stays intact under doas.
            doas_payload = command
            if su and su_password and not sudo:
                doas_payload = f"sh -c {shlex.quote(command)}"
            command = _build_doas_command(doas_payload, doas_user=doas_user)

        # The credential-free rendering of the same escalation, for error
        # reports: never the askpass command, which carries a password.
        safe_payload = _build_su_command(shell, su_user=su_user) if su else shell
        safe = (
            _build_sudo_command(safe_payload, sudo_user=sudo_user)
            if sudo
            else safe_payload
        )
        if doas:
            # The credential-free su rendering carries no password pipe, so doas
            # wraps it directly -- no ``sh -c`` needed on the safe path.
            safe = _build_doas_command(safe, doas_user=doas_user)
        return command, safe

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        """Run one shell command elevated with ``doas``, ``sudo`` and/or ``su``.

        Elevation parameters come from this host's inventory ``privilege``
        data, never from the caller. The escalations combine in a fixed order --
        ``doas`` then ``sudo`` then ``su`` -- so ``doas`` is the outermost
        wrapper and ``su`` the innermost payload (``doas -n ... sudo ... su
        <user> -c ...``), matching the order in which the flags are applied.

        ``sudo`` uses ``sudo_user``/``sudo_password`` (see ``run_shell_sudo``);
        ``su`` uses ``su_user``/``su_password`` and runs a *default* (non-login)
        ``su <user> -c``; ``doas`` uses ``doas_user`` and is *passwordless*
        (``doas -n``; see ``run_shell_doas``). ``su`` has no askpass mechanism,
        so with an ``su_password`` the generated helper pipes the password to
        su's stdin; when that pipeline runs under ``sudo`` or ``doas`` it is
        wrapped in ``sh -c`` so the pipe stays intact inside the outer
        escalation (both exec their command directly rather than through a
        shell).

        A non-zero exit raises ``CommandError`` whose command text is the
        credential-free rendering -- never the askpass command, which carries a
        password. When sudo's, su's or doas's output identifies the failure as
        its *own* authentication rejection (a wrong or missing password, a
        denied doas rule, a forbidden run-as user) a ``PrivilegeError`` is
        raised instead, so the caller gets one actionable error naming the host.
        """
        command, safe = await self._build_privileged_command(
            shell, sudo=sudo, su=su, doas=doas
        )
        result = await self._run_shell(command)
        notify_command(self.name, safe, result)
        if result.exit_status != 0:
            failure = CommandError(self.name, safe, result.exit_status, result.stderr)
            if _is_privilege_failure(result.stderr, result.stdout):
                # The escalation never got as far as running the command: the
                # credential (or the run-as target) was rejected. Report it as
                # a privilege failure, keeping the detail reachable as the cause.
                raise PrivilegeError([(self.name, safe, failure)]) from failure
            raise failure
        return result.stdout or ""

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> Any:
        """Run one elevated shell command and return the raw transport result.

        The raw-result variant of ``run_shell_privileged``, and the seam an
        elevated action (``reemote.actions.Shell`` with ``sudo``/``su``/``doas``)
        rides: the escalation is built identically (same
        ``_build_privileged_command``, same askpass helpers, same ``doas`` then
        ``sudo`` then ``su`` order), but the bespoke command's own exit status
        travels back in the result instead of raising ``CommandError`` -- the
        caller decides what a non-zero exit means.

        Library-level failures still raise: a connection failure surfaces as
        ``HostConnectionError`` from ``connect``, and sudo's, su's or doas's
        *own* authentication rejection (a wrong or missing password, a denied
        doas rule, a forbidden run-as user) raises ``PrivilegeError`` with the
        credential-free rendering and the would-be ``CommandError`` as its cause
        -- a rejected credential is never reported as a mere exit status. The
        returned record is the transport's own; ``Shell.process`` copies it into
        the library-owned ``Result`` TypedDict.
        """
        command, safe = await self._build_privileged_command(
            shell, sudo=sudo, su=su, doas=doas
        )
        result = await self._run_shell(command)
        notify_command(self.name, safe, result)
        if result.exit_status != 0 and _is_privilege_failure(
            result.stderr, result.stdout
        ):
            failure = CommandError(self.name, safe, result.exit_status, result.stderr)
            raise PrivilegeError([(self.name, safe, failure)]) from failure
        return result

    async def run_shell_sudo(self, shell: str) -> str:
        """Run one shell command elevated with ``sudo`` and return its stdout.

        A thin wrapper over ``run_shell_privileged`` for the sudo-only case.
        Elevation parameters come from this host's inventory ``privilege``
        data, never from the caller: ``sudo_user`` becomes ``sudo -u <user>``
        (with ``root`` collapsing to a bare ``sudo``), and when
        ``sudo_password`` is set the command runs under ``sudo -A`` with a
        generated askpass helper, so the password is supplied without a TTY and
        never appears in the command text the drivers log. With no password,
        plain passwordless ``sudo`` is used. A non-zero exit raises
        ``CommandError`` (credential-free) or, when sudo reports its *own*
        authentication rejection, ``PrivilegeError``.
        """
        return await self.run_shell_privileged(shell, sudo=True)

    async def run_shell_su(self, shell: str) -> str:
        """Run one shell command elevated with default ``su`` and return stdout.

        A thin wrapper over ``run_shell_privileged`` for the su-only case.
        ``su_user`` becomes ``su <user> -c`` (with ``None``/``root`` collapsing
        to a bare ``su -c``); when ``su_password`` is set the password is piped
        to su's stdin through a generated askpass helper, since su has no
        ``-A`` mechanism. Login shells are not supported. A non-zero exit
        raises ``CommandError`` (credential-free) or, when su reports its *own*
        authentication rejection, ``PrivilegeError``.
        """
        return await self.run_shell_privileged(shell, su=True)

    async def run_shell_doas(self, shell: str) -> str:
        """Run one shell command elevated with ``doas`` and return its stdout.

        A thin wrapper over ``run_shell_privileged`` for the doas-only case.
        ``doas_user`` becomes ``doas -n -u <user>`` (with ``None``/``root``
        collapsing to a bare ``doas -n``). doas is *passwordless* here: ``-n``
        makes it non-interactive (it fails rather than prompts), because doas
        has no askpass mechanism and asyncssh channels offer no TTY, so the host
        must grant the login user a ``permit nopass`` rule in
        ``/etc/doas.conf``. A non-zero exit raises ``CommandError``
        (credential-free) or, when doas reports its *own*
        authorization/authentication rejection, ``PrivilegeError``.
        """
        return await self.run_shell_privileged(shell, doas=True)

    async def privilege_tool_probe(self, tool: str) -> PrivilegeToolState:
        """How ``tool`` answered a non-interactive availability probe.

        The per-tool check ``privilege_method`` runs when the inventory names
        no explicit ``method``. ``sudo`` and ``doas`` are probed with their
        non-interactive form (see ``_PRIVILEGE_PROBES``): exit 0 means the
        tool is installed *and* the login user may elevate with it, exit 127
        -- or a ``not found`` diagnostic -- means the target does not ship it
        at all (the sudo-less Alpine case), and any other non-zero means it is
        installed but refused. The probe rides ``_run_shell`` rather than
        ``run_shell`` precisely so that the 127 reads as ``"absent"`` here
        instead of raising ``CommandNotFoundError``.

        Two cases skip the probe because it would answer wrongly. With a
        ``sudo_password`` configured, ``sudo -n true`` reports the passwordless
        refusal of a sudo that works fine through the askpass path, so sudo is
        taken as usable. And ``su`` has no non-interactive form at all, so it
        is usable exactly when an ``su_password`` is configured to pipe in --
        and otherwise not even present, since probing it would hang.

        A subclass may override this to answer from its own model of the target
        instead of running a shell -- the test framework's ``SimulatedHost``
        does, so the choice is pinned offline.
        """
        if tool == "su":
            return "usable" if self.privilege.get("su_password") else "absent"
        if tool == "sudo" and self.privilege.get("sudo_password"):
            return "usable"
        probe = _PRIVILEGE_PROBES[tool]
        result = await self._run_shell(probe)
        notify_command(self.name, probe, result)
        if result.exit_status == 0:
            return "usable"
        combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        if result.exit_status == 127 or "not found" in combined:
            return "absent"
        return "present"

    async def privilege_method(self) -> str:
        """The escalation tool this host's elevated reads should use.

        Answers with one of ``PRIVILEGE_METHODS``. An explicit
        ``privilege.method`` from the inventory wins outright and is never
        probed -- naming a tool is an instruction, so a host that cannot honour
        it says so when the command actually runs rather than being silently
        second-guessed. Otherwise each tool is probed in preference order with
        ``privilege_tool_probe`` and the first usable one is chosen; when none
        is usable but one is at least installed, that one is chosen anyway, so
        a host whose sudo merely wants a password the inventory does not carry
        still reports ``PrivilegeError`` from the elevated read instead of
        reading as a host with nothing to elevate with.

        The answer is cached on the instance (a non-field attribute, like
        ``_conn``), so a run probes each host at most once however many
        elevated reads it performs; a *negative* answer is cached too, so a
        host with nothing to elevate with reports that consistently instead of
        re-probing on every fact.

        Raises ``InventoryError`` for a ``method`` outside
        ``PRIVILEGE_METHODS``, and ``PrivilegeUnavailableError`` when no tool
        is installed and none was named.
        """
        cached = getattr(self, "_privilege_method", None)
        if cached is not None:
            if not cached:
                raise PrivilegeUnavailableError(self.name, PRIVILEGE_METHODS)
            return cached
        explicit = self.privilege.get("method")
        if explicit is not None:
            if explicit not in PRIVILEGE_METHODS:
                raise InventoryError(
                    f"unknown privilege method {explicit!r} on {self.name}: "
                    f"expected one of {', '.join(PRIVILEGE_METHODS)}"
                )
            tool = explicit
        else:
            tool = ""
            present = ""
            for candidate in PRIVILEGE_METHODS:
                state = await self.privilege_tool_probe(candidate)
                if state == "usable":
                    tool = candidate
                    break
                if state == "present" and not present:
                    present = candidate
            else:
                # Nothing elevates without a prompt. An installed tool still
                # beats giving up: its own refusal surfaces from the elevated
                # read as ``PrivilegeError``, and an inventory password or an
                # askpass helper may yet satisfy it.
                tool = present
        self._privilege_method = tool
        if not tool:
            raise PrivilegeUnavailableError(self.name, PRIVILEGE_METHODS)
        return tool

    async def run_shell_privileged_auto(self, shell: str) -> str:
        """Run one shell command elevated with the tool this host has.

        The host-chosen counterpart of ``run_shell_privileged``, and the one
        every fact's elevated re-read rides: rather than a literal
        ``sudo=True`` -- which aborts with exit 127 on a target shipping no
        sudo -- the tool comes from ``privilege_method``, so an explicit
        inventory ``privilege.method`` wins and otherwise the host is probed
        once for sudo, then doas, then su. Everything past that selection is
        ``run_shell_privileged``'s own behaviour: the run-as user and any
        password come from the inventory, a non-zero exit raises
        ``CommandError`` with the credential-free rendering, and a rejected
        credential raises ``PrivilegeError``.

        Raises ``PrivilegeUnavailableError`` when the host can elevate with
        none of the tools, so a caller treating the elevated read as optional
        can answer "unobservable" instead of failing the run.
        """
        tool = await self.privilege_method()
        if tool == "sudo":
            return await self.run_shell_privileged(shell, sudo=True)
        if tool == "doas":
            return await self.run_shell_privileged(shell, doas=True)
        return await self.run_shell_privileged(shell, su=True)

    async def upload_file(self, src: IO[Any], remote: str) -> None:
        """Copy an IO-like source to ``remote`` on this host via asyncssh's scp.

        The non-shell transport seam ``files.put`` rides: instead of running
        shell text, ``send_command`` dispatches a ``PutCommand`` here, and the
        copy goes over the cached connection's scp protocol as the login user
        (no privilege escalation applies to it).

        ``src`` is a seekable IO-like object, never a path -- reemote
        deliberately supports only the stream form. The stream is rewound
        and read once (a text stream's payload is encoded
        as UTF-8), and because asyncssh's ``scp`` copies between *paths* --
        its source may be a local path or an ``(conn, path)`` tuple, not a
        file-like object -- the bytes are materialized into a temporary local
        file for the copy and removed afterwards. A connection failure still
        surfaces as ``HostConnectionError`` from ``connect``; a failed copy --
        an unwritable destination, a dropped transfer -- raises ``CommandError``
        whose command text is the ``scp <source> -> <remote>`` rendering, with
        no exit status (scp reports an exception, not a shell exit).
        """
        conn = await self.connect()
        import asyncssh  # imported lazily: pytest never connects, so never imports it

        src.seek(0)
        data = src.read()
        if isinstance(data, str):
            data = data.encode("utf-8")
        fd, local = tempfile.mkstemp(prefix="reemote-upload-")
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(data)
            await asyncssh.scp(local, (conn, remote))
        except (OSError, asyncssh.Error) as exc:
            raise CommandError(
                self.name,
                f"scp {getattr(src, 'name', '<stream>')} -> {remote}",
                None,
                str(exc),
            ) from exc
        finally:
            with contextlib.suppress(OSError):
                os.unlink(local)

    async def download_file(self, remote: str, dest: IO[Any]) -> None:
        """Copy ``remote`` on this host into an IO-like destination via scp.

        The mirror of ``upload_file`` and the non-shell transport seam
        ``files.get`` rides: instead of running shell text, ``send_command``
        dispatches a ``GetCommand`` here, and the copy goes over the cached
        connection's scp protocol as the login user (no privilege escalation
        applies to it).

        ``dest`` is a seekable, writable IO-like object, never a path -- the
        mirror of ``upload_file``'s source. Because asyncssh's ``scp`` copies
        between *paths*, the remote file is first fetched into a temporary
        local file, then its bytes are written into ``dest`` (decoded as UTF-8
        for a text stream) and the stream rewound, and the temporary file is
        removed. A connection failure still surfaces as ``HostConnectionError``
        from ``connect``; a failed copy -- an absent or unreadable remote
        source, a dropped transfer -- raises ``CommandError`` whose command
        text is the ``scp <remote> -> <dest>`` rendering, with no exit status
        (scp reports an exception, not a shell exit).
        """
        conn = await self.connect()
        import asyncssh  # imported lazily: pytest never connects, so never imports it

        fd, local = tempfile.mkstemp(prefix="reemote-download-")
        os.close(fd)  # scp writes the destination file itself; only the path matters
        try:
            await asyncssh.scp((conn, remote), local)
            # Read the fetched bytes off the event loop: opening a file is
            # blocking, and Path.read_bytes opens+reads+closes in one call.
            data = await asyncio.to_thread(Path(local).read_bytes)
            dest.seek(0)
            dest.truncate()
            try:
                dest.write(data)
            except TypeError:
                # A text stream rejects bytes; decode as UTF-8 (write_dest_bytes).
                dest.write(data.decode("utf-8"))
            dest.seek(0)
        except (OSError, asyncssh.Error) as exc:
            raise CommandError(
                self.name,
                f"scp {remote} -> {getattr(dest, 'name', '<stream>')}",
                None,
                str(exc),
            ) from exc
        finally:
            with contextlib.suppress(OSError):
                os.unlink(local)

    async def _ensure_sudo_askpass(self) -> str:
        """Create (once) and return the path of this host's sudo askpass helper.

        Writes the static ``_ASKPASS_SETUP`` helper over the connection, caches
        its remote path on the instance (a non-field attribute, like ``_conn``),
        and reuses it for every subsequent elevated command. ``aclose`` removes
        the file. Raises ``RuntimeError`` if the helper could not be created.
        """
        path = getattr(self, "_askpass_path", None)
        if path:
            return path
        path = (await self._run_setup_shell(_ASKPASS_SETUP)).strip()
        if not path:
            raise RuntimeError(f"{self.name}: could not create a sudo askpass helper")
        self._askpass_path = path
        return path

    async def _ensure_su_askpass(self) -> str:
        """Create (once) and return the path of this host's su askpass helper.

        Same shape as ``_ensure_sudo_askpass`` but writes ``_SU_ASKPASS_SETUP``
        (which echoes ``$REEMOTE_SU_PASSWORD``) and caches the path in the
        separate ``_su_askpass_path`` attribute. ``aclose`` removes the file.
        Raises ``RuntimeError`` if the helper could not be created.
        """
        path = getattr(self, "_su_askpass_path", None)
        if path:
            return path
        path = (await self._run_setup_shell(_SU_ASKPASS_SETUP)).strip()
        if not path:
            raise RuntimeError(f"{self.name}: could not create a su askpass helper")
        self._su_askpass_path = path
        return path

    async def aclose(self) -> None:
        """Close the cached connection, removing any askpass helpers first."""
        conn = getattr(self, "_conn", None)
        helpers = (
            getattr(self, "_askpass_path", None),
            getattr(self, "_su_askpass_path", None),
        )
        self._askpass_path = None
        self._su_askpass_path = None
        if conn is not None:
            import asyncssh  # lazy, like connect(): already imported by now

            for path in helpers:
                if not path:
                    continue
                # Best-effort cleanup: a dropped connection must not fail teardown.
                # stdin closed like every other channel (see ``_run_shell``).
                with contextlib.suppress(Exception):
                    await conn.run(
                        f"rm -f {shlex.quote(path)}",
                        check=False,
                        stdin=asyncssh.DEVNULL,
                    )
        if conn is None:
            return
        self._conn = None
        conn.close()
        await conn.wait_closed()


__all__ = [
    "CommandError",
    "CommandNotFoundError",
    "Host",
    "HostConnectionError",
    "InventoryEntry",
    "InventoryError",
    "PrivilegeError",
    "PrivilegeUnavailableError",
    "validate_inventory",
]
