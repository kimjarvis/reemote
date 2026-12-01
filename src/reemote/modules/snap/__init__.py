# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``snap`` module namespace.

Re-exports everything from ``snap.py`` so the facts
(``snap.SnapPackage``, returning its ``snap.SnapPackageInfo`` entry type,
``snap.SnapPackages``, the bare installed-snap name list, and
``snap.SnapOptions``, the configuration of one snap or the ``system``
namespace), the ``snap.package`` and ``snap.options`` operations and their typed
command descriptors are reachable through the package name alone.
"""

from . import snap
from .snap import (
    SnapInstallCommand,
    SnapOptions,
    SnapOptionsSetCommand,
    SnapPackage,
    SnapPackageInfo,
    SnapPackages,
    SnapRefreshCommand,
    SnapRemoveCommand,
    options,
    package,
)

__all__ = [
    "SnapInstallCommand",
    "SnapOptions",
    "SnapOptionsSetCommand",
    "SnapPackage",
    "SnapPackageInfo",
    "SnapPackages",
    "SnapRefreshCommand",
    "SnapRemoveCommand",
    "options",
    "package",
    "snap",
]
