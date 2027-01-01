# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``core`` module namespace.

Re-exports everything from ``core.py`` so the ``Shell`` fact and its
``ShellResponse`` entry TypedDict are reachable through the package name
alone.
"""

from . import core
from .core import (
    Shell,
    ShellResponse,
)

__all__ = [
    "Shell",
    "ShellResponse",
    "core",
]
