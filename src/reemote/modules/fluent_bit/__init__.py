# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``fluent_bit`` module namespace."""

from . import fluent_bit
from .fluent_bit import (
    DEFAULT_BINARY,
    DEFAULT_CONFIG,
    FluentBitBufferStats,
    FluentBitConfigCheck,
    FluentBitConfigCheckResult,
    FluentBitPackageCommand,
    FluentBitPlugins,
    FluentBitVersion,
    configure,
    install,
    pipeline_include,
    service,
)

__all__ = [
    "DEFAULT_BINARY",
    "DEFAULT_CONFIG",
    "FluentBitBufferStats",
    "FluentBitConfigCheck",
    "FluentBitConfigCheckResult",
    "FluentBitPackageCommand",
    "FluentBitPlugins",
    "FluentBitVersion",
    "configure",
    "fluent_bit",
    "install",
    "pipeline_include",
    "service",
]
