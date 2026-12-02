# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Logrotate facts, operations and command descriptors."""

from . import logrotate
from .logrotate import (
    LogrotateConfig,
    LogrotateInstallCommand,
    LogrotateRemoveCommand,
    LogrotateRotateCommand,
    LogrotateRule,
    LogrotateServiceCommand,
    LogrotateStatus,
    LogrotateStatusEntry,
    LogrotateUploadCommand,
    LogrotateValidateCommand,
    LogrotateVersion,
    rotate,
    rule,
    service,
    validate,
)

__all__ = [
    "LogrotateConfig",
    "LogrotateInstallCommand",
    "LogrotateRemoveCommand",
    "LogrotateRotateCommand",
    "LogrotateRule",
    "LogrotateServiceCommand",
    "LogrotateStatus",
    "LogrotateStatusEntry",
    "LogrotateUploadCommand",
    "LogrotateValidateCommand",
    "LogrotateVersion",
    "logrotate",
    "rotate",
    "rule",
    "service",
    "validate",
]
