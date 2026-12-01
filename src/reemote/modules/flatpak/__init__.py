# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``flatpak`` module namespace.

Re-exports everything from ``flatpak.py`` so the facts
(``flatpak.FlatpakPackage``, returning its ``flatpak.FlatpakPackageInfo`` entry
type, ``flatpak.FlatpakPackages``, the bare installed-application ID list, and
``flatpak.FlatpakUpdates``, the IDs with pending updates) and the
``flatpak.packages``/``flatpak.latest`` operations with their typed command
descriptors (``FlatpakInstallCommand``, ``FlatpakUpdateCommand`` and
``FlatpakRemoveCommand``) are reachable through the package name alone. Every
fact and command selects the system or user installation with ``method``.
"""

from . import flatpak
from .flatpak import (
    FlatpakInstallCommand,
    FlatpakPackage,
    FlatpakPackageInfo,
    FlatpakPackages,
    FlatpakRemoveCommand,
    FlatpakUpdateCommand,
    FlatpakUpdates,
    latest,
    packages,
)

__all__ = [
    "FlatpakInstallCommand",
    "FlatpakPackage",
    "FlatpakPackageInfo",
    "FlatpakPackages",
    "FlatpakRemoveCommand",
    "FlatpakUpdateCommand",
    "FlatpakUpdates",
    "flatpak",
    "latest",
    "packages",
]
