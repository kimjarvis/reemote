# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``npm`` module namespace.

Re-exports everything from ``npm.py`` so the ``NpmPackages`` and
``NpmOutdated`` facts (returning ``NpmPackageInfo``/``NpmOutdatedInfo``
entries), the ``npm.packages`` operation and its typed command descriptors
(``npm.NpmInstallCommand``, ``npm.NpmUpdateCommand``,
``npm.NpmRemoveCommand``, ``npm.NpmPackageJsonCommand``,
``npm.NpmCiCommand``) are reachable through the package name alone.
"""

from . import npm
from .npm import (
    NpmCiCommand,
    NpmInstallCommand,
    NpmOutdated,
    NpmOutdatedInfo,
    NpmPackageInfo,
    NpmPackageJsonCommand,
    NpmPackages,
    NpmRemoveCommand,
    NpmUpdateCommand,
    packages,
)

__all__ = [
    "NpmCiCommand",
    "NpmInstallCommand",
    "NpmOutdated",
    "NpmOutdatedInfo",
    "NpmPackageInfo",
    "NpmPackageJsonCommand",
    "NpmPackages",
    "NpmRemoveCommand",
    "NpmUpdateCommand",
    "npm",
    "packages",
]
