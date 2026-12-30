# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Griffe extension hiding ``Implementation details`` notes from public docs.

Implementation notes live inside the docstrings of the API (rather than in
``#`` comments after the closing quotes) under a Google-style admonition::

    Note: Implementation details
        Non-obvious implementation detail ...

Griffe parses that block as an admonition section whose title is
``Implementation details`` and renders it as an open ``<details>`` note on the
developer site, where the note is wanted. For user-facing builds, this
extension removes just those parsed admonition sections from each object's
cached ``docstring.parsed`` list before mkdocstrings renders it -- leaving the
rest of the docstring (and the annotated source panels, where enabled)
untouched.

Register it through the Python handler's ``extensions`` option on the user
configs (``zcustom.toml`` and ``zensical.toml``), and omit it from the developer
config (``zcustom_dev.toml``).
"""

from __future__ import annotations

from typing import Any

from griffe import DocstringSectionKind, Extension


class HideImplementationDetails(Extension):
    """Drop ``Implementation details`` admonitions from non-alias objects."""

    def on_module(self, *, mod: Any, **kwargs: Any) -> None:
        """Strip implementation-detail admonitions from a loaded module tree.

        Runs at load time, after the module's members have been collected, so
        classes, methods and functions are all reached in one pass. Aliases are
        skipped: they belong to other modules and may not even be resolvable
        offline.

        Args:
            mod: The loaded module object.
            **kwargs: Forward-compatibility with future griffe hooks.
        """
        self._walk(mod)

    def _walk(self, obj: Any) -> None:
        if getattr(obj, "is_alias", False):
            return
        if getattr(obj, "docstring", None) is not None:
            parsed = obj.docstring.parsed
            keep = [
                section
                for section in parsed
                if not (
                    section.kind is DocstringSectionKind.admonition
                    and section.title == "Implementation details"
                )
            ]
            if len(keep) != len(parsed):
                obj.docstring.parsed = keep
        for member in getattr(obj, "members", {}).values():
            self._walk(member)
