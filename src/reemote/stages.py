# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Stage stream types for the wave-loop driver.
#
# A role is a deploy factory: an ordinary function that closes over resolved
# variables and returns a deploy generator. The generator yields two kinds of
# item -- an ``OperationRequest`` and a *barrier* (one of four frozen
# descriptors that park the generator until the driver executes them and
# resumes it with the result via ``gen.send(value)``).
#
# The four barrier types cover the four things a **sync** generator body cannot
# do itself: ``FactRequest`` (``fact``) sends back a fact's value from one host;
# ``ActionRequest`` (``act``) sends back an action ``Result`` from one host;
# ``CheckpointRequest`` (``checkpoint``) touches no host and sends back the
# wave's ``ApplyReport`` sliced to scope; ``ControlRequest`` (``control``)
# awaits a coroutine on the controller and sends back its return value.
#
# ``Barrier`` is the PEP 604 union of the four, ``StageItem`` widens it with
# ``OperationRequest``, and ``Deploy`` is the per-host generator signature a
# role factory returns. ``scoped`` tags every yielded item's ``scope`` with a
# report path without rewriting ``OperationRequest.name``.
#
# Each constructor charges the deploy body's built-versus-yielded counter (the
# same ``_RequestCounter`` that catches a lost ``op()`` request), so a barrier
# built and then dropped is reported like a lost request. ``RoleRecursionError``
# replaces a bare ``RecursionError`` from a self-yielding role with a message
# naming the host and the mistake.

from collections.abc import Awaitable, Callable, Generator
from dataclasses import dataclass, field, replace
from typing import Any

from .core import OperationRequest, _charge_built
from .hosts import Host


class RoleRecursionError(RecursionError):
    """Raised when a role's ``yield from`` chain recurses without a base case.

        Subclasses ``RecursionError`` so existing ``RecursionError`` handlers keep
        working. A role must not depend on itself directly or indirectly: role
        composition has no de-duplication and no static dependency graph, so a
        cycle recurses until Python's recursion limit is reached.

        The message names the host and states that role composition recursed
        without a base case. Break the cycle by removing the self-``yield from``
        (or mutual ``yield from`` loop) or guarding it with a non-recursive base
        case before composing roles.

        Examples:
            ::: examples.core.waves.role_outputs_relay.main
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

            ::: tests.core.test_stages.test_a_self_recursive_role_raises_role_recursion_error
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
            [`run_waves`][reemote.drivers.run_waves] catches the generator pull's ``RecursionError`` and
            re-raises [`RoleRecursionError`][reemote.stages.RoleRecursionError] with the host name in its message,
            chaining the original ``RecursionError`` as ``__cause__``.
    """


@dataclass(frozen=True)
class FactRequest:
    """A barrier that reads remote state into the generator's control flow.

        Build with [`fact(...)`](stages.md) and ``yield`` it: the generator parks until the
        driver reads the fact on this host and resumes it with the value. The
        read is fresh on every host (never cached or simulated), so a dry preview
        by default stops before running it unless ``preview_barriers=True``.

        Attributes:
            fact_cls (type): Fact class exposing ``async def process(host, ...)``.
            args (tuple[Any, ...]): Positional arguments forwarded to ``process``.
                Defaults to ``()``.
            kwargs (dict[str, Any]): Keyword arguments forwarded to ``process``.
                Defaults to an empty dict.
            name (str): Human-readable label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...]): Report path set by [`scoped()`](stages.md); never reaches
                a host. Defaults to ``()``.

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

            ::: tests.core.test_stages.test_fact_constructor_builds_a_normalized_request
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
            The driver awaits ``fact_cls.process(host, *args, **kwargs)`` for each
            parked host concurrently at the rendezvous (no [`FactCache`][reemote.core.FactCache]) and
            sends the value back with ``gen.send(value)``. ``__post_init__`` copies
            ``args`` to a tuple, ``kwargs`` to a new dict and ``scope`` to a tuple.
    """

    # The driver executes ``await fact_cls.process(host, *args, **kwargs)`` for
    # the parked host and sends the value back via ``gen.send()``.  Every parked
    # host runs its own fact concurrently at the rendezvous, reproducing
    # ``gather_fact``'s fan-out without a host set (design doc section 4.1).
    #
    # A fact is a **read**; it is executed, never simulated.  A dry preview
    # stops before the first barrier by default, so no fact runs there; with
    # ``preview_barriers=True`` it resolves fact barriers (and derives
    # checkpoints) so the preview can continue.  No ``FactCache`` is involved --
    # a barrier is an explicit, fresh read, not an operation's internal
    # materialization-time read.


    fact_cls: type
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    scope: tuple[str, ...] = ()

    def __post_init__(self):
        # Normalize the mutable/sequence fields so the frozen dataclass is
        # robust against direct construction with a list or an external dict,
        # and so ``scoped``'s ``(label,) + item.scope`` always sees a tuple.
        object.__setattr__(self, "args", tuple(self.args))
        object.__setattr__(self, "kwargs", dict(self.kwargs))
        object.__setattr__(self, "scope", tuple(self.scope))


@dataclass(frozen=True)
class ActionRequest:
    """A barrier that runs an action now and sends the outcome back.

        Build with [`act(...)`](stages.md) and ``yield`` it: the driver runs the action on
        this host between waves and sends back its outcome ([`Result`](actions.md) for
        [`Shell`][reemote.actions.Shell] and [`Script`][reemote.actions.Script]). A non-zero exit is data in the [`Result`](actions.md), not
        an exception; transport and privilege failures raise. A [`gather_action`][reemote.actions.gather_action]
        call written directly in the generator body still raises
        [`ActionInDeployError`][reemote.actions.ActionInDeployError] -- only the driver's own barrier execution runs
        outside the pull guard.

        Attributes:
            action_cls (type): Action class exposing ``async def process``.
            args (tuple[Any, ...]): Positional arguments forwarded to ``process``.
                Defaults to ``()``.
            kwargs (dict[str, Any]): Keyword arguments forwarded to ``process``.
                Defaults to an empty dict.
            name (str): Human-readable label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...]): Report path set by [`scoped()`](stages.md); never reaches
                a host. Defaults to ``()``.

        Examples:
            ::: examples.core.waves.barrier_act.main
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

            ::: tests.core.test_stages.test_act_constructor_builds_an_action_request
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
            The driver awaits ``action_cls.process(host, *args, **kwargs)`` outside
            ``_stage_pull``'s guard. ``__post_init__`` copies ``args`` to a tuple,
            ``kwargs`` to a new dict and ``scope`` to a tuple. Instances hold a
            mutable ``kwargs`` dict and are not hashable.
    """

    # The driver executes ``await action_cls.process(host, *args, **kwargs)``.
    # ``Shell.process`` returns a ``Result`` (``exit_status``, ``stdout``,
    # ``stderr``); a non-zero exit is **data**, not an exception, matching the
    # action contract.  Transport and privilege failures raise (design doc
    # section 4.2).
    #
    # ``Act`` is the reason the ``ActionInDeployError`` guarantee needs
    # restating rather than removing: a barrier is executed by the driver,
    # outside the pull, so the guard must be held **during pulls only**.  A
    # ``gather_action(...)`` call written inside the body still raises
    # immediately, while the driver's own ``action_cls.process(...)`` call is
    # unaffected.


    action_cls: type
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    scope: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "args", tuple(self.args))
        object.__setattr__(self, "kwargs", dict(self.kwargs))
        object.__setattr__(self, "scope", tuple(self.scope))


@dataclass(frozen=True)
class CheckpointRequest:
    """A barrier that closes the wave and sends back its [`ApplyReport`][reemote.drivers.ApplyReport].

        Build with [`checkpoint(...)`](stages.md) and ``yield`` it: the driver closes the
        current wave and resumes the generator with an [`ApplyReport`][reemote.drivers.ApplyReport] holding
        the just-ended wave's log entries whose ``scope`` starts with this
        checkpoint's ``scope``. Touches no host. Place a checkpoint immediately
        after the stage it reports on -- two checkpoints in a row make the second
        slice an empty wave.

        Attributes:
            name (str): Human-readable label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...]): Scope prefix used to slice the wave's
                [`ApplyReport`][reemote.drivers.ApplyReport]; set by [`scoped()`](stages.md) or [`checkpoint`](stages.md) keyword.
                Defaults to ``()``.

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

            ::: tests.core.test_stages.test_checkpoint_sends_back_the_wave_apply_report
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
            The sliced [`ApplyReport`][reemote.drivers.ApplyReport] has the same type [`run()`][reemote.drivers.run] returns, so
            [`changed_hosts`][reemote.handlers.changed_hosts] reads it unchanged. ``__post_init__`` copies
            ``scope`` to a tuple.
    """

    # A checkpoint touches no host.  It participates in the rendezvous (so the
    # wave closes), then sends back an ``ApplyReport`` containing the log entries
    # of the wave that just ended, filtered to entries whose ``scope`` starts
    # with the checkpoint's scope.  The ``yield`` expression *is* an
    # ``ApplyReport`` -- the same type ``run()`` returns -- so ``changed_hosts``
    # works unchanged (design doc section 4.3).
    #
    # A checkpoint must immediately follow the stage it reports on: two
    # checkpoints in a row means the second closes a wave with no requests and
    # reads an empty report, so its notifications are silently lost.



    name: str = ""
    scope: tuple[str, ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "scope", tuple(self.scope))


@dataclass(frozen=True)
class ControlRequest:
    """A barrier that runs async control-side IO and sends the result back.

        Build with [`control(...)`](stages.md) and ``yield`` it for control-side IO whose
        input depends on per-host state (a variable entry, fact or report). It
        runs once per parked host on the controller -- inventory-wide IO that
        does not vary per host belongs in an ``async def`` factory instead.

        Attributes:
            func (Callable[..., Awaitable[Any]]): Async callable awaited on the
                controller.
            args (tuple[Any, ...]): Positional arguments forwarded to ``func``.
                Defaults to ``()``.
            kwargs (dict[str, Any]): Keyword arguments forwarded to ``func``
                (never includes ``preview``). Defaults to an empty dict.
            name (str): Human-readable label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...]): Report path set by [`scoped()`](stages.md); never reaches
                a host. Defaults to ``()``.
            preview (Any): Stand-in value a ``preview_barriers=True`` dry preview
                resumes the body with instead of calling ``func``; rendered via
                ``repr`` at ``-v``, so keep it non-secret. Set it with the reserved
                ``preview`` keyword of [`control()`](stages.md). Defaults to ``None``.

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

            ::: tests.core.test_stages.test_control_constructor_builds_a_control_request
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
            The driver awaits ``func(*args, **kwargs)`` once per parked host and
            sends the return value back. ``__post_init__`` copies ``args`` to a
            tuple, ``kwargs`` to a new dict and ``scope`` to a tuple.
    """

    # The driver executes ``await func(*args, **kwargs)`` on the **controller**,
    # not on a host.  It exists for control-side IO whose input is per-host state
    # -- a variable set entry, a fact, a report -- and which therefore cannot be
    # hoisted out of the per-host generator.  IO that is identical for the whole
    # inventory belongs in an ``async def`` factory instead (design doc section
    # 4.4).
    #
    # A ``Control`` barrier is executed once per **host** parked on it, so N
    # hosts means N calls -- which is exactly why an inventory-wide fetch belongs
    # in the factory instead.


    func: Callable[..., Awaitable[Any]]
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    name: str = ""
    scope: tuple[str, ...] = ()
    preview: Any = None

    def __post_init__(self):
        object.__setattr__(self, "args", tuple(self.args))
        object.__setattr__(self, "kwargs", dict(self.kwargs))
        object.__setattr__(self, "scope", tuple(self.scope))


Barrier = FactRequest | ActionRequest | CheckpointRequest | ControlRequest
"""Union of the four barrier request types yielded by a wave deploy.

[`FactRequest`][reemote.stages.FactRequest],
[`ActionRequest`][reemote.stages.ActionRequest],
[`CheckpointRequest`][reemote.stages.CheckpointRequest] and
[`ControlRequest`][reemote.stages.ControlRequest] are all members of this
PEP 604 union, so ``isinstance(item, Barrier)`` classifies a yielded item as
a barrier rather than an operation request.

Note: Implementation details
    Plain runtime ``types.UnionType`` object with no wrapper class: ``isinstance``
    accepts PEP 604 unions directly on Python 3.10+. Members are all frozen
    dataclasses defined in this module (their ``__post_init__`` normalizes
    ``args``/``kwargs``/``scope`` copies), and the builder helpers charge
    ``_charge_built()`` whereas direct class construction does not.
"""

StageItem = OperationRequest | Barrier
"""Union of one item a wave deploy generator can yield.

Either an [`OperationRequest`][reemote.core.OperationRequest] (materialized
and applied within a wave) or any ``Barrier`` (parking the generator at a
rendezvous).

Note: Implementation details
    PEP 604 union of two existing types; ``OperationRequest`` is imported at
    runtime at the top of this module while ``core`` refers back to
    ``StageItem`` only under ``TYPE_CHECKING`` to avoid a circular import.
    The alias exists for type hints only -- the driver distinguishes items by
    ``isinstance`` checks, never by inspecting the alias.
"""

Deploy = Callable[[Host], Generator[StageItem, Any, Any]]
"""Callable type of a per-host deploy generator factory.

Called with a [`Host`][reemote.hosts.Host] by
[`run_waves`][reemote.drivers.run_waves] (or composed with ``yield from``) to
return a generator yielding ``StageItem`` items; an ``async def`` wave
factory returns this generator type once awaited.

Note: Implementation details
    ``collections.abc.Callable`` subscripted with ``[Host, Generator]`` -- a
    pure type-hint alias erased at runtime, not a protocol or ABC that
    factories subclass. Any callable taking one ``Host`` positionally and
    returning a matching sync generator satisfies it; for ``async def``
    factories the coroutine result after ``await`` is what matches.
"""


def fact(
    fact_cls: type,
    *args: Any,
    name: str = "",
    scope: tuple[str, ...] = (),
    **kwargs: Any,
) -> FactRequest:
    """Build a [`FactRequest`][reemote.stages.FactRequest] barrier.

        ``value = yield fact(FileExists, path="/etc/ssl/cert.pem")`` parks the
        generator until the driver reads the fact on that host and sends the value
        back. Compose roles with ``yield from`` rather than [`compose`][reemote.core.compose]/[`sub_deploy`][reemote.core.sub_deploy],
        which accept operation requests only.

        Args:
            fact_cls (type): Fact class exposing ``async def process(host, ...)``.
            *args (Any): Positional arguments forwarded to ``process``.
            name (str, optional): Label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...], optional): Report path, normally stamped by
                [`scoped()`](stages.md) rather than passed directly. Defaults to ``()``.
            **kwargs (Any): Keyword arguments forwarded to ``process``.

        **Returns:**

        A [`FactRequest`][reemote.stages.FactRequest] instance to yield from the deploy generator.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/waves/barrier_fact.py``.
            user-examples -->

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

            ::: tests.core.test_stages.test_fact_barrier_sends_the_value_back_into_the_generator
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
            Charges ``_charge_built()`` after construction succeeds, so a barrier
            built inside a tracked deploy pull and never yielded is reported as a
            lost request like an unyielded [`op()`][reemote.core.op] request.
    """
    request = FactRequest(
        fact_cls=fact_cls, args=args, kwargs=kwargs, name=name, scope=scope
    )
    # Charged only after construction succeeds: a barrier the body failed to
    # build never entered the sequence either, so the two sides stay balanced.
    _charge_built()
    return request


def act(
    action_cls: type,
    *args: Any,
    name: str = "",
    scope: tuple[str, ...] = (),
    **kwargs: Any,
) -> ActionRequest:
    """Build an [`ActionRequest`][reemote.stages.ActionRequest] barrier.

        ``result = yield act(Shell, command="/usr/sbin/apache2 -v")`` parks the
        generator until the driver runs the action on that host between waves and
        sends the [`Result`](actions.md) back. A non-zero exit is data, not an exception.

        Args:
            action_cls (type): Action class exposing ``async def process``.
            *args (Any): Positional arguments forwarded to ``process``.
            name (str, optional): Label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...], optional): Report path, normally stamped by
                [`scoped()`](stages.md). Defaults to ``()``.
            **kwargs (Any): Keyword arguments forwarded to ``process``.

        **Returns:**

        An [`ActionRequest`][reemote.stages.ActionRequest] instance to yield from the deploy generator.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/waves/barrier_act.py``.
            user-examples -->

            ::: examples.core.waves.barrier_act.main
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

            ::: tests.core.test_stages.test_act_barrier_sends_the_result_back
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
            Charges ``_charge_built()`` after construction, pairing with the
            driver's yielded-item count.
    """
    request = ActionRequest(
        action_cls=action_cls, args=args, kwargs=kwargs, name=name, scope=scope
    )
    _charge_built()
    return request


def checkpoint(
    name: str = "",
    *,
    scope: tuple[str, ...] = (),
) -> CheckpointRequest:
    """Build a [`CheckpointRequest`][reemote.stages.CheckpointRequest] barrier.

        ``wave_report = yield checkpoint("configure done")`` closes the current
        wave and sends back its [`ApplyReport`][reemote.drivers.ApplyReport] sliced to ``scope``, so
        [`changed_hosts(wave_report, names)`][reemote.handlers.changed_hosts] reads only the entries in scope.
        Touches no host; yield immediately after the stage it reports on.

        Args:
            name (str, optional): Label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...], optional): Scope prefix to slice the wave's
                log entries by. Defaults to ``()``.

        **Returns:**

        A [`CheckpointRequest`][reemote.stages.CheckpointRequest] instance to yield from the deploy generator.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/waves/checkpoint_handler.py``.
            user-examples -->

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

            ::: tests.core.test_stages.test_checkpoint_sends_back_the_wave_apply_report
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
            ``scope`` is keyword-only because a checkpoint forwards no payload.
            Charges ``_charge_built()`` after construction.
    """
    request = CheckpointRequest(name=name, scope=scope)
    _charge_built()
    return request


def control(
    func: Callable[..., Awaitable[Any]],
    *args: Any,
    name: str = "",
    scope: tuple[str, ...] = (),
    preview: Any = None,
    **kwargs: Any,
) -> ControlRequest:
    """Build a [`ControlRequest`][reemote.stages.ControlRequest] barrier.

        ``key_text = yield control(files.fetch_url, url)`` parks the generator
        until the driver awaits ``func(*args, **kwargs)`` on the controller and
        sends the return value back. Runs once per parked host; inventory-wide IO
        belongs in an ``async def`` factory instead.

        Args:
            func (Callable[..., Awaitable[Any]]): Async callable to await on the
                controller.
            *args (Any): Positional arguments forwarded to ``func``.
            name (str, optional): Label for the report tree. Defaults to ``""``.
            scope (tuple[str, ...], optional): Report path, normally stamped by
                [`scoped()`](stages.md). Defaults to ``()``.
            preview (Any, optional): Reserved keyword consumed by this
                constructor: stand-in resumed into the body by a full dry
                preview instead of calling ``func``. Never forwarded to ``func``.
                Pick a shape-valid, secret-free value (rendered with ``repr`` at
                ``-v``). Defaults to ``None``.
            **kwargs (Any): Keyword arguments forwarded to ``func``.

        **Returns:**

        A [`ControlRequest`][reemote.stages.ControlRequest] instance to yield from the deploy generator.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/waves/control_fetch.py``.
            user-examples -->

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

            ::: tests.core.test_stages.test_a_control_barrier_runs_once_per_parked_host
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
            ``preview`` is popped out by the explicit keyword parameter and
            stored on the dataclass, never entering ``kwargs``. Charges
            ``_charge_built()`` after construction.
    """
    request = ControlRequest(
        func=func,
        args=args,
        kwargs=kwargs,
        name=name,
        scope=scope,
        preview=preview,
    )
    _charge_built()
    return request


def scoped(label: str, deploy: Deploy) -> Deploy:
    """Tag every item a deploy yields with a report scope label.

        ``yield from scoped("apache", apache(v))(host)`` prepends ``"apache"`` to
        every item's ``scope`` tuple, so the report tree and [`checkpoint`](stages.md) slicing
        identify which role emitted an item without changing ``request.name``
        (which [`changed_hosts`][reemote.handlers.changed_hosts] matches on).

        Args:
            label (str): Scope label prepended to each yielded item's ``scope``.
            deploy (Deploy): Per-host deploy generator callable to wrap.

        **Returns:**

        A [`Deploy`](stages.md) callable wrapping ``deploy`` with the scope transform applied.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/waves/scope_two_instances.py``.
            user-examples -->

            ::: examples.core.waves.scope_two_instances.main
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

            ::: tests.core.test_stages.test_scoped_stamps_requests_without_rewriting_their_name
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
            Uses an explicit ``gen.send(sent)`` loop rather than a ``for`` loop so
            values sent by the driver are forwarded into the inner generator and
            ``StopIteration.value`` propagates outward via ``return stop.value``.
            Items are copied with ``dataclasses.replace`` and no state is kept
            between invocations of ``wrapped``.
    """

    def wrapped(host: Host) -> Generator[StageItem, Any, Any]:
        gen = deploy(host)
        sent: Any = None
        while True:
            try:
                item = gen.send(sent)
            except StopIteration as stop:
                return stop.value
            sent = yield replace(item, scope=(label,) + item.scope)

    return wrapped


__all__ = [
    "ActionRequest",
    "Barrier",
    "CheckpointRequest",
    "ControlRequest",
    "Deploy",
    "FactRequest",
    "RoleRecursionError",
    "StageItem",
    "act",
    "checkpoint",
    "control",
    "fact",
    "scoped",
]
