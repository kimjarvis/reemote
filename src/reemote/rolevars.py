# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Typed role variables.
#
# A role's static inputs are a frozen ``pydantic`` model that the role module
# defines -- one field per knob, each with a default, and with UNPREFIXED field
# names. This module is the framework that turns an inventory into one resolved
# model per host; the models themselves belong to each role, not here.
#
# ``resolve_vars(cls, role, inventory, *, overrides)`` builds a ``VarsSet`` by
# layering model defaults < ``roles[role]`` < ``overrides`` for each inventory
# entry and validating the result into ``cls``. The binding channel is the
# entry's ``roles`` key (role name -> bare field-name mapping), so several roles
# keep separate namespaces in one entry and need no key prefixes.
#
# ``overrides`` apply uniformly to every host. Resolved models are frozen so
# values reaching ``op()`` remain hashable (use ``tuple``, not ``list``).

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel

from .hosts import Host, InventoryEntry


class RoleVarsError(ValueError):
    """Raised when a role variable key names no field of the role's model.

        Subclasses ``ValueError`` like [`InventoryError`][reemote.hosts.InventoryError], the other
        inventory-validation failure. [`resolve_vars`][reemote.rolevars.resolve_vars] raises it for a key under
        ``roles.<role>`` that does not bind to a model field -- ``listen_prot``
        for ``listen_port`` -- because silently ignoring it would leave the role
        running on a default the operator meant to override.

        The message names the role, the offending key and every valid field name
        of the role in sorted order. Correct the misspelled key in inventory (or
        remove it to use the default); a bad variable *value* type raises
        pydantic's ``ValidationError`` instead.

        Examples:
            ::: examples.core.waves.vars_typed.main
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

            ::: tests.core.test_rolevars.test_unknown_key_raises_role_vars_error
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
            ``_check_fields`` checks top-level keys against ``cls.model_fields``
            before ``cls.model_validate`` runs, so the error stays a
            [`RoleVarsError`][reemote.rolevars.RoleVarsError] regardless of the model's pydantic ``extra``
            policy; nested mappings and ``overrides`` are validated separately.
    """


@dataclass(frozen=True)
class VarsSet[V: BaseModel]:
    """One resolved variable model per host, plus the role name that bound them.

        A role factory closes over a [`VarsSet`][reemote.rolevars.VarsSet] and looks up its own host's model
        with [`for_host(host)`][reemote.rolevars.VarsSet.for_host] (or
        ``values[host.name]``). Lookup raises ``KeyError`` for a host name the
        inventory did not carry.

        Attributes:
            role (str): The role name these models were resolved under.
            values (Mapping[str, V]): Host name to resolved model mapping; built
                by [`resolve_vars`][reemote.rolevars.resolve_vars] as a read-only ``MappingProxyType``.

        Examples:
            ::: examples.core.waves.vars_typed.main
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

            ::: tests.core.test_rolevars.test_the_role_name_is_recorded_on_the_vars_set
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
            Frozen generic dataclass with no ``__post_init__``: ``frozen=True``
            blocks attribute rebinding on the instance, but ``values`` is only
            read-only when constructed by ``resolve_vars`` (which wraps it in
            ``MappingProxyType``). Hand-constructed ``VarsSet(role, plain_dict)``
            stores the mutable mapping reference as given without copying.
    """

    role: str
    values: Mapping[str, V]  # host name -> resolved model

    def for_host(self, host: Host) -> V:
        """Return the resolved model for ``host`` (keyed by ``host.name``).

            Args:
                host (Host): The host whose model to read.

            **Returns:**

            The ``V`` model instance resolved for ``host.name``.

            Raises:
                KeyError: If ``host.name`` is not in ``values``.

            Examples:
                ::: examples.core.waves.vars_typed.main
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

                ::: tests.core.test_rolevars.test_for_host_reads_by_host_object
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
                Single expression ``self.values[host.name]``, identical to
                ``__getitem__`` (``vars[host.name]`` and ``vars.for_host(host)``
                perform the exact same lookup). Keying by the name string rather
                than the ``Host`` instance avoids hashing ``Host`` and lets a
                role's closed-over ``VarsSet`` serve plain-name lookups too.
        """
        return self.values[host.name]

    def __getitem__(self, host_name: str) -> V:
        """The resolved model for the host named ``host_name``."""
        return self.values[host_name]


def resolve_vars[V: BaseModel](
    cls: type[V],
    role: str,
    inventory: list[dict],
    *,
    overrides: Mapping[str, Any] | None = None,
) -> VarsSet[V]:
    """Resolve one ``cls`` model per inventory entry into a [`VarsSet`][reemote.rolevars.VarsSet].

        Precedence, lowest to highest: model field defaults, then the entry's
        ``roles[role]`` mapping, then ``overrides`` (applied uniformly to every
        host; per-host variation belongs in ``roles[role]``). Keys in each
        entry's ``roles[role]`` mapping must be bare field names of ``cls``.

        Args:
            cls (type[V]): Frozen pydantic model class defining the role's fields.
            role (str): Role key inside each inventory entry's ``roles`` mapping
                (typically the factory's name, e.g. ``"apache"``). An entry
                without that role key uses model defaults plus ``overrides``.
            inventory (list[dict]): Inventory entries, each validated through
                [`InventoryEntry`][reemote.hosts.InventoryEntry].
            overrides (Mapping[str, Any] | None, optional): Bare field values
                merged last for every host. Defaults to ``None``.

        **Returns:**

        [`VarsSet`][reemote.rolevars.VarsSet]`[V]` -- a frozen set whose ``values`` mapping is a read-only
        ``MappingProxyType`` mapping host name to resolved model.

        Raises:
            RoleVarsError: When a key in an entry's ``roles[role]`` mapping names
                no field of ``cls``.
            ValidationError: Raised by pydantic when an inventory entry fails
                [`InventoryEntry`][reemote.hosts.InventoryEntry] validation or a merged variable *value* (or an
                override) fails ``cls`` validation.

        Examples:
            ::: examples.core.waves.vars_typed.main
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

            ::: tests.core.test_rolevars.test_two_roles_resolve_side_by_side_from_one_inventory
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
            Each entry goes through ``InventoryEntry.model_validate`` directly
            (not [`validate_inventory`][reemote.hosts.validate_inventory], so schema failures surface as pydantic
            ``ValidationError`` rather than [`InventoryError`][reemote.hosts.InventoryError]). ``_check_fields``
            checks only ``validated.roles.get(role, {})`` keys against
            ``cls.model_fields`` and returns a ``dict`` copy; ``overrides`` are not
            checked by it and merge via ``{**raw, **(overrides or {})}`` before
            ``cls.model_validate`` (unknown override keys follow ``cls``'s extra
            policy). Keys use ``entry["host"]``.
    """
    values: dict[str, V] = {}
    for entry in inventory:
        validated = InventoryEntry.model_validate(entry)
        raw = _check_fields(cls, role, validated.roles.get(role, {}))
        values[entry["host"]] = cls.model_validate({**raw, **(overrides or {})})
    return VarsSet(role, MappingProxyType(values))


def _check_fields(
    cls: type[BaseModel], role: str, source: Mapping[str, Any]
) -> dict[str, Any]:
    """Return ``source`` verbatim after checking every key names a field of ``cls``.

    The keys arrive bare -- ``roles.<role>`` is already the role's own
    namespace, so there is no prefix to strip -- which lets the typo rule
    cover the whole mapping. A key that is not a field of ``cls`` raises
    [`RoleVarsError`][reemote.rolevars.RoleVarsError] rather than being dropped, so a misspelled variable is
    reported instead of silently defaulting. The check is hand-rolled rather
    than delegated to pydantic so the error stays a [`RoleVarsError`][reemote.rolevars.RoleVarsError] (a
    ``ValueError``, in the inventory-validation family) whatever the model's
    ``model_config`` says about extras, and so the message lists every valid
    name. Nested mappings (a ``vhosts`` item, say) are not checked here; they
    are validated into their own models by ``cls.model_validate``.
    """
    known = set(cls.model_fields)
    for key in source:
        if key not in known:
            raise RoleVarsError(
                f"{key!r} is not a variable of role {role!r}; expected one of "
                f"{', '.join(sorted(known))}"
            )
    return dict(source)


__all__ = [
    "RoleVarsError",
    "VarsSet",
    "resolve_vars",
]
