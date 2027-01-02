# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Hosts: the library-side ``Host``, materialized from an inventory entry.
#
# Hosts and their SSH connection information are specified by the user as a
# simple inventory: a list of dictionaries, each describing one host:
#
#     [
#         {"host": "web1",
#          "family": "Ubuntu",
#          "connection": {"key_path": "~/.ssh/id_ed25519"},
#          "tags": ["ubuntu_host", "web"]},
#         {"host": "web2",
#          "family": "RedHat",
#          "connection": {"key_path": "~/.ssh/id_ed25519"},
#          "privilege": {"sudo_user": "deploy"}},
#     ]
#
# ``Host.from_inventory`` materializes one entry into a ``Host`` carrying the
# connection, privilege (and optional extra) data, which the operations
# (``send_command``) and the facts (each ``process``) use to run over asyncssh.
#
# Every entry is validated with pydantic before it is materialized: the
# inventory must be a list of dictionaries and each entry must carry at least
# a ``host`` (its name), a ``family`` (``"RedHat"``, ``"Ubuntu"`` or
# ``"Alpine"``) and a ``connection`` mapping, while ``privilege``, ``tags``
# and ``roles`` are optional and other keys are preserved in ``Host.extra``.
# The removed ``group`` key is refused outright with ``InventoryError``.
#
# A plain ``Host`` owns a lazily-established asyncssh connection built from
# its ``connection`` data: ``connect`` opens it, ``run_shell`` runs one
# command over it, ``upload_file``/``download_file`` copy over scp, and
# ``aclose`` tears it down. The test framework's ``SimulatedHost`` (in
# ``tests/``) overrides the transport seams and never connects.
#
# An entry may also select an alternative transport with
# ``connection.connector``: ``"ssh"`` (the default) builds a plain ``Host``,
# while ``"docker"`` builds ``reemote.connectors.docker.DockerHost``; any
# other value is rejected with ``InventoryError``.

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
    """Raise [`InventoryError`][reemote.hosts.InventoryError] if a forbidden asyncssh option is requested.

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
    execution string -- the drivers log the credential-free [`command_shell`][reemote.drivers.command_shell]
    rendering instead, so it never reaches [`format_log`][reemote.drivers.format_log]. Without a password,
    plain passwordless ``sudo`` is used. ``sudo_user`` becomes
    ``sudo -u <user>`` (shell-quoted), except that ``root`` -- ``sudo``'s own default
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

    ``su`` has no askpass mechanism, so with a ``su_password`` the password
    is piped to su's stdin via a helper command and pipe into ``su ...``,
    where the generated
    helper prints the password; both the helper path and the password are
    shell-quoted. The password lives only in this execution string -- the
    drivers log the credential-free [`command_shell`][reemote.drivers.command_shell] rendering instead, so it
    never reaches [`format_log`][reemote.drivers.format_log]. Without a password, plain ``su`` is used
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
    result can take). A miss is safe: the caller falls back to [`CommandError`][reemote.hosts.CommandError],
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

        Subclasses ``ValueError``. Raised by [`validate_inventory`][reemote.hosts.validate_inventory] (and the
        Docker connector's connection-option checks) for structural errors --
        an inventory that is not a list, an entry that is not a dictionary --
        schema errors wrapped from pydantic's ``ValidationError``, and invalid
        ``connection`` options. Callers get one library-specific exception type
        to catch instead of pydantic internals.

        The message names the structural type mismatch or invalid connector
        option, or embeds pydantic's field report (including entry list positions
        in [`validate_inventory`][reemote.hosts.validate_inventory]); wrapped schema errors chain the pydantic
        ``ValidationError`` as ``__cause__``. Fix the named inventory field, entry
        shape or connector option and validate again.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_privilege_auto.test_an_unknown_inventory_method_is_an_inventory_error
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            Message-only ``ValueError`` subclass with no extra fields of its own.
            ``_validate_entry`` wraps ``InventoryEntry.model_validate`` errors and
            raises this type with ``from exc`` (preserving the pydantic cause), as
            does ``validate_inventory`` via ``InventoryListAdapter`` so list
            positions appear in one report. Also raised directly for unknown
            connectors and forbidden ``connection`` passthrough keys.
    """


class HostConnectionError(RuntimeError):
    """Raised when a connection to one or more hosts cannot be established.

        Subclasses ``RuntimeError``. [`Host.connect`][reemote.hosts.Host.connect] wraps transport failures
        (``OSError`` or ``asyncssh.Error``) here so callers never handle asyncssh
        internals, and ``DockerHost.connect`` reuses it with
        ``transport="docker"``. [`run_prepare`][reemote.drivers.run_prepare] merges concurrent per-host
        failures into one error so a caller catches a single aggregate per
        connection step.

        The message names the unreachable hosts and addresses alongside
        ``transport`` (and ``hint`` when set), never raw transport prose; the
        underlying errors stay in ``failures`` and on ``__cause__``. The read-only
        ``host_names`` property returns the affected host names as a tuple.
        Check host reachability, SSH or Docker service state and credentials, or
        follow the ``hint`` remedy, and retry.

        Attributes:
            failures (tuple[tuple[str, str, BaseException], ...]): Unreachable
                ``(host_name, address, cause)`` triples (accepted as any iterable
                at construction), where ``cause`` is the underlying transport
                exception.
            transport (str): Transport label rendered in the message prefix.
                Defaults to ``"SSH"``.
            hint (str | None): Optional credential-free remedy guidance appended
                on its own line when non-empty. Defaults to ``None``.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_connection_errors.test_connect_wraps_os_error
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``aggregate`` concatenates every error's ``failures``, keeps the first
            error's ``transport`` (``"SSH"`` for an empty input), deduplicates
            non-empty ``hint`` strings in first-seen order joined by newlines, and
            chains the first underlying transport error as ``__cause__``.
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
        """Merge several per-host connection errors into one aggregate.

        Distinct ``hint`` strings survive deduplicated in first-seen order.

        Args:
            errors (Iterable[HostConnectionError]): Per-host errors to merge.

        **Returns:**

        [`HostConnectionError`][reemote.hosts.HostConnectionError] combining all ``failures``, with the first
        underlying transport error chained as ``__cause__``.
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
    """Raised when a command exits non-zero on the real transport.

        Subclasses ``RuntimeError``. The message and fields carry credential-free
        command text (never the askpass string that carries a password). Raised
        for non-zero exits by [`Host.run_shell`][reemote.hosts.Host.run_shell] with ``check=True`` and by
        [`Host.run_shell_privileged`][reemote.hosts.Host.run_shell_privileged] (which raises [`CommandError`][reemote.hosts.CommandError], not its
        subclass, on exit 127), and with ``exit_status=None`` for transport
        failures such as a failed ``scp`` copy. [`Host.run_shell`][reemote.hosts.Host.run_shell] raises
        [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError] on exit 127 even with ``check=False``.

        The message combines the failure label, ``host``, ``exit_status`` and
        ``command``, followed by the stripped ``stderr`` when non-empty. Inspect
        ``stderr`` and ``exit_status`` for the command's own failure reason and
        fix the command, path or permissions; catch [`CommandError`][reemote.hosts.CommandError] around
        tolerant commands if non-zero exits are expected.

        Attributes:
            host (str): Name of the host that ran the command.
            command (str): Credential-free rendering of the command.
            exit_status (int | None): Exit status, or ``None`` for transport
                failures such as a failed scp copy.
            stderr (str): Captured standard error (``""`` when empty).

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_docker_host.test_run_shell_checked_failure_raises_command_error
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``__init__`` stores the four fields (defaulting ``stderr`` to ``""``
            when it is falsy via a plain ``or``) and formats the message
            immediately; it has no ``aggregate`` classmethod of its own (subclasses
            such as ``CommandNotFoundError`` and ``PrivilegeError`` define their
            own aggregation). ``CommandNotFoundError`` subclasses it by overriding
            only ``_summary`` and ``aggregate``.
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

        Subclasses [`CommandError`][reemote.hosts.CommandError] (and therefore ``RuntimeError``), inheriting
        its signature and fields with ``exit_status`` normally ``127``. Raised by
        [`Host.run_shell`][reemote.hosts.Host.run_shell] for any exit 127 even with ``check=False`` so a fact
        never parses missing-command output as a default; some facts also raise
        it explicitly from a ``127``-style probe failure with custom ``stderr``.

        The message uses the ``command not found`` summary on ``host`` with the
        command text. Install the missing tool on the target or guard tolerant
        shell reads with ``command -v <tool> || true`` to mask exit 127. Fact
        gathering merges concurrent per-host instances into one aggregate.

        Attributes:
            host (str): Name of the host that lacked the command (comma-separated
                host names when merged by ``aggregate``).
            command (str): Credential-free rendering of the command that exited
                ``127`` (the first error's command when merged).
            exit_status (int | None): Exit status of the failed command, ``127``
                on [`Host.run_shell`][reemote.hosts.Host.run_shell] exit-127 paths.
            stderr (str): Captured standard error, typically the shell's
                ``command not found`` text or the probe's own detail.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_docker_host.test_run_shell_exit_127_raises_command_not_found
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``aggregate`` returns the single error unchanged when given one;
            otherwise it joins ``host`` values with ``", "``, takes ``command``,
            ``exit_status`` and ``stderr`` from the first error and chains that
            first error as ``__cause__``.
    """

    _summary = "command not found"

    @classmethod
    def aggregate(
        cls, errors: Iterable["CommandNotFoundError"]
    ) -> "CommandNotFoundError":
        """Merge several per-host errors into one naming every affected host.

        Args:
            errors (Iterable[CommandNotFoundError]): Per-host errors to merge.

        **Returns:**

        The single error unchanged when given one; otherwise a merged error
        listing every host in ``host`` (rendered as
        ``command not found on web1, web2 (exit 127): <command>``) with the first
        error's command, exit status and stderr, chained as ``__cause__``.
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

        Subclasses ``RuntimeError``. Raised for sudo's, su's and doas's *own*
        authentication or authorization rejections (wrong or missing password,
        denied rule, forbidden run-as user) instead of a generic [`CommandError`][reemote.hosts.CommandError].
        [`run_apply`][reemote.drivers.run_apply] merges concurrent per-host rejections into one instance.

        The message names only the affected host count and host names, keeping
        credentials and retry noise out of the text; the rejected commands and
        underlying errors live in ``failures`` and ``__cause__``. The read-only
        ``host_names`` property returns the affected host names as a tuple. Set
        the correct privilege password in inventory or grant the login user the
        required sudo/doas rule or run-as permission.

        Attributes:
            failures (tuple[tuple[str, str, BaseException], ...]): Triples of
                ``(host_name, command, cause)`` (accepted as any iterable at
                construction), where ``command`` is credential-free and ``cause``
                is the underlying [`CommandError`][reemote.hosts.CommandError] rejection.

        Examples:
            ::: examples.core.actions.action_shell_sudo.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_privilege_errors.test_rejected_sudo_password_raises_privilege_error
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``aggregate`` concatenates every collected error's ``failures`` into
            a fresh tuple and chains the first triple's ``cause`` as ``__cause__``
            when non-empty.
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
        """Merge several per-host errors into one naming every failed host.

        Args:
            errors (Iterable[PrivilegeError]): Per-host errors to merge.

        **Returns:**

        [`PrivilegeError`][reemote.hosts.PrivilegeError] combining all ``failures``, with the first
        underlying cause chained as ``__cause__``.
        """
        failures = [failure for error in errors for failure in error.failures]
        merged = cls(failures)
        # Keep the first underlying failure reachable for diagnosis.
        if failures:
            merged.__cause__ = failures[0][2]
        return merged


class PrivilegeUnavailableError(RuntimeError):
    """Raised when a host ships no escalation tool an elevated read can use.

        Subclasses ``RuntimeError``, deliberately not [`CommandError`][reemote.hosts.CommandError]: no command
        ran under escalation, so there is no exit status. [`Host.privilege_method`][reemote.hosts.Host.privilege_method]
        (and [`Host.run_shell_privileged_auto`][reemote.hosts.Host.run_shell_privileged_auto], which calls it) raises it when
        inventory sets no explicit ``privilege.method`` and probing ``sudo``,
        ``doas`` and ``su`` finds no tool that is ``"usable"`` or ``"present"``.

        A tool reported ``"present"`` (installed, though refusing the
        non-interactive probe) is selected as a fallback anyway, and its refusal
        surfaces later as [`PrivilegeError`][reemote.hosts.PrivilegeError] -- not here. Facts with optional
        elevated re-reads catch this error to report "unobservable" instead of
        aborting. The message names the host and the probed tools. Install
        ``sudo`` or ``doas`` on the target, set ``privilege.method`` to an
        available tool, or supply ``sudo_password`` / ``su_password``.

        Attributes:
            host (str): Name of the host with no usable escalation tool.
            tried (tuple[str, ...]): Tools considered, in preference order
                (accepted as any iterable at construction, stored as a tuple).

        Examples:
            ::: examples.core.privilege.privilege_combined.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_privilege_auto.test_a_host_with_nothing_to_elevate_with_says_so
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``su`` is never shell-probed (a bare ``su`` would block on a password
            prompt) and probes as ``"absent"`` unless ``su_password`` is set.
            ``privilege_method`` caches a negative result as an empty string on
            ``self._privilege_method`` so later calls raise a fresh
            [`PrivilegeUnavailableError`][reemote.hosts.PrivilegeUnavailableError] without re-probing.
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

        ``family`` and ``tags`` are static classifiers a deploy script branches on
        before reading facts. ``connection`` may be empty for a host driven only
        through a simulated host. Any extra keys are allowed and preserved in
        ``model_extra`` (folded into ``Host.extra`` by [`Host.from_inventory`][reemote.hosts.Host.from_inventory]);
        ``roles`` is a claimed field and never lands in ``model_extra``.

        Attributes:
            host (str): Host name.
            family (Literal["RedHat", "Ubuntu", "Alpine"]): OS distribution family.
            connection (dict[str, Any]): Connection and SSH transport options.
            privilege (dict[str, Any]): Privilege escalation settings. Defaults
                to an empty dict.
            tags (list[str]): Unordered string labels. Defaults to an empty list.
            roles (dict[str, dict[str, Any]]): Role name to bare field-name
                variables mapping read by [`reemote.rolevars.resolve_vars`][reemote.rolevars.resolve_vars].
                Defaults to an empty dict.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.modules.dnf.test_dnf.test_validate_inventory_accepts_a_wellformed_inventory
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            Configured with ``extra="allow"``. The ``_reject_removed_keys``
            before-validator refuses removed keys (``_REMOVED_ENTRY_KEYS``,
            currently ``group``) with a ``ValueError`` before field validation;
            ``_validate_entry`` and [`validate_inventory`][reemote.hosts.validate_inventory] wrap pydantic's
            ``ValidationError`` as [`InventoryError`][reemote.hosts.InventoryError].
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
        read. The pydantic ``ValidationError`` is wrapped as [`InventoryError`][reemote.hosts.InventoryError]
        by ``_validate_entry`` and [`validate_inventory`][reemote.hosts.validate_inventory].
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
    """Validate one inventory entry, raising [`InventoryError`][reemote.hosts.InventoryError] if invalid.

    Used by [`Host.from_inventory`][reemote.hosts.Host.from_inventory] for the single-entry path; whole
    inventories go through [`validate_inventory`][reemote.hosts.validate_inventory] (and its ``TypeAdapter``).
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
    """Validate a whole inventory up front before any host connects.

        [`drivers.run`][reemote.drivers.run] calls this before materializing any host.

        Args:
            inventory (Any): Candidate inventory; must be a list of dicts.

        **Returns:**

        `list[`[`InventoryEntry`][reemote.hosts.InventoryEntry]`]` in input order.

        Raises:
            InventoryError: If ``inventory`` is not a list or any entry fails
                schema validation (not a dict, missing a required key, wrong
                type, or carrying a removed key). The wrapped pydantic error
                identifies each offending entry by list index.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.modules.dnf.test_dnf.test_validate_inventory_reports_the_offending_entry_index
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            Validates through ``InventoryListAdapter`` (a ``TypeAdapter`` for
            `list[`[`InventoryEntry`][reemote.hosts.InventoryEntry]`]`) in one call so pydantic reports every bad
            entry rather than stopping at the first.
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

        Privilege parameters always come from this host's ``privilege`` mapping,
        never from an operation: an operation can ask to elevate but cannot
        choose the run-as user. When ``doas``, ``sudo`` and ``su`` flags are
        combined, escalation wrappers apply in the fixed order ``doas`` then
        ``sudo`` then ``su`` (``doas`` outermost, ``su`` innermost).

        Attributes:
            name (str): Host name (``str(host)`` returns it).
            family (str | None): OS family (``"RedHat"``, ``"Ubuntu"`` or
                ``"Alpine"``), a static classifier for branching. Required by the
                inventory schema, so ``None`` only on a directly built host.
                Defaults to ``None``.
            connection (dict): Connection and transport settings. Accepts address
                aliases ``address``/``host``/``hostname``, user aliases
                ``username``/``user``, ``client_keys`` (or ``key_path`` shorthand),
                a curated set of asyncssh options (``port``, ``password``,
                ``passphrase``, ``identities``, ``agent_path``, ``agent_forwarding``,
                ``config``, ``known_hosts``, ``proxy_command``, ``tunnel``,
                ``*_algs``, ``preferred_auth``, ``login_timeout``, ``keepalive_*``)
                and ``asyncssh_connect_kwargs`` (merged last). Path values have
                ``~`` expanded; an explicit ``None`` is forwarded verbatim (e.g.
                ``known_hosts=None`` disables host key checking). ``kbdint_auth``
                is forbidden and raises [`InventoryError`][reemote.hosts.InventoryError]. ``connector`` selects
                ``"ssh"`` (default) or ``"docker"`` in ``from_inventory``.
                Defaults to an empty dict.
            privilege (dict): Elevation settings: ``sudo_user``/``sudo_password``
                (``sudo -u`` and ``sudo -A`` askpass; ``sudo_user="root"`` collapses
                to bare ``sudo``), ``su_user``/``su_password`` (non-login
                ``su <user> -c`` with password piped to stdin; ``None``/``"root"``
                collapses to ``su -c``), ``doas_user`` (passwordless ``doas -n``
                requiring ``permit nopass``; no ``doas_password`` key exists), and
                ``method`` (``"sudo"``, ``"doas"`` or ``"su"``, choosing the tool
                for host-chosen elevated reads such as
                ``run_shell_privileged_auto`` only, never for an operation's
                ``sudo=``/``su=``/``doas=`` flags). Defaults to an empty dict.
            tags (list[str]): Unordered static string labels for branching.
                Defaults to an empty list.
            roles (dict): Role name to bare field-name variables mapping bound by
                [`reemote.rolevars.resolve_vars`][reemote.rolevars.resolve_vars]. Defaults to an empty dict.
            extra (dict): Unrecognised top-level inventory keys, preserved.
                Defaults to an empty dict.

        Examples:
            ::: examples.core.actions.action_shell.main
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

            ::: tests.core.test_docker_host.test_from_inventory_dispatches_docker
                options:
                  show_root_heading: false
                  show_root_toc_entry: false
                  show_source: true
                  show_signature: false
                  show_docstring_description: false
                  show_docstring_parameters: false
                  show_docstring_other_parameters: false
                  show_docstring_returns: false
                  show_docstring_raises: false
                  show_docstring_warns: false
                  show_docstring_examples: false
                  show_docstring_attributes: false

        Note: Implementation details
            ``_connect_options`` builds ``(address, kwargs)`` for
            ``asyncssh.connect`` from ``_FORWARDED_OPTIONS``, ``client_keys`` (or
            ``key_path`` wrapped in a one-element list) and
            ``asyncssh_connect_kwargs``, rejecting ``_FORBIDDEN_OPTIONS`` in both
            ``connection`` and the passthrough. A connection is opened lazily on
            first use and cached in ``_conn`` (a non-field attribute); simulated
            subclasses override the transport seams and never connect.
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
        """Build a host from one inventory dictionary.

            Only the plain [`Host`][reemote.hosts.Host] factory dispatches on ``connection.connector``;
            subclass factories (such as ``SimulatedHost.from_inventory``) always
            build their own class.

            Args:
                entry (dict): Inventory entry carrying ``host``, ``family`` and
                    ``connection`` plus optional fields and extra keys.

            **Returns:**

            A [`Host`][reemote.hosts.Host] (or ``DockerHost`` when ``connection.connector`` is
            ``"docker"`` on a plain [`Host`][reemote.hosts.Host] call).

            Raises:
                InventoryError: If the entry fails [`InventoryEntry`][reemote.hosts.InventoryEntry] validation
                    (including the removed ``group`` key), or ``connector`` is
                    neither ``"ssh"`` nor ``"docker"``, or the docker connection
                    fails its own validation.

            Examples:
                ::: examples.core.actions.action_shell.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.modules.dnf.test_dnf.test_host_from_inventory_maps_known_and_extra_keys
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Extra keys come from ``validated.model_extra`` and each field is
                copied into fresh containers. ``DockerHost`` and
                ``validate_docker_connection`` are imported lazily so SSH-only
                runs never import the docker connector.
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

        Raises [`InventoryError`][reemote.hosts.InventoryError] when the connection -- or its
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
            host for the rest of the run. Cached askpass helper paths are kept
            across reconnects because they live on the remote host's disk.

            **Returns:**

            The live ``asyncssh.SSHClientConnection`` (coroutine result).

            Raises:
                HostConnectionError: On an ``OSError`` or ``asyncssh.Error``
                    during connect, chained as ``__cause__``.
                InventoryError: If ``connection`` (or its passthrough) requests
                    a forbidden option such as ``kbdint_auth``.
                NotImplementedError: If ``connection`` carries no address.

            Examples:
                ::: examples.core.actions.action_wait_for_connection.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_connection_errors.test_connect_hands_back_an_active_cached_connection
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Reads ``_conn`` via ``getattr`` (non-field cache attribute) and
                checks ``conn.is_closed()`` before reusing it; a closed transport
                resets ``self._conn = None`` while keeping cached askpass helper
                paths. ``asyncssh`` is imported lazily inside the method so
                offline tests never import it. ``_connect_options()`` runs before
                the ``try`` block, so option/address ``InventoryError`` and
                ``NotImplementedError`` are not wrapped into ``HostConnectionError``.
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
        the apply path raises [`CommandError`][reemote.hosts.CommandError]. The result carries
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
        [`HostConnectionError`][reemote.hosts.HostConnectionError] naming the host, and the dead connection is
        dropped from the cache so the *next* call reconnects. The failed
        command is deliberately not retried here: it may already have reached
        the remote shell, and replaying a mutating command is worse than
        failing it once.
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
        raises [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError], any other status returns stdout.
        """
        result = await self._run_shell(shell)
        if result.exit_status == 127:
            raise CommandNotFoundError(
                self.name, shell, result.exit_status, result.stderr
            )
        return result.stdout or ""

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        """Run one shell command over SSH and return its stdout as text.

            ``check=False`` lets facts tolerate ordinary non-zero exits (such as
            ``readlink`` on a missing link), while ``check=True`` fails fast on
            apply commands. Exit 127 is never tolerated: guard absent-tool probes
            in shell (``|| true``) to mask 127.

            Args:
                shell (str): Shell command text to run.
                check (bool, optional): Raise [`CommandError`][reemote.hosts.CommandError] on non-zero exits.
                    Defaults to ``False``.

            **Returns:**

            Captured stdout as text (``""`` when empty).

            Raises:
                CommandNotFoundError: On exit 127, regardless of ``check``.
                CommandError: On other non-zero exits when ``check`` is ``True``.
                HostConnectionError: If the connection cannot be opened or drops
                    mid-command.

            Examples:
                ::: examples.core.privilege.privilege_su.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_transport_stdin.test_run_shell_closes_channel_stdin
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Non-zero exits tolerated under ``check=False`` are traced with
                ``tolerated=True``; ``check=True`` failures and exit 127 raise and
                are traced with ``tolerated=False``.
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

            Unchecked counterpart of ``run_shell`` used by actions: no exit status
            is interpreted, not even 127, so the caller decides what non-zero
            means.

            Args:
                shell (str): Shell command text to run.
                tolerated_exit (bool, optional): Trace non-zero, non-127 exits as
                    tolerated rather than failed. Defaults to ``False``.

            **Returns:**

            The transport completion record exposing ``exit_status``, ``stdout``
            and ``stderr`` (``Shell.process`` copies it into a [`Result`](actions.md)).

            Raises:
                HostConnectionError: If the connection cannot be opened or drops
                    mid-command.

            Examples:
                ::: examples.core.privilege.privilege_su.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_transport_stdin.test_run_shell_result_closes_channel_stdin
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Delegates to ``_run_shell`` (which passes ``check=False`` and
                ``stdin=asyncssh.DEVNULL`` and maps transport drops to
                ``HostConnectionError``) and returns its completion record
                untouched. ``tolerated`` affects only the ``notify_command`` trace
                flag: even with ``tolerated_exit=True`` an exit 127 is traced as
                not tolerated, and nothing raises on the exit status.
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

            Run-as users and passwords come from ``self.privilege`` (see
            ``privilege`` attribute). Unlike ``run_shell``, exit 127 here is a
            plain [`CommandError`][reemote.hosts.CommandError], not [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError].

            Args:
                shell (str): Shell command text to run elevated.
                sudo (bool, optional): Wrap with ``sudo``. Defaults to ``False``.
                su (bool, optional): Wrap with default (non-login) ``su``.
                    Defaults to ``False``.
                doas (bool, optional): Wrap with passwordless ``doas -n``.
                    Defaults to ``False``.

            **Returns:**

            Captured stdout as text (``""`` when empty).

            Raises:
                CommandError: On any non-zero exit (including 127) that is not an
                    escalation auth rejection; ``command`` is credential-free.
                PrivilegeError: When sudo, su or doas rejects authentication or
                    authorization.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_combined.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_docker_host.test_privileged_shell_elevates_inside_the_container
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                ``_build_privileged_command`` wraps ``su`` inside ``sudo`` inside
                ``doas``. A password-backed ``su`` forms a ``helper | su`` stdin
                pipeline; when nested under ``sudo`` or ``doas`` it is wrapped in
                ``sh -c`` because those exec their command without a shell.
                Passwords reach the wire only via ``REEMOTE_*_PASSWORD`` env vars
                read by generated askpass helpers, never in ``command``.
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

            Raw-result counterpart of ``run_shell_privileged``: the escalation is
            built identically, but the command's own non-zero exit (including 127)
            is returned rather than raised. Used by elevated action execution.

            Args:
                shell (str): Shell command text to run elevated.
                sudo (bool, optional): Wrap with ``sudo``. Defaults to ``False``.
                su (bool, optional): Wrap with ``su``. Defaults to ``False``.
                doas (bool, optional): Wrap with ``doas -n``. Defaults to ``False``.

            **Returns:**

            The transport completion record exposing ``exit_status``, ``stdout``
            and ``stderr``.

            Raises:
                PrivilegeError: When sudo, su or doas rejects authentication or
                    authorization (even when checking the exit status yourself).
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_su.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_command_trace.test_privileged_command_trace_is_credential_free
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Shares ``_build_privileged_command`` with ``run_shell_privileged``
                so ``command`` (executed) and ``safe`` (credential-free) never
                diverge; only ``safe`` is passed to ``notify_command`` and into
                error objects. On non-zero exit it runs
                ``_is_privilege_failure(stderr, stdout)`` and wraps an inner
                ``CommandError`` inside ``PrivilegeError`` chained with ``from``.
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

            Thin wrapper for ``run_shell_privileged(shell, sudo=True)``:
            ``sudo_user`` adds ``-u <user>`` and ``sudo_password`` runs ``sudo -A``
            with an askpass helper; without a password, passwordless ``sudo``
            is assumed.

            Args:
                shell (str): Shell command text to run under ``sudo``.

            **Returns:**

            Captured stdout as text.

            Raises:
                CommandError: On non-zero exit (credential-free rendering).
                PrivilegeError: On sudo's own authentication rejection.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.actions.action_shell_sudo.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.modules.dnf.test_dnf.test_run_shell_sudo_uses_askpass_when_password_configured
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Adds no escalation logic of its own beyond the single keyword
                ``sudo=True``; ``sudo_user`` and ``sudo_password`` lookup, askpass
                helper creation, safe rendering and exit handling all live in
                ``run_shell_privileged``.
        """
        return await self.run_shell_privileged(shell, sudo=True)

    async def run_shell_su(self, shell: str) -> str:
        """Run one shell command elevated with default ``su`` and return stdout.

            Thin wrapper for ``run_shell_privileged(shell, su=True)``:
            non-login ``su <su_user> -c`` (``None``/``"root"`` collapses to
            ``su -c``); ``su_password`` is piped to su's stdin via a helper.
            Without ``su_password``, the login user must already be able to run
            ``su`` non-interactively.

            Args:
                shell (str): Shell command text to run under ``su``.

            **Returns:**

            Captured stdout as text.

            Raises:
                CommandError: On non-zero exit (credential-free rendering).
                PrivilegeError: On su's own authentication rejection.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_su.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.modules.dnf.test_dnf.test_run_shell_su_uses_askpass_when_password_configured
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Adds no escalation logic of its own beyond the single keyword
                ``su=True``; ``su_user`` and ``su_password`` lookup, ``su`` askpass
                helper creation, safe rendering and exit handling all live in
                ``run_shell_privileged``.
        """
        return await self.run_shell_privileged(shell, su=True)

    async def run_shell_doas(self, shell: str) -> str:
        """Run one shell command elevated with ``doas`` and return its stdout.

            Thin wrapper for ``run_shell_privileged(shell, doas=True)``:
            passwordless ``doas -n`` (``doas_user`` adds ``-u <user>`` unless
            ``None``/``"root"``). Always non-interactive, so ``/etc/doas.conf``
            must grant the login user ``permit nopass``.

            Args:
                shell (str): Shell command text to run under ``doas``.

            **Returns:**

            Captured stdout as text.

            Raises:
                CommandError: On non-zero exit (credential-free rendering).
                PrivilegeError: On doas's own authorization rejection.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_doas.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.modules.dnf.test_dnf.test_run_shell_doas_is_passwordless_and_needs_no_askpass_helper
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Adds no escalation logic of its own beyond the single keyword
                ``doas=True``; ``doas_user`` lookup, non-interactive ``doas -n``
                assembly, safe rendering and exit handling all live in
                ``run_shell_privileged`` (``doas`` is passwordless so it never
                creates an askpass helper).
        """
        return await self.run_shell_privileged(shell, doas=True)

    async def privilege_tool_probe(self, tool: str) -> PrivilegeToolState:
        """Probe whether an escalation tool can elevate non-interactively.

            Used by ``privilege_method`` when ``privilege.method`` is unset.

            Args:
                tool (str): ``"sudo"``, ``"doas"`` or ``"su"``.

            **Returns:**

            ``PrivilegeToolState`` (``str``): ``"usable"`` (exit 0, or
            ``sudo_password`` configured for ``sudo``, or ``su_password``
            configured for ``su``), ``"absent"`` (exit 127 or ``not found``
            output, or ``su`` without ``su_password``), or ``"present"`` (other
            non-zero exit: installed but refused the non-interactive probe).

            Raises:
                KeyError: If ``tool`` is not one of the three supported names.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_combined.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_command_trace.test_privilege_tool_probe_traces_its_probe_command
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                ``sudo`` and ``doas`` run ``sudo -n true`` / ``doas -n true`` from
                ``_PRIVILEGE_PROBES`` via ``_run_shell`` so exit 127 reads as
                ``"absent"`` instead of raising [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError].
                ``sudo_password`` skips ``sudo -n`` (which would report refusal
                even though askpass works). ``su`` is never shell-probed because
                a bare ``su`` would block on a password prompt. Subclasses such as
                ``SimulatedHost`` may override to answer from their model.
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
        """Select the escalation tool for this host's elevated reads.

            An explicit ``privilege.method`` wins without probing (a host that
            cannot honour it fails when running the command). Otherwise tools in
            ``PRIVILEGE_METHODS`` (``"sudo"``, ``"doas"``, ``"su"``) are probed in
            preference order: the first ``"usable"`` wins, falling back to the
            first ``"present"`` so an installed tool's own refusal surfaces as
            [`PrivilegeError`][reemote.hosts.PrivilegeError].

            **Returns:**

            ``str`` -- ``"sudo"``, ``"doas"`` or ``"su"``.

            Raises:
                InventoryError: If ``privilege.method`` is not one of
                    ``PRIVILEGE_METHODS``.
                PrivilegeUnavailableError: If no tool is ``"usable"`` or
                    ``"present"`` and none was named.
                HostConnectionError: If a probe fails at the connection level.

            Examples:
                ::: examples.core.privilege.privilege_combined.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_privilege_auto.test_an_explicit_method_overrides_the_simulated_seam
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Both the chosen tool and a negative result are cached on
                ``self._privilege_method`` so a host is probed at most once per
                instance; a cached negative raises a fresh
                [`PrivilegeUnavailableError`][reemote.hosts.PrivilegeUnavailableError] without re-probing.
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
        """Run one shell command elevated with the host's chosen tool.

            Selects the tool with ``privilege_method()`` (rather than a hardcoded
            ``sudo=True`` that fails on sudo-less hosts) and delegates to
            ``run_shell_privileged``.

            Args:
                shell (str): Shell command text to run elevated.

            **Returns:**

            Captured stdout as text.

            Raises:
                PrivilegeUnavailableError: When the host has no elevation tool;
                    callers treating the read as optional catch this to report
                    "unobservable".
                InventoryError: If ``privilege.method`` is invalid.
                CommandError: On non-zero exit (credential-free rendering).
                PrivilegeError: On an escalation credential rejection.
                HostConnectionError: If the connection fails.

            Examples:
                ::: examples.core.privilege.privilege_combined.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_privilege_auto.test_a_sudo_less_host_renders_the_elevated_read_through_doas
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                One delegation hop per tool after ``await self.privilege_method()``
                (itself cached on ``self._privilege_method``): ``sudo`` and
                ``doas`` match explicit branches, and the trailing fallback branch
                maps ``"su"`` to ``su=True``. Only one tool flag is ever set.
        """
        tool = await self.privilege_method()
        if tool == "sudo":
            return await self.run_shell_privileged(shell, sudo=True)
        if tool == "doas":
            return await self.run_shell_privileged(shell, doas=True)
        return await self.run_shell_privileged(shell, su=True)

    async def upload_file(self, src: IO[Any], remote: str) -> None:
        """Copy an IO-like source to ``remote`` on this host via scp.

            Copies as the login user over the cached connection; privilege
            escalation never applies to transfers. Used for put-style transfers.

            Args:
                src (IO[Any]): Seekable IO-like stream (never a path string).
                    Rewound and read once; text payloads are UTF-8 encoded.
                remote (str): Destination path on the host.

            **Returns:**

            ``None``.

            Raises:
                HostConnectionError: If the connection fails.
                NotImplementedError: If ``connection`` carries no address.
                CommandError: If the scp copy fails, with ``exit_status=None`` and
                    command text ``scp <source> -> <remote>``.

            Examples:
                ::: examples.core.waves.checkpoint_handler.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_docker_host.test_upload_file_copies_bytes_and_cleans_up
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Because ``asyncssh.scp`` copies between paths, the stream bytes
                are staged in a temporary local file removed in ``finally``.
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

            Mirror of ``upload_file``: copies as the login user over the cached
            connection with no privilege escalation.

            Args:
                remote (str): Source path on the host.
                dest (IO[Any]): Seekable, writable IO-like stream (never a path
                    string). Truncated and written with bytes (or UTF-8 text on
                    ``TypeError``), then rewound with ``seek(0)``.

            **Returns:**

            ``None``.

            Raises:
                HostConnectionError: If the connection fails.
                NotImplementedError: If ``connection`` carries no address.
                CommandError: If the scp copy or write fails, with
                    ``exit_status=None`` and command text ``scp <remote> -> <dest>``.

            Examples:
                ::: examples.core.waves.control_fetch.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_docker_host.test_download_file_fills_bytes_and_text_destinations
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                The remote file is fetched into a temporary local file (removed
                in ``finally``) and read off the event loop via
                ``asyncio.to_thread``.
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
        """Close the cached connection, removing askpass helpers first.

            Best-effort removal of cached sudo/su askpass helpers (errors
            suppressed) precedes closing and awaiting the connection; cached
            connection and helper paths are reset. Safe no-op when the host
            never connected.

            **Returns:**

            ``None``.

            Examples:
                ::: examples.core.actions.deploy_action_deploy.main
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

                ::: tests.core.test_transport_stdin.test_aclose_cleanup_closes_channel_stdin
                    options:
                      show_root_heading: false
                      show_root_toc_entry: false
                      show_source: true
                      show_signature: false
                      show_docstring_description: false
                      show_docstring_parameters: false
                      show_docstring_other_parameters: false
                      show_docstring_returns: false
                      show_docstring_raises: false
                      show_docstring_warns: false
                      show_docstring_examples: false
                      show_docstring_attributes: false

            Note: Implementation details
                Nulls ``_askpass_path`` and ``_su_askpass_path`` before attempting
                remote cleanup so a failed removal cannot leave stale cached
                paths behind. Each ``rm -f`` runs directly on ``conn.run`` (not
                ``_run_shell``) with ``check=False`` and ``DEVNULL`` stdin inside
                ``contextlib.suppress(Exception)``. ``_conn`` is set to ``None``
                before ``conn.close()`` and ``await conn.wait_closed()``.
        """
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
