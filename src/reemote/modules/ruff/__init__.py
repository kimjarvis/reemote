# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``ruff`` module namespace.

Re-exports the Ruff facts, operations, and command descriptors so deploys can
use ``ruff.RuffVersion``, ``ruff.installed``, and the rest through one import.
"""

from . import ruff
from .ruff import (
    RuffCheckIssues,
    RuffFormatCommand,
    RuffFormatDiff,
    RuffInstallCommand,
    RuffIssue,
    RuffLintCommand,
    RuffPath,
    RuffVersion,
    check,
    config,
    fix,
    format,
    installed,
)

__all__ = [
    "RuffCheckIssues",
    "RuffFormatCommand",
    "RuffFormatDiff",
    "RuffInstallCommand",
    "RuffIssue",
    "RuffLintCommand",
    "RuffPath",
    "RuffVersion",
    "check",
    "config",
    "fix",
    "format",
    "installed",
    "ruff",
]
