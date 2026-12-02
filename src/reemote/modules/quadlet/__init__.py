# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``quadlet`` module namespace.

Re-exports everything from ``quadlet.py`` so the facts (``QuadletGeneratorPath``,
``QuadletUnits``, ``QuadletGeneratedUnits``, ``QuadletLint`` and
``UserLingerEnabled``, with their entry TypedDicts ``QuadletUnit``/
``QuadletGeneratedUnit``/``QuadletLintEntry``), the ``unit``/``directory``/
``validate``/``service``/``prune`` operations, their typed command descriptors
(``QuadletFileUploadCommand``/``QuadletFileInstallCommand``/
``QuadletFileRemoveCommand``/``QuadletDirectoryCommand``/
``QuadletRemoveTreeCommand``/``QuadletSystemctlCommand``/``QuadletValidateCommand``)
and the ``DEFAULT_SOURCE_PATH``/``QUADLET_SUFFIXES`` constants are reachable
through the package name alone.
"""

from . import quadlet
from .quadlet import (
    DEFAULT_SOURCE_PATH,
    QUADLET_SUFFIXES,
    QuadletDirectoryCommand,
    QuadletFileInstallCommand,
    QuadletFileRemoveCommand,
    QuadletFileUploadCommand,
    QuadletGeneratedUnit,
    QuadletGeneratedUnits,
    QuadletGeneratorPath,
    QuadletLint,
    QuadletLintEntry,
    QuadletRemoveTreeCommand,
    QuadletSystemctlCommand,
    QuadletUnit,
    QuadletUnits,
    QuadletValidateCommand,
    UserLingerEnabled,
    directory,
    prune,
    service,
    unit,
    validate,
)

__all__ = [
    "DEFAULT_SOURCE_PATH",
    "QUADLET_SUFFIXES",
    "QuadletDirectoryCommand",
    "QuadletFileInstallCommand",
    "QuadletFileRemoveCommand",
    "QuadletFileUploadCommand",
    "QuadletGeneratedUnit",
    "QuadletGeneratedUnits",
    "QuadletGeneratorPath",
    "QuadletLint",
    "QuadletLintEntry",
    "QuadletRemoveTreeCommand",
    "QuadletSystemctlCommand",
    "QuadletUnit",
    "QuadletUnits",
    "QuadletValidateCommand",
    "UserLingerEnabled",
    "directory",
    "prune",
    "quadlet",
    "service",
    "unit",
    "validate",
]
