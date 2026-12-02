# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``pam_u2f`` module namespace.

Re-exports the four facts, four operations and their typed command descriptors.
"""

from . import pam_u2f
from .pam_u2f import (
    PamServiceU2fRule,
    PamU2fConfig,
    PamU2fFileInstallCommand,
    PamU2fFilePermissionsCommand,
    PamU2fFileUploadCommand,
    PamU2fInstallCommand,
    PamU2fInstalled,
    PamU2fMappings,
    configure_pam_u2f,
    enable_pam_u2f_service,
    install_pam_u2f,
    sync_u2f_mappings,
)

__all__ = [
    "PamServiceU2fRule",
    "PamU2fConfig",
    "PamU2fFileInstallCommand",
    "PamU2fFilePermissionsCommand",
    "PamU2fFileUploadCommand",
    "PamU2fInstallCommand",
    "PamU2fInstalled",
    "PamU2fMappings",
    "configure_pam_u2f",
    "enable_pam_u2f_service",
    "install_pam_u2f",
    "pam_u2f",
    "sync_u2f_mappings",
]
