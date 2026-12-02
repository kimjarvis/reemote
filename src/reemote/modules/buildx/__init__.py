# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``buildx`` module namespace.

Re-exports Docker Buildx facts, operations and command descriptors so both
``buildx.BuildxBuilders``/``buildx.builder`` and the top-level fact/descriptor
spellings are available.
"""

from . import buildx
from .buildx import (
    BuildxActiveBuilder,
    BuildxAvailable,
    BuildxBuildCommand,
    BuildxBuilder,
    BuildxBuilderCommand,
    BuildxBuilders,
    BuildxDiskUsage,
    BuildxDiskUsageInfo,
    BuildxPruneCommand,
    build,
    builder,
    prune,
    use,
)

__all__ = [
    "BuildxActiveBuilder",
    "BuildxAvailable",
    "BuildxBuildCommand",
    "BuildxBuilder",
    "BuildxBuilderCommand",
    "BuildxBuilders",
    "BuildxDiskUsage",
    "BuildxDiskUsageInfo",
    "BuildxPruneCommand",
    "build",
    "builder",
    "buildx",
    "prune",
    "use",
]
