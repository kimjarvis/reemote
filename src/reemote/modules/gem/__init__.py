# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``gem`` module namespace.

Re-exports everything from ``gem.py`` so the facts (``gem.GemPackages``,
``gem.GemRemoteVersions``, ``gem.GemUserInstallDir`` and ``gem.GemHome``,
returning ``gem.GemPackageInfo`` entries or a directory), the ``gem.packages``
operation and its typed command descriptors (``gem.GemInstallCommand``,
``gem.GemUpdateCommand``, ``gem.GemRemoveCommand``) are reachable through
the package name alone.
"""

from . import gem
from .gem import (
    GemHome,
    GemInstallCommand,
    GemPackageInfo,
    GemPackages,
    GemRemoteVersions,
    GemRemoveCommand,
    GemUpdateCommand,
    GemUserInstallDir,
    packages,
)

__all__ = [
    "GemHome",
    "GemInstallCommand",
    "GemPackageInfo",
    "GemPackages",
    "GemRemoteVersions",
    "GemRemoveCommand",
    "GemUpdateCommand",
    "GemUserInstallDir",
    "gem",
    "packages",
]
