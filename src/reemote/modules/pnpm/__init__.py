# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``pnpm`` module namespace.

Re-exports the ``PnpmPackages`` fact (with its ``PnpmPackageInfo`` entry type),
``PnpmModulesUpToDate``, ``PnpmOutdated`` (with ``PnpmOutdatedInfo``),
``PnpmVersion`` and the pnpm operations from ``pnpm.py``.
"""

from . import pnpm
from .pnpm import (
    PnpmInstallCommand,
    PnpmModulesUpToDate,
    PnpmOutdated,
    PnpmOutdatedInfo,
    PnpmPackageInfo,
    PnpmPackages,
    PnpmProjectInstallCommand,
    PnpmProjectUpdateCommand,
    PnpmRemoveCommand,
    PnpmRunCommand,
    PnpmUpdateCommand,
    PnpmVersion,
    install,
    packages,
    run,
    update,
)

__all__ = [
    "PnpmInstallCommand",
    "PnpmModulesUpToDate",
    "PnpmOutdated",
    "PnpmOutdatedInfo",
    "PnpmPackageInfo",
    "PnpmPackages",
    "PnpmProjectInstallCommand",
    "PnpmProjectUpdateCommand",
    "PnpmRemoveCommand",
    "PnpmRunCommand",
    "PnpmUpdateCommand",
    "PnpmVersion",
    "install",
    "packages",
    "pnpm",
    "run",
    "update",
]
