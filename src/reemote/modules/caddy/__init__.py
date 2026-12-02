# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``caddy`` module namespace."""

from . import caddy
from .caddy import (
    CaddyConfig,
    CaddyConfigInstallCommand,
    CaddyConfigRemoveCommand,
    CaddyConfigUploadCommand,
    CaddyConfigValidateCommand,
    CaddyConfigValidation,
    CaddyPackageCommand,
    CaddyServiceCommand,
    CaddyServiceEnabled,
    CaddyServiceState,
    CaddyUpdateCommand,
    CaddyValidateCommand,
    CaddyVersion,
    config,
    packages,
    service,
    validate,
)

__all__ = [
    "CaddyConfig",
    "CaddyConfigInstallCommand",
    "CaddyConfigRemoveCommand",
    "CaddyConfigUploadCommand",
    "CaddyConfigValidateCommand",
    "CaddyConfigValidation",
    "CaddyPackageCommand",
    "CaddyServiceCommand",
    "CaddyServiceEnabled",
    "CaddyServiceState",
    "CaddyUpdateCommand",
    "CaddyValidateCommand",
    "CaddyVersion",
    "caddy",
    "config",
    "packages",
    "service",
    "validate",
]
