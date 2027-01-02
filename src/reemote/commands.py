# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Command descriptors.
#
# Operations yield command descriptors, not strings, so the driver can
# distinguish command types and handle them appropriately. Descriptors stay
# dumb; the *driver* maps them onto host actions via ``send_command``.
#
# This module holds the base ``Command``, the raw ``StringCommand``, the
# ``TransferCommand`` base for descriptors that copy bytes over the connection
# instead of running shell text, and the ``WaitCommand`` base for descriptors
# that poll the host until a condition holds; concrete typed descriptors live
# beside the operations that yield them (``modules.dnf.dnf``,
# ``modules.files.files``, ``modules.server.server``).

from dataclasses import dataclass

from .hosts import Host


@dataclass(frozen=True)
class Command:
    """Base class for all command descriptors.

        Subclasses are frozen dataclasses yielded by operations and dispatched
        by [`send_command`][reemote.drivers.send_command]. Plain [`Command`][reemote.commands.Command] instances with no ``shell`` method
        render through ``str(cmd)``.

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

            ::: tests.modules.zfs.test_zfs.test_unknown_descriptor_remains_a_hard_error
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
            A fieldless frozen dataclass, so subclasses inherit value equality
            and hashing. ``send_command`` checks ``execute_command`` first, then
            dispatches with ``isinstance`` on ``TransferCommand`` and
            ``WaitCommand`` and treats every other subclass as shell text;
            ``command_shell`` calls ``cmd.shell()`` when defined and falls back
            to ``str(cmd)`` for a bare ``Command``. Keeping the base here lets
            ``drivers`` import it without importing a namespace module.
    """


@dataclass(frozen=True)
class StringCommand(Command):
    """A raw shell command descriptor yielding ``command`` verbatim.

        ``shell`` returns ``command`` unchanged so [`send_command`][reemote.drivers.send_command] and
        [`command_shell`][reemote.drivers.command_shell] execute the exact text rather than a dataclass repr.

        Attributes:
            command (str): The raw shell command text, without ``env`` or
                escalation wrappers (the driver adds those).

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

            ::: tests.core.test_commands.test_shell_returns_the_raw_text_verbatim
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
            Not a ``TransferCommand`` or ``WaitCommand``, so ``send_command``
            routes it down the shell path and ``command_shell`` applies both the
            ``env`` prefix and the escalation wrappers to ``shell()``'s return
            value.
    """

    command: str

    def shell(self) -> str:
        """The raw shell text, verbatim -- the descriptor *is* the command line.

        Without this, [`command_shell`][reemote.drivers.command_shell] would fall back to ``str(cmd)`` (the
        dataclass repr) and the transport would run that repr as shell text.
        """
        return self.command


@dataclass(frozen=True)
class TransferCommand(Command):
    """Base for descriptors that transfer bytes rather than run shell text.

        A transfer has no ``shell()`` rendering and copies over the host's own
        transport via ``transfer`` (asyncssh's scp as the login user). Because no
        command runs, both ``env`` and the ``sudo``/``su``/``doas`` flags are
        ignored: [`send_command`][reemote.drivers.send_command] never elevates a transfer and [`command_shell`][reemote.drivers.command_shell]
        returns its rendering with no ``env`` or escalation prefix. Subclasses
        must override ``transfer``.

        Examples:
            ::: examples.core.waves.barrier_fact.main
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

            ::: tests.core.test_files_put.test_send_command_dispatches_transfer_to_upload_file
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
            [`send_command`][reemote.drivers.send_command] dispatches on this base with ``isinstance`` and awaits
            ``cmd.transfer(host)``. The base lives in ``commands`` rather than
            beside concrete descriptors so ``drivers`` can dispatch on it without
            importing a namespace module (which would import ``core`` back).
    """

    async def transfer(self, host: Host) -> None:
        """Perform the transfer against ``host``; subclasses must override.

        Args:
            host (Host): Host whose open transport carries the copy.

        **Returns:**

        ``None``.

        Raises:
            NotImplementedError: Always on [`TransferCommand`][reemote.commands.TransferCommand] itself.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not implement transfer()"
        )


class WaitTimeoutError(RuntimeError):
    """Raised when a [`WaitCommand`][reemote.commands.WaitCommand] condition is not met within its timeout.

        Subclasses ``RuntimeError``. Raised by [`WaitCommand`][reemote.commands.WaitCommand] subclasses during
        polling and propagates out of [`send_command`][reemote.drivers.send_command], [`run_apply`][reemote.drivers.run_apply] and
        [`run_waves`][reemote.drivers.run_waves] -- a wait that never completes aborts the run, like a
        failing shell command raising [`CommandError`][reemote.hosts.CommandError].

        The message names the host, the wait descriptor and its ``timeout`` in
        seconds (and the last observed value for fact-polling waits). Check on the
        host why the condition never became true, or increase the descriptor's
        ``timeout`` or adjust its ``interval`` and retry.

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

            ::: tests.core.test_command_trace.test_lxd_operation_wait_timeout_emits_fact_trace_per_poll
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
            Carries no structured fields beyond the ``RuntimeError`` message.
            ``send_command`` catches it on the ``WaitCommand`` branch only to
            emit a trace event (``exit_status=1``, ``stderr=str(exc)``) and
            re-raises the same instance, so it is never aggregated across hosts
            the way connection or privilege errors are.
    """


@dataclass(frozen=True)
class WaitCommand(Command):
    """Base for descriptors that poll the host until a condition holds.

        Like [`TransferCommand`][reemote.commands.TransferCommand], a wait runs no shell text: [`send_command`][reemote.drivers.send_command]
        awaits ``wait(host)`` (returning a human-readable ``str`` outcome), which
        polls (re-reading a fact directly, never through a cached fact cache that
        would pin the first value) until the condition holds or raises
        [`WaitTimeoutError`][reemote.commands.WaitTimeoutError]. [`send_command`][reemote.drivers.send_command] ignores ``env`` and never elevates
        a poll. Subclasses must override ``wait``.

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

            ::: tests.modules.lxd.test_lxd.test_operation_wait_command_is_shell_less_and_loggable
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
            Waiting lives in a descriptor rather than the operation body because
            the prepare phase never sends: polling in the body would spin against
            the prepare cache. [`command_shell`][reemote.drivers.command_shell] omits ``env`` for a [`WaitCommand`][reemote.commands.WaitCommand]
            (it runs no command environment) though it still wraps the loggable
            rendering with any requested ``doas``/``sudo``/``su`` prefixes; those
            wrappers never reach the transport. The driver dispatches via
            ``isinstance`` so it never imports a namespace module.
    """

    async def wait(self, host: Host) -> str:
        """Block until the condition holds; return a human-readable outcome.

        Subclasses must override.

        Args:
            host (Host): Host polled for the condition.

        **Returns:**

        Human-readable outcome text once the condition holds.

        Raises:
            WaitTimeoutError: If the condition is not met within the
                descriptor's timeout.
            NotImplementedError: Always on [`WaitCommand`][reemote.commands.WaitCommand] itself.
        """
        raise NotImplementedError(f"{type(self).__name__} does not implement wait()")


__all__ = [
    "Command",
    "StringCommand",
    "TransferCommand",
    "WaitCommand",
    "WaitTimeoutError",
]
