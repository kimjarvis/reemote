"""Restore file-path Examples pointers and drop pytest Examples on user builds.

Core docstrings carry developer-only ``Examples:`` sections whose body links to
a pytest and embeds that test's source via a nested autodoc block. Sections that
replaced a file-path pointer keep the original pointer inside an HTML comment
pair (``<!-- user-examples:`` ... ``user-examples -->``). This extension:

- restores that original pointer text verbatim when the markers are present, so
  User and main pages render exactly the ``Examples:`` section they had before;
- drops any other ``Examples:`` section carrying a pytest autodoc block (one
  added for a symbol that previously had no ``Examples:`` section), leaving
  unrelated ``Examples:`` code snippets elsewhere untouched.
"""

from __future__ import annotations

import re
from typing import Any

from griffe import DocstringSectionKind, Extension

_USER_EXAMPLES_RE = re.compile(
    r"<!-- user-examples:\n(.*?)\nuser-examples -->", re.DOTALL
)
_PYTEST_AUTODOC_RE = re.compile(r"(?m)^::: tests\.")


class HidePytestExamples(Extension):
    """Strip developer pytest example links/blocks from Examples sections."""

    def on_module(self, *, mod: Any, **kwargs: Any) -> None:
        self._walk(mod)

    def _walk(self, obj: Any) -> None:
        if getattr(obj, "is_alias", False):
            return
        docstring = getattr(obj, "docstring", None)
        if docstring is not None:
            keep = []
            changed = False
            for section in docstring.parsed:
                if section.kind is DocstringSectionKind.examples:
                    body = "\n\n".join(
                        value
                        for kind, value in section.value
                        if kind is DocstringSectionKind.text
                    )
                    match = _USER_EXAMPLES_RE.search(body)
                    if match is not None:
                        section.value = [(DocstringSectionKind.text, match.group(1))]
                        keep.append(section)
                        changed = True
                        continue
                    if _PYTEST_AUTODOC_RE.search(body) is not None:
                        changed = True
                        continue
                keep.append(section)
            if changed:
                docstring.parsed = keep
        for member in getattr(obj, "members", {}).values():
            self._walk(member)
