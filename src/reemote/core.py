# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Core data structures for the generator-based two-phase execution model.
#
# See the design document sections 4.1 (OperationRequest), 4.3 (OpContext),
# 4.4 (FactCache) and 4.6 (HostRuntime). None of these objects are aware of
# the phase they are used in; phase awareness lives entirely in the drivers.

from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Any

from .commands import Command
from .hosts import Host
from .trace import load_fact

if TYPE_CHECKING:
    from .stages import StageItem

WhenPredicate = Callable[[Host], bool]
"""Eligibility guard predicate for the ``when`` meta-parameter.

Reads the host's static inventory data (``host.name``, ``host.family``,
``host.tags``, ...) and returns ``True`` when the host is eligible for the
request. Predicates must be stable function objects -- module-level or
composition-level definitions, not inline ``lambda``s -- because both phases
must yield equal requests for the determinism guard.

Note: Implementation details
    ``OperationRequest.__post_init__`` normalizes ``when`` through
    ``_coerce_when`` into a tuple of callables, so stored guards compare by
    identity of their function objects; ``when_failure`` iterates that tuple
    in order and returns the first predicate for which ``predicate(host)``
    is falsy.
"""


def _coerce_when(
    value: "WhenPredicate | tuple[WhenPredicate, ...] | None",
) -> tuple[WhenPredicate, ...]:
    """Normalize the accepted ``when`` spellings to a tuple of predicates.

    ``None`` (the default) becomes the empty tuple -- no guard, every host is
    eligible -- a single callable is wrapped, and a tuple passes through.
    Storing a *tuple* rather than one composed callable is what keeps guard
    composition value-stable: [`sub_deploy`][reemote.core.sub_deploy] concatenates tuples instead of
    building a fresh closure per request, so the prepare and apply phases
    produce equal ``when`` values (predicates compare by identity, like
    ``func``) and the determinism guard holds.
    """
    if value is None:
        return ()
    if callable(value):
        return (value,)
    return tuple(value)


def _coerce_env(
    value: "Mapping[str, str] | Iterable[tuple[str, str]] | None",
) -> tuple[tuple[str, str], ...]:
    """Normalize the accepted ``env`` spellings to a sorted tuple of pairs.

    ``None`` (the default) becomes the empty tuple -- no overrides, the command
    runs with the environment the login shell gives it -- a ``Mapping``
    contributes its items, and a sequence of ``(key, value)`` pairs passes
    through. Reducing either spelling to a *sorted tuple* is what makes the
    stored value hashable (a ``Mapping`` is not, and
    [`compose(dedupe=True)`][reemote.core.compose] hashes every part of a request) and phase-stable:
    the rendered ``env K=V ...`` prefix depends on this order, so a mapping
    built in a different order in the apply phase still yields an equal
    request.

    Keys and values must both be ``str``: the pair is quoted straight into a
    shell prefix, so a non-string is refused here -- while the [`op()`][reemote.core.op] call
    site is still on the traceback -- rather than silently rendering a value
    the caller never meant to stringify. An entry that is not a two-item
    pair -- a bare string, a triple, a non-sequence -- is refused the same way.
    """
    if value is None:
        return ()
    items = value.items() if isinstance(value, Mapping) else value
    pairs: list[tuple[str, str]] = []
    for item in items:
        if isinstance(item, str):
            # A bare string would unpack into two characters (``"KV"`` ->
            # ``("K", "V")``), so refuse it as the shape error it is.
            raise TypeError(
                f"env entries must be (key, value) pairs, got the string {item!r}"
            )
        try:
            key, val = item
        except (TypeError, ValueError) as exc:
            raise TypeError(
                f"env must be a mapping or a sequence of (key, value) pairs, "
                f"got the entry {item!r}"
            ) from exc
        if not isinstance(key, str) or not isinstance(val, str):
            raise TypeError(
                f"env entry {key!r}={val!r} is not a string pair; a request's "
                "environment is rendered as a shell-quoted 'env K=V ...' "
                "prefix, so both the name and the value must be str -- "
                "stringify the value at the call site"
            )
        pairs.append((key, val))
    return tuple(sorted(pairs))


class Privilege(Enum):
    """Tri-state privilege-escalation request for the ``sudo``/``su``/``doas``
        meta-parameters.

        A plain ``bool`` conflates "run this operation unprivileged" with "no
        opinion, let a wrapper decide". [`Privilege`][reemote.core.Privilege] keeps the three states apart
        so a forced-elevation policy -- [`sub_deploy(sudo=Privilege.ON)`][reemote.core.sub_deploy] -- can
        elevate unflagged requests while still honouring an explicit opt-out.

        Attributes:
            ON (Privilege): Elevate this operation's commands.
            OFF (Privilege): Deliberately run unprivileged; a forced-elevation
                wrapper respects it.
            UNSET (Privilege): No opinion. A wrapper may fill it in; with no
                wrapper left it resolves to "do not elevate" at the execution
                boundary, so an unflagged top-level request stays unprivileged.
                The default on an [`OperationRequest`][reemote.core.OperationRequest].

        ``coerce`` normalizes the accepted spellings to a member: a [`Privilege`][reemote.core.Privilege]
        passes through, ``None`` becomes ``UNSET`` and a plain ``bool`` maps
        ``True`` to ``ON`` and ``False`` to ``OFF``. ``elevates()`` gives the
        concrete bool decision handed to [`command_shell`][reemote.drivers.command_shell],
        [`Host.run_shell_privileged`][reemote.hosts.Host.run_shell_privileged] and [`LogEntry`][reemote.drivers.LogEntry].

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

            ::: tests.core.test_core.test_privilege_coerce_maps_bools_and_none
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
            Members carry the string values ``"on"``, ``"off"`` and ``"unset"``.
            ``elevates`` tests identity with ``Privilege.ON`` rather than
            truthiness of ``self.value`` (all three values are non-empty
            strings), and ``coerce`` checks ``isinstance(value, Privilege)``
            before ``value is None`` and the ``bool`` fallback.
    """

    ON = "on"
    OFF = "off"
    UNSET = "unset"

    def elevates(self) -> bool:
        """The concrete elevation decision: ``True`` only for ``ON``.

        ``OFF`` and ``UNSET`` both collapse to ``False`` -- by the time a
        request reaches the driver every wrapper has run, so a still-``UNSET``
        flag means nothing claimed it and it must not elevate.
        """
        return self is Privilege.ON

    @classmethod
    def coerce(cls, value: "Privilege | bool | None") -> "Privilege":
        """Normalize the accepted spellings to a [`Privilege`][reemote.core.Privilege] member.

        Accepts a [`Privilege`][reemote.core.Privilege] (returned unchanged), ``None`` (-> ``UNSET``)
        and a plain ``bool`` for ergonomic call sites -- ``True`` -> ``ON``,
        ``False`` -> ``OFF`` -- so existing ``sudo=True``/``sudo=False`` keep
        working while the omitted default stays ``UNSET``.
        """
        if isinstance(value, Privilege):
            return value
        if value is None:
            return cls.UNSET
        return cls.ON if value else cls.OFF


def _inherit(policy: Privilege, inner: Privilege) -> Privilege:
    """Apply a wrapper's escalation ``policy`` to an inner request's ``inner`` flag.

    The inner request wins whenever it has an opinion (``ON`` or ``OFF``); the
    wrapper only fills the ``UNSET`` ones. This is what makes
    [`sub_deploy(sudo=Privilege.ON)`][reemote.core.sub_deploy] a *forced-elevation-with-opt-out* policy:
    it elevates every request that did not deliberately set ``sudo=False``.
    """
    return inner if inner is not Privilege.UNSET else policy


class UnhashableArgumentError(TypeError):
    """Raised when an [`OperationRequest`][reemote.core.OperationRequest] carries an unhashable argument value.

        Subclasses ``TypeError``, so a caller catching ``TypeError`` still catches
        it. Pairing hosts in lockstep and the determinism guard compare requests
        by *value*; [`compose(dedupe=True)`][reemote.core.compose] also hashes an effective-identity
        tuple containing every argument value. An unhashable value (a ``list``, a
        ``dict``, a ``set``, or one nested inside a tuple) would otherwise break
        deduplication far from the deploy line that caused it, so the request
        validates its arguments at construction time.

        The message names the offending argument (``args[0]``,
        ``kwargs['packages']``) and the underlying ``hash`` error; the original
        ``TypeError`` is chained as ``__cause__``. Replace mutable containers with
        immutable ones (for example ``("nginx",)`` instead of ``["nginx"]``) so
        every nested element is hashable too.

        Examples:
            ::: examples.core.composition.composed_when_guard.main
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

            ::: tests.core.test_core.test_unhashable_argument_error_names_the_immutable_alternative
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
            ``_ensure_hashable`` checks each value with ``hash(value)`` rather than
            a top-level ``isinstance`` test, which catches lists or dicts nested
            inside an otherwise immutable tuple. ``__post_init__`` runs this check
            over ``args`` and ``kwargs`` after converting ``args`` to a tuple and
            copying ``kwargs`` into a fresh dict.
    """


def _ensure_hashable(location: str, value: Any) -> None:
    """Reject an unhashable request argument, naming where it came from.

    ``location`` is the call-site label -- ``args[0]`` or ``kwargs['packages']``
    -- so the message points straight at the deploy line. Hashing the value *is*
    the check: unlike a top-level type test it also catches a mutable container
    nested inside an immutable one, such as ``packages=(["nginx"],)``, which
    ``hash`` rejects just the same.
    """
    try:
        hash(value)
    except TypeError as exc:
        raise UnhashableArgumentError(
            f"{location} is unhashable ({exc}); OperationRequest arguments must "
            "stay hashable because compose(dedupe=True) hashes every one of "
            'them -- use immutable containers, e.g. packages=("nginx",) not '
            'packages=["nginx"]'
        ) from exc


@dataclass(frozen=True)
class OperationRequest:
    """One operation to run on a host, with its meta-parameters.

        A deploy script builds a request with [`op`][reemote.core.op] and yields
        it. ``name``, ``sudo``, ``su``, ``doas``, ``env`` and ``when`` are
        *meta-parameters*: they describe how the driver should run the operation
        rather than being forwarded to ``func``.

        Attributes:
            func (Callable): The operation function to run, e.g. ``dnf.packages``.
            args (tuple[Any, ...]): Positional arguments passed to ``func``; every
                value must be hashable (use immutable containers). Defaults to
                ``()``.
            kwargs (dict): Keyword arguments passed to ``func``; every value must
                be hashable (use immutable containers). Defaults to ``{}``.
            name (str): Human-readable label for plan and log output; empty means
                the formatters fall back to ``func.__name__``. Defaults to ``""``.
            sudo (Privilege): Request to elevate with ``sudo`` as a
                [`Privilege`][reemote.core.Privilege]: ``ON`` elevates, ``OFF``
                opts out of a forced-elevation wrapper, ``UNSET`` leaves the
                decision to a [`sub_deploy`][reemote.core.sub_deploy] policy. When
                several of ``sudo``/``su``/``doas`` are ``ON`` they nest in the
                fixed order ``doas`` then ``sudo`` then ``su`` (``doas`` outermost,
                ``su`` innermost). Run-as users and passwords come from the host's
                inventory ``privilege`` settings, never from the operation.
                Accepts a bool or ``None`` at construction. Defaults to
                ``Privilege.UNSET``.
            su (Privilege): The same tri-state request for ``su``; see ``sudo``
                for the nesting order when flags combine. Accepts a bool or
                ``None``. Defaults to ``Privilege.UNSET``.
            doas (Privilege): The same tri-state request for ``doas``; see
                ``sudo`` for the nesting order when flags combine. Accepts a bool
                or ``None``. Defaults to ``Privilege.UNSET``.
            env (tuple[tuple[str, str], ...]): Environment variables for the
                command the operation runs on the target, the counterpart of an
                Ansible task's ``environment:`` block. Stored as a sorted tuple of
                ``(name, value)`` pairs (accepts a mapping or sequence of pairs at
                construction); names and values must be ``str``; empty adds no
                prefix. Rendered as a shell-quoted ``env K=V ...`` prefix
                immediately around the command text, *inside* the
                ``doas``/``sudo``/``su`` wrappers so the variables survive
                escalation (``sudo env http_proxy=... apt-get update``). Ignored
                by descriptors that run no shell text ([`TransferCommand`][reemote.commands.TransferCommand] copies
                over scp, [`WaitCommand`][reemote.commands.WaitCommand] polls a fact). Not tri-state:
                [`sub_deploy`][reemote.core.sub_deploy] leaves it untouched. Values appear in log lines,
                so keep secrets out of ``env``. Defaults to ``()``.
            when (tuple[WhenPredicate, ...]): Eligibility guard predicates over
                static inventory data (``host.name``, ``host.family``,
                ``host.tags``, ... -- never mutable facts), stored as a tuple
                (outer guards first); accepts one predicate or a tuple at
                construction, empty means always eligible. The driver evaluates
                them at the execution boundary and skips the request on hosts
                that fail one, without removing it from the host's sequence so
                lockstep pairing is untouched. Predicates must be stable function
                objects (module-level or composition-level, not inline
                ``lambda``s) so both phases yield equal requests. Guards compose
                by conjunction with [`sub_deploy`][reemote.core.sub_deploy] guards. Defaults to ``()``.
            scope (tuple[str, ...]): Report path stamped by [`scoped()`](stages.md) on the
                wave path, outermost role first; report-only metadata that never
                reaches a host. Excluded from
                [`compose`][reemote.core.compose]'s dedupe identity, so
                identically operating requests collapse regardless of scope, but
                part of the request value and therefore of equality and hashing.
                Defaults to ``()``.

        Raises:
            UnhashableArgumentError: When an ``args`` or ``kwargs`` value is unhashable.
            TypeError: When an ``env`` entry is not a ``(name, value)`` pair of
                ``str`` values.

        Examples:
            ::: examples.core.composition.composed_when_guard.main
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

            ::: tests.core.test_core.test_sub_deploy_sudo_elevates_only_unflagged_requests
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
            A frozen dataclass: value equality is what the lockstep scheduler
            compares to pair requests across hosts and against the prepare-phase
            plan. ``kwargs`` is unhashable, so ``__hash__`` is defined explicitly
            over a hashable projection of the fields.

            ``__post_init__`` normalizes every field so the stored value is
            hashable and phase-stable: ``kwargs`` is shallow-copied and ``args``
            converted to a tuple; the escalation flags are coerced with
            ``Privilege.coerce``; ``when`` becomes a tuple of predicates
            (``_coerce_when``); ``env`` becomes a sorted tuple of string pairs
            (``_coerce_env``); ``scope`` becomes a tuple. Each argument value is
            then hashed by ``_ensure_hashable``, which names the offending
            location (``args[0]``, ``kwargs['packages']``) in the
            [`UnhashableArgumentError`][reemote.core.UnhashableArgumentError] message.
    """

    func: Callable  # operation function, e.g. dnf.packages
    args: tuple[Any, ...] = ()  # positional args passed to func
    kwargs: dict = field(default_factory=dict)  # keyword args passed to func
    name: str = ""  # human-readable label for plan output
    sudo: Privilege = Privilege.UNSET  # meta-parameter: elevate via sudo
    su: Privilege = Privilege.UNSET  # meta-parameter: elevate via su
    doas: Privilege = Privilege.UNSET  # meta-parameter: elevate via doas
    # meta-parameter: environment of the command that runs
    env: Mapping[str, str] | Iterable[tuple[str, str]] | None = None
    when: WhenPredicate | tuple[WhenPredicate, ...] | None = None  # eligibility guard(s)
    scope: tuple[str, ...] = ()  # report path stamped by scoped(), e.g. ("web", "apache")

    def __post_init__(self):
        # A dict inside a frozen dataclass is otherwise mutable from outside.
        # The copy is shallow, so nested values must be immutable themselves --
        # enforced by the hashability check at the end of this method.
        object.__setattr__(self, "kwargs", dict(self.kwargs))
        # ``args`` participates in ``__hash__`` as stored, so a list passed
        # positionally would make the whole request unhashable; normalize it to
        # a tuple, mirroring the ``kwargs`` copy.
        object.__setattr__(self, "args", tuple(self.args))
        # Normalize the escalation flags so the ergonomic bool/None spellings
        # (``sudo=True``) and the ``Privilege`` members coexist: every stored
        # value is a ``Privilege``, so ``elevates()`` is always available.
        object.__setattr__(self, "sudo", Privilege.coerce(self.sudo))
        object.__setattr__(self, "su", Privilege.coerce(self.su))
        object.__setattr__(self, "doas", Privilege.coerce(self.doas))
        # Normalize the guard(s) to a tuple so the stored value is hashable,
        # value-comparable and conjunction-composable (see ``_coerce_when``).
        object.__setattr__(self, "when", _coerce_when(self.when))
        # Normalize the environment to a sorted tuple of string pairs, so the
        # stored value is hashable and the rendered prefix is order-stable
        # (see ``_coerce_env``); a non-string name or value is rejected here.
        object.__setattr__(self, "env", _coerce_env(self.env))
        # Normalize the report path to a tuple so the stored value is hashable
        # and ``scoped``'s ``(label,) + request.scope`` always sees a tuple.
        object.__setattr__(self, "scope", tuple(self.scope))
        # Fail fast on an unhashable argument: deduplication hashes every value,
        # and a deploy is the only place left where the call site is identifiable
        # (see ``UnhashableArgumentError``).
        for index, value in enumerate(self.args):
            _ensure_hashable(f"args[{index}]", value)
        for key, value in self.kwargs.items():
            _ensure_hashable(f"kwargs[{key!r}]", value)

    def __hash__(self):
        return hash(
            (
                self.func,
                self.args,
                tuple(sorted(self.kwargs.items())),
                self.name,
                self.sudo,
                self.su,
                self.doas,
                self.env,
                self.when,
                self.scope,
            )
        )

    def when_failure(self, host: Host) -> WhenPredicate | None:
        """The first guard predicate ``host`` fails, or ``None`` when eligible.

            Short-circuits in tuple order (outer [`sub_deploy`][reemote.core.sub_deploy] guards first), so
            the returned predicate names the *outermost* reason a host is skipped
            -- which is what the plan and run log report. An empty ``when`` tuple
            means no guard: every host is eligible.

            Args:
                host (Host): The host whose static inventory data is tested.

            **Returns:**

            The first failing ``when`` predicate, or ``None`` when all guards pass.

            Examples:
                ::: examples.core.composition.composed_when_guard.main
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

                ::: tests.core.test_when.test_when_failure_returns_first_failing_predicate_or_none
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
                A plain early-return loop over ``self.when`` that neither wraps a
                predicate nor catches exceptions raised by one. Drivers call it
                before ``materialize`` in both phases and render a non-``None``
                result's ``__name__`` into the skip reason
                (``when guard <name>``).
        """
        for predicate in self.when:
            if not predicate(host):
                return predicate
        return None


@dataclass
class OpContext:
    """Mutable context threaded through one operation invocation.

        Each materialization passes the operation one context: the operation
        reads state and facts from it and writes its outcome back to it.

        Attributes:
            host (Host): The host the operation is materialized against.
            facts (FactCache): The phase's [`FactCache`][reemote.core.FactCache];
                reads are cached and, in the apply phase, sequential with the
                commands sent before them.
            changed (bool): Whether the operation changed the host; set by the
                operation. Defaults to ``False``.
            reason (str): Free-text reason for the outcome, rendered in plan and
                log lines. Defaults to ``""``.
            planning (bool): ``True`` when this invocation's commands can never be
                sent -- the prepare phase of a [`run`][reemote.drivers.run] or a ``dry=True`` step of
                [`run_waves`][reemote.drivers.run_waves] -- and ``False`` where the same materialization is
                followed by sending commands. Lets an operation whose input a
                later request of the same deploy stages (such as
                [`files.unarchive`][reemote.modules.files.files.unarchive] given
                an archive an earlier request stages) report a plan line instead
                of raising on missing state. Defaults to ``False``.
            sudo (bool): The request's resolved ``sudo`` decision (``True`` only
                for ``Privilege.ON``), copied from the
                [`OperationRequest`][reemote.core.OperationRequest] by the driver.
                Pass it to fact reads (``sudo=ctx.sudo, su=ctx.su, doas=ctx.doas``)
                so a read runs as the identity its writes elevate to:
                [`crontab.crontab`][reemote.modules.crontab.crontab.crontab] acts
                on the invoking identity, so an elevated request installs into
                root's table and must read root's table to converge.
                Identity-blind operations (package lists, file stats) ignore it.
                Defaults to ``False``.
            su (bool): The resolved ``su`` decision, used like ``sudo``. Defaults
                to ``False``.
            doas (bool): The resolved ``doas`` decision, used like ``sudo``.
                Defaults to ``False``.

        Examples:
            ::: examples.core.composition.composed_when_guard.main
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

            ::: tests.core.test_files_get.test_get_command_materializes_through_the_op_context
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
            The driver builds the context in [`drivers.materialize`][reemote.drivers.materialize] and copies
            ``request.sudo.elevates()`` and its ``su``/``doas`` peers, so ``OFF``
            and ``UNSET`` both read ``False``. The driver sends command descriptors
            from ``request.sudo.elevates()`` rather than from these fields. All
            four booleans default to ``False``, so a hand-built context behaves as
            an unprivileged, non-planning materialization.
    """

    host: Host
    facts: "FactCache"
    changed: bool = False
    reason: str = ""
    planning: bool = False
    # meta-parameters, resolved from the request: which identity a read runs as
    sudo: bool = False
    su: bool = False
    doas: bool = False


def _cache_key_part(value: Any) -> Any:
    """Freeze mapping arguments into order-preserving hashable pairs.

    A fact may take a mapping argument (a fact's ``env``) and a plain
    ``dict`` cannot be part of a cache key. Each ``Mapping`` is reduced to its
    ``(key, value)`` items in iteration order -- the order is preserved because
    it can decide how the fact renders its command -- with nested mappings and
    tuples frozen the same way; already hashable values pass through
    unchanged.
    """
    if isinstance(value, Mapping):
        return tuple((key, _cache_key_part(item)) for key, item in value.items())
    if isinstance(value, tuple):
        return tuple(_cache_key_part(item) for item in value)
    return value


class FactCache:
    """Per-host, per-phase fact cache.

        A fact read through the context goes through this cache, so repeating a
        read in the same phase returns the cached value instead of issuing another
        command. The cache is recreated at each lockstep step of the apply phase
        (and at each wave step on the wave path), which gives generator-body fact
        reads sequential "act, then read" semantics: a read sees the effect of the
        requests already applied.

        Attributes:
            host (Host): The host the facts are read against.
            phase (str): The phase this cache belongs to: ``"prepare"``,
                ``"apply"`` or ``"wave"``.

        [`get`][reemote.core.FactCache.get] is a coroutine because a fact's
        ``process`` gathers its value asynchronously (over asyncssh in the real
        implementation).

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

            ::: tests.core.test_command_trace.test_fact_cache_emits_fact_trace_once_on_a_miss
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
            The cache key is the fact class plus its arguments, with keyword
            arguments sorted and any mapping argument frozen to its ordered
            ``(key, value)`` pairs by ``_cache_key_part``, so a plain ``dict`` (a
            fact's ``env``, say) caches without being hashable itself. Mapping
            order is preserved because it can decide how the fact renders its
            command.
    """

    def __init__(self, host: Host, phase: str):
        self.host = host
        self.phase = phase  # "prepare" | "apply" | "wave"
        self._data: dict = {}

    async def get(self, fact_cls: type, *args: Any, **kwargs: Any) -> Any:
        """Return the cached fact value, reading the host on first access.

            Args:
                fact_cls (type): The fact class to read.
                *args (Any): Positional arguments forwarded to the fact's
                    ``process``.
                **kwargs (Any): Keyword arguments forwarded to the fact's
                    ``process``.

            **Returns:**

            The fact value: from the cache when this invocation already read it,
            freshly read otherwise.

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

                ::: tests.modules.dnf.test_dnf.test_fact_cache_caches_per_key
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
                Builds the ``self._data`` key from ``fact_cls``, frozen ``args``
                and sorted ``kwargs`` items (all passed through
                ``_cache_key_part``) and awaits ``trace.load_fact`` only on a
                miss; ``load_fact`` runs
                ``fact_cls.process`` and emits a fact trace on success. Values
                are stored as-is with no copy, so a caller mutating a cached
                list or dict would affect later reads in the same step.
        """
        key = (
            fact_cls,
            _cache_key_part(args),
            _cache_key_part(tuple(sorted(kwargs.items()))),
        )
        if key not in self._data:
            value = await load_fact(fact_cls, self.host, *args, **kwargs)
            self._data[key] = value
        return self._data[key]


class DeployRequestError(TypeError):
    """Raised when a deploy body breaks the "yield requests" contract.

        Subclasses ``TypeError``, so a caller handling ``TypeError`` keeps handling
        it. A deploy is a plain sync generator whose body hands the driver exactly
        one [`OperationRequest`][reemote.core.OperationRequest] per ``yield``. The
        driver checks the contract wherever it invokes a deploy body -- in a normal
        run during the prepare phase, before anything is sent:

        - the body returned a non-iterable (typically ``None``) because it calls
          [`op()`][reemote.core.op] without ``yield``, so there is no request stream at all;
        - a yielded item is not an [`OperationRequest`][reemote.core.OperationRequest] -- e.g. an operation called
          without [`op()`][reemote.core.op] (which needs the [`OpContext`][reemote.core.OpContext] only the driver holds),
          or a barrier handed to [`run`][reemote.drivers.run] or to
          [`compose`][reemote.core.compose] / [`sub_deploy`][reemote.core.sub_deploy]
          rather than a wave driver or ``yield from`` role composition;
        - the body built a request with [`op()`][reemote.core.op] and dropped it instead of yielding
          it, leaving the operation silently unscheduled.

        The message names the host, the wrapper or phase where the contract was
        broken, and the offending item type or unyielded-request count. Write
        ``yield op(...)`` for every request, and route barrier-yielding deploys
        to [`run_waves`][reemote.drivers.run_waves] (or compose them with ``yield from`` inside a role
        generator).

        Examples:
            ::: examples.core.waves.dry_one_wave.main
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

            ::: tests.core.test_deploy_request_error.test_yielding_a_non_request_object_is_named_in_the_error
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
            Unyielded requests are caught by ``_RequestCounter``, a per-invocation
            tally keyed by a ``ContextVar``: [`op()`][reemote.core.op] charges every request it
            constructs, the driver charges every item that reaches the sequence,
            and [`compose(..., dedupe=True)`][reemote.core.compose] charges the requests it collapses on
            purpose as ``dropped``. Type checks run in ``_account_request`` and
            ``_require_request``; in apply, several hosts of a lockstep step are
            reported together in one error.
    """


@dataclass
class _RequestCounter:
    """Per-invocation tally of the requests a deploy body built and yielded.

    [`op()`][reemote.core.op] charges every request it constructs to the counter installed for
    the deploy invocation in progress, the driver charges every request that
    actually reaches the sequence, and [`compose(..., dedupe=True)`][reemote.core.compose] charges the
    requests it collapses on purpose. A body that builds a request and loses it
    therefore leaves ``unyielded`` positive, which the driver reports as
    [`DeployRequestError`][reemote.core.DeployRequestError] once the generator is exhausted.

    The counter reaches [`op()`][reemote.core.op] through a ``ContextVar`` because [`op()`][reemote.core.op] sits
    in the deploy body, which the driver only ever calls as an opaque callable;
    set-and-reset-around-the-invocation is the same token discipline
    ``actions._deploy_phase`` uses, so the tally stays per-invocation and
    per-task. Both phases install a counter identically, so it is a pure
    function of the body and never disturbs the determinism guard.
    """

    built: int = 0  # op() calls made while this counter was installed
    yielded: int = 0  # requests the body handed the driver
    dropped: int = 0  # requests a compose dedupe collapsed on purpose

    @property
    def unyielded(self) -> int:
        """Requests built and then lost: never yielded, never deduped.

        Clamped at zero. A body may legitimately hand over requests it built
        outside the tracked invocation -- a module-level list of [`op()`][reemote.core.op] calls
        it then ``yield from`` -- which leaves the tally negative, and a
        negative tally is over-accounting, not a lost request.
        """
        return max(0, self.built - self.yielded - self.dropped)


_REQUEST_COUNTER: ContextVar["_RequestCounter | None"] = ContextVar(
    "reemote_request_counter", default=None
)


def _current_counter() -> "_RequestCounter | None":
    """The counter installed for the deploy invocation in progress, if any."""
    return _REQUEST_COUNTER.get()


@contextmanager
def _tracked_requests(counter: _RequestCounter) -> Iterator[_RequestCounter]:
    """Install ``counter`` as the tally for the deploy body run inside.

    Requests the body builds with [`op()`][reemote.core.op] are charged to it for the duration,
    and the ``ContextVar`` is reset even when the body raises, so a failed
    deploy leaves no counter behind for the next invocation.
    """
    token = _REQUEST_COUNTER.set(counter)
    try:
        yield counter
    finally:
        _REQUEST_COUNTER.reset(token)


def _charge_built() -> None:
    """Charge one built stage item to the deploy invocation's counter, if any.

    Extracted from [`op()`][reemote.core.op] so the barrier constructors in ``stages.py`` share
    the exact increment: an operation request and a barrier are both "built"
    the moment their constructor returns, and both are tallied against the
    deploy invocation building them, so a built-but-unyielded item is caught
    the same way whichever kind it is. Outside a tracked deploy -- a
    module-level constant, a test -- there is no counter and this is a no-op.
    """
    counter = _current_counter()
    if counter is not None:
        counter.built += 1


def _account_request(
    item: Any, counter: "_RequestCounter | None", host_name: str, phase: str
) -> "OperationRequest":
    """Check one item a deploy body produced and charge it to ``counter``.

    The driver calls this on every item the body hands it, in both phases, so
    the type rule is enforced once per yielded request and the yielded count
    stays paired with the [`op()`][reemote.core.op] builds ``_tracked_requests`` tallies.

    ``counter`` is ``None`` for a runtime built without deploy accounting (a
    caller that hand-assembles a [`HostRuntime`][reemote.core.HostRuntime]), which keeps the type check
    while leaving the built-versus-yielded tally untracked.
    """
    if not isinstance(item, OperationRequest):
        raise DeployRequestError(
            f"host {host_name}: the {phase}-phase deploy body yielded {item!r}, "
            f"a {type(item).__name__}, not an OperationRequest; yield the "
            "requests op() builds (yield op(dnf.packages, ...)) and never call "
            "an operation from a deploy body, which needs the OpContext only "
            "the driver holds -- a barrier (fact/act/checkpoint/control) needs "
            "run_waves(), not run()"
        )
    if counter is not None:
        counter.yielded += 1
    return item


def _lost_requests(host_name: str, count: int) -> str:
    """The per-host clause of an unyielded-request report, pluralised."""
    return f"host {host_name} lost {count} built request{'' if count == 1 else 's'}"


def _unyielded_message(details: str, phase: str) -> str:
    """Report requests a deploy body built and lost, naming hosts and phase.

    ``details`` is the per-host part from ``_lost_requests``, already joined for
    an apply-phase step where several hosts lost a request in the same lockstep
    pull.
    """
    return (
        f"{details} -- a {phase}-phase deploy body must yield every request it "
        "builds with op(), because a built-but-unyielded request is silently "
        "dropped: write yield op(...), not op(...)"
    )


@dataclass
class HostRuntime:
    """Per-host state maintained by the two-phase [`run`][reemote.drivers.run] driver.

        One runtime per host is created by the prepare phase and advanced in
        lockstep by the apply phase.

        Attributes:
            host (Host): The host this runtime belongs to.
            generator (Generator): The host's apply-phase deploy generator
                (``deploy(host)``), distinct from the exhausted prepare-phase one.
            fact_cache (FactCache): The phase's
                [`FactCache`][reemote.core.FactCache]; replaced with a fresh cache
                before each apply-phase request pull so generator-body fact reads
                see the effect of earlier steps.
            current_request (OperationRequest | None): The request pulled for the
                current lockstep step; ``None`` once the generator is exhausted.
            current_ctx (OpContext | None): The
                [`OpContext`][reemote.core.OpContext] of the step just
                materialized; ``None`` until then.
            done (bool): ``True`` once the generator is exhausted. Defaults to
                ``False``.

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

            ::: tests.core.test_actions.test_action_in_deploy_raises_in_apply_too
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
            ``_prepare_host`` builds one runtime per host with a fresh
            ``deploy_counter`` (a ``_RequestCounter`` tallying requests built
            versus yielded by this host's apply-phase generator), which
            [`run_apply`][reemote.drivers.run_apply] installs around each request pull. The prepare phase
            runs the built-versus-yielded check first, so a deploy body that loses
            a request is caught in prepare and again here if a caller drives apply
            on a runtime it built itself.
    """

    host: Host
    generator: Generator  # deploy(host) generator
    fact_cache: FactCache
    current_request: OperationRequest | None = None
    current_ctx: OpContext | None = None
    done: bool = False
    deploy_counter: _RequestCounter = field(default_factory=_RequestCounter)


class OperationError(RuntimeError):
    """Raised when an operation's prerequisites are not met on a host.

        Subclasses ``RuntimeError``. An operation may require a capability the
        host does not have -- e.g. ``server.timezone`` requires ``timedatectl``
        and systemd -- or a precondition such as an initialized CA, an
        authenticated session or a unique user id may not hold. Rather than
        silently skipping the host or yielding a command that cannot succeed,
        the operation raises this while materializing.

        In a deploy run, materialization happens in the prepare phase before
        anything is sent, so the run aborts fail-fast like a failed command. The
        message describes the missing prerequisite or conflicting state, naming
        the host, tool, resource or offending value involved (some capability
        checks name only the prerequisite). Install the required tool or configure
        the host prerequisite, or correct the operation arguments (such as
        credentials or a supported target), and re-run.

        Examples:
            ::: examples.core.composition.two_deploy_split.main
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

            ::: tests.core.test_stages.test_an_operation_error_in_a_step_aborts_the_run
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
            Raised both by operation bodies during ``materialize`` (while their
            async generator is consumed into ``commands``) and by
            ``drivers.materialize`` itself before iteration when ``request.func``
            is not an async-generator function, such as an action class wrapped
            in ``op()``. Drivers do not catch or aggregate it, so the first raise
            aborts materialization.
    """


def op(
    func: Callable,
    *,
    name: str = "",
    sudo: Privilege | bool = Privilege.UNSET,
    su: Privilege | bool = Privilege.UNSET,
    doas: Privilege | bool = Privilege.UNSET,
    env: Mapping[str, str] | Iterable[tuple[str, str]] | None = None,
    when: WhenPredicate | tuple[WhenPredicate, ...] | None = None,
    **kwargs: Any,
) -> OperationRequest:
    """Build an [`OperationRequest`][reemote.core.OperationRequest] to yield.

        A deploy script wraps each operation call in [`op`][reemote.core.op] and yields the
        request. The meta-parameters below are consumed by the driver and are
        never forwarded to ``func``; every other keyword argument is passed through
        to the operation.

        Args:
            func (Callable): The operation function to run, e.g. ``dnf.packages``.
            name (str, optional): Human-readable label for plan and log output;
                empty means the formatters fall back to ``func.__name__``.
                Defaults to ``""``.
            sudo (Privilege | bool, optional): Request elevation with ``sudo``;
                ``True`` maps to ``Privilege.ON``, ``False`` to ``Privilege.OFF``
                and the default to ``Privilege.UNSET`` ("no opinion", so a
                [`sub_deploy`][reemote.core.sub_deploy] policy can still fill it
                in). Defaults to ``Privilege.UNSET``.
            su (Privilege | bool, optional): Request elevation with ``su``; same
                tri-state as ``sudo``. Defaults to ``Privilege.UNSET``.
            doas (Privilege | bool, optional): Request elevation with ``doas``;
                same tri-state as ``sudo``. Defaults to ``Privilege.UNSET``.
            env (Mapping[str, str] | Iterable[tuple[str, str]] | None, optional):
                Environment variables for the command the operation runs on the
                target, the counterpart of an Ansible task's ``environment:``
                block (a proxy for an ``apt.packages`` install, say), rendered
                as a shell-quoted ``env K=V ...`` prefix inside any
                ``doas``/``sudo``/``su`` wrapper so they survive escalation. Pass
                a mapping or a sequence of ``(key, value)`` pairs; every name and
                value must be a ``str``. Defaults to ``None``.
            when (WhenPredicate | tuple[WhenPredicate, ...] | None, optional):
                Eligibility guard over static host data: a predicate, a tuple of
                predicates (all must pass), or ``None`` for always eligible. A
                guarded request stays in every host's sequence and the driver skips
                it on hosts that fail the guard. Predicates must be stable function
                objects -- a module-level function, not an inline ``lambda`` -- so
                both phases yield equal requests. Defaults to ``None``.
            **kwargs (Any): Keyword arguments passed through to ``func``; every
                value must be hashable. Collection values must be immutable
                (``packages=("nginx",)``, not ``packages=["nginx"]``) -- a list,
                even nested inside a tuple, is rejected when the request is built.

        **Returns:**

        An [`OperationRequest`][reemote.core.OperationRequest] carrying ``func``,
        the forwarded ``kwargs`` and the normalized meta-parameters.

        Raises:
            UnhashableArgumentError: When a ``kwargs`` value is unhashable.
            TypeError: When an ``env`` entry is not a ``(name, value)`` pair of
                ``str`` values.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/composition/composed_when_guard.py``.
            user-examples -->

            ::: examples.core.composition.composed_when_guard.main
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

            ::: tests.core.test_core.test_op_default_is_unset_and_flags_coerce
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
            Every successful call is charged to the deploy body's
            built-versus-yielded counter when one is installed, which is what lets
            the driver catch a request that was built here and then never yielded
            -- write ``yield op(...)``, not [`op(...)`][reemote.core.op] -- with
            [`DeployRequestError`][reemote.core.DeployRequestError]. Outside a tracked deploy invocation the charge
            is a no-op. A request whose construction raises is not charged, because
            it never entered the sequence either.
    """
    request = OperationRequest(
        func=func,
        kwargs=kwargs,
        name=name,
        sudo=Privilege.coerce(sudo),
        su=Privilege.coerce(su),
        doas=Privilege.coerce(doas),
        env=env,
        when=when,
    )
    # Charged only after construction succeeds: a request the body failed to
    # build never entered the sequence either, so the two sides stay balanced.
    _charge_built()
    return request


def _require_request(item: Any, wrapper: str, host_name: str) -> OperationRequest:
    """Return ``item`` if it is an [`OperationRequest`][reemote.core.OperationRequest], else reject it.

    [`compose`][reemote.core.compose] and [`sub_deploy`][reemote.core.sub_deploy] sequence operation requests; neither has a
    driver to execute a barrier, so a [`fact`](stages.md)/[`act`](stages.md)/[`checkpoint`](stages.md)/
    [`control`](stages.md) reaching one is a structural error and raises
    [`DeployRequestError`][reemote.core.DeployRequestError] -- not the ``AttributeError``
    its missing ``name``/``sudo``/``func`` attributes would otherwise cause deep
    in the transform. The two stay correct when composed *inside* a role
    generator, where ``yield from`` pulls only requests through them, so the
    only way to trip this is to hand a barrier-yielding deploy to them directly.
    """
    if isinstance(item, OperationRequest):
        return item
    raise DeployRequestError(
        f"host {host_name}: {wrapper}() received a {type(item).__name__}; "
        "compose and sub_deploy sequence OperationRequests only -- compose "
        "roles with `yield from` in a role generator, where barriers are legal"
    )


def sub_deploy(
    sub: Callable[[Host], Iterable["StageItem"]],
    *,
    name_prefix: str = "",
    sudo: Privilege | bool = Privilege.UNSET,
    su: Privilege | bool = Privilege.UNSET,
    doas: Privilege | bool = Privilege.UNSET,
    when: WhenPredicate | tuple[WhenPredicate, ...] | None = None,
) -> Callable[[Host], Generator[OperationRequest]]:
    """Wrap a sub-deploy, applying default meta-parameters to its requests.

        The returned callable has the deploy-script shape -- ``(host)`` ->
        generator of [`OperationRequest`][reemote.core.OperationRequest] -- so a
        wrapped sub-deploy nests with ``yield from``, composes with
        [`compose`][reemote.core.compose] and is accepted anywhere a deploy
        function is.

        Args:
            sub (Callable[[Host], Iterable[StageItem]]): The sub-deploy to wrap;
                must yield operation requests, not barriers.
            name_prefix (str, optional): Prepended as ``"<prefix>: "`` to each
                request's plan name; an unnamed request falls back to its
                operation function's name first. Defaults to ``""``.
            sudo (Privilege | bool, optional): Escalation policy for ``sudo``.
                The inner request wins when it has an opinion (``ON`` or ``OFF``);
                the policy fills ``UNSET`` only. ``Privilege.ON`` (or ``True``)
                elevates every request that did not explicitly set ``OFF``/
                ``False``; ``Privilege.OFF`` (or ``False``) leaves an inner ``ON``
                untouched while keeping ``UNSET`` unprivileged; ``UNSET`` passes
                every request through unchanged. Defaults to ``Privilege.UNSET``.
            su (Privilege | bool, optional): Escalation policy for ``su``; same
                inner-wins rule as ``sudo``. Defaults to ``Privilege.UNSET``.
            doas (Privilege | bool, optional): Escalation policy for ``doas``;
                same inner-wins rule as ``sudo``. Defaults to ``Privilege.UNSET``.
            when (WhenPredicate | tuple[WhenPredicate, ...] | None, optional):
                Role-level eligibility guard (like Ansible's block ``when``),
                prepended to each request's own ``when`` tuple. Composes by
                conjunction rather than inner-wins: both wrapper and inner guards
                must pass, so a wrapper can only restrict eligibility, never
                widen it. Defaults to ``None``.

        **Returns:**

        A deploy-shaped callable yielding the wrapped requests with the policy
        applied; nests with ``yield from``.

        Raises:
            DeployRequestError: When the wrapped deploy yields an item that is not
                an [`OperationRequest`][reemote.core.OperationRequest] (a barrier, say): [`sub_deploy`][reemote.core.sub_deploy] has no
                driver to execute barriers. Compose roles with ``yield from``
                inside a role generator, where barriers are legal.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/composition/composed_sudo_policy.py``.
            user-examples -->

            ::: examples.core.composition.composed_sudo_policy.main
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

            ::: tests.core.test_core.test_sub_deploy_prefixes_names_and_falls_back_to_func_name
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
            A pure stream transform over the frozen dataclass:
            ``dataclasses.replace`` produces the modified copies, and the guard
            tuple is concatenated rather than wrapped in a fresh closure so the
            transform stays value-stable across phases and the determinism guard
            holds. ``_require_request`` rejects a non-request item.
    """
    sudo_policy = Privilege.coerce(sudo)
    su_policy = Privilege.coerce(su)
    doas_policy = Privilege.coerce(doas)
    when_policy = _coerce_when(when)

    def wrapper(host: Host) -> Generator[OperationRequest]:
        for request in sub(host):
            request = _require_request(request, "sub_deploy", host.name)
            changes: dict[str, Any] = {}
            if name_prefix:
                base = request.name or request.func.__name__
                changes["name"] = f"{name_prefix}: {base}"
            inherited_sudo = _inherit(sudo_policy, request.sudo)
            if inherited_sudo is not request.sudo:
                changes["sudo"] = inherited_sudo
            inherited_su = _inherit(su_policy, request.su)
            if inherited_su is not request.su:
                changes["su"] = inherited_su
            inherited_doas = _inherit(doas_policy, request.doas)
            if inherited_doas is not request.doas:
                changes["doas"] = inherited_doas
            if when_policy:
                # Conjunction by concatenation: outer guards first, so a
                # skip reports the outermost failing predicate.
                changes["when"] = when_policy + request.when
            yield replace(request, **changes) if changes else request

    return wrapper


def _effective_key(request: OperationRequest) -> tuple:
    """Hashable identity of what a request *executes*, excluding its name.

    ``name`` labels a request in plans and logs but never reaches the host
    ([`command_shell`][reemote.drivers.command_shell] renders the descriptor plus the resolved
    ``sudo``/``su``/``doas`` and the ``env`` prefix only), so two requests with
    the same key run identically. The escalation flags contribute their
    *resolved* decision (``Privilege.elevates``), not the raw tri-state: ``ON``
    separates a request from the rest, while ``OFF`` and ``UNSET`` collapse
    together because both execute unprivileged. The
    ``when`` guard tuple participates as-is: it changes *whether* a request
    executes, so two otherwise-identical requests with different guards are
    not duplicates. ``env`` participates as its normalized tuple: it changes
    the environment the command runs in, so the same operation with and without
    a proxy is not a duplicate.
    [`OperationRequest`][reemote.core.OperationRequest] equality itself stays maximal -- the determinism guard
    pairs full values, tri-state included -- while [`compose`][reemote.core.compose]'s deduplication
    uses this projection.
    """
    return (
        request.func,
        request.args,
        tuple(sorted(request.kwargs.items())),
        request.sudo.elevates(),
        request.su.elevates(),
        request.doas.elevates(),
        request.env,
        request.when,
    )


def compose(
    *subs: Callable[[Host], Iterable["StageItem"]],
    dedupe: bool = False,
) -> Callable[[Host], Generator[OperationRequest]]:
    """Concatenate sub-deploys into one deploy-shaped callable, in order.

        Each ``sub`` is any callable taking a [`Host`][reemote.hosts.Host] and yielding
        [`OperationRequest`][reemote.core.OperationRequest] objects (a deploy
        generator function, or one wrapped by
        [`sub_deploy`][reemote.core.sub_deploy]); their requests are yielded in
        argument order, so composition doubles as an explicit cross-role ordering
        statement (repositories before the packages they provide, say).

        Args:
            *subs (Callable[[Host], Iterable[StageItem]]): The sub-deploys to
                concatenate, yielded in argument order.
            dedupe (bool, optional): Collapse requests to their first occurrence
                by *effective identity*: ``func``, ``args``, ``kwargs``, the
                resolved ``sudo``/``su``/``doas`` decisions (only ``ON`` elevates,
                so ``OFF`` and ``UNSET`` group together), ``env`` and ``when``.
                Plan ``name`` and report ``scope`` are excluded, so roles
                declaring the same prerequisite under different labels still
                collapse to one entry with the first occurrence's label. Full
                request equality stays maximal for the determinism guard.
                Defaults to ``False``.

        **Returns:**

        A deploy-shaped callable yielding every sub-deploy's requests in order.

        Raises:
            DeployRequestError: When a sub-deploy yields an item that is not an
                [`OperationRequest`][reemote.core.OperationRequest] (a barrier, say): [`compose`][reemote.core.compose] sequences
                operation requests only. Compose roles with ``yield from``
                inside a role generator, where barriers are legal.

        Examples:
            <!-- user-examples:
            Examples can be found in ``examples/core/composition/composed_baseline_dedupe.py``.
            user-examples -->

            ::: examples.core.composition.composed_baseline_dedupe.main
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

            ::: tests.core.test_core.test_compose_dedupe_collapses_value_equal_requests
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
            The ``seen`` set is created inside the returned deploy on each
            invocation, so every ``deploy(host)`` call dedupes from scratch and
            both phases produce the identical collapsed sequence. The key comes
            from ``_effective_key(request)``, a hashable projection using
            ``elevates()``; ``_require_request`` rejects non-request items, and
            each dropped duplicate increments the active
            ``_RequestCounter.dropped`` so it is never reported as a lost request.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        seen: set[tuple] = set()
        for sub in subs:
            for request in sub(host):
                request = _require_request(request, "compose", host.name)
                if dedupe:
                    key = _effective_key(request)
                    if key in seen:
                        counter = _current_counter()
                        if counter is not None:
                            counter.dropped += 1
                        continue
                    seen.add(key)
                yield request

    return deploy


__all__ = [
    "Command",
    "DeployRequestError",
    "FactCache",
    "HostRuntime",
    "OpContext",
    "OperationError",
    "OperationRequest",
    "Privilege",
    "UnhashableArgumentError",
    "WhenPredicate",
    "compose",
    "op",
    "sub_deploy",
]
