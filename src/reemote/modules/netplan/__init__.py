# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``netplan`` module namespace.

Re-exports everything from ``netplan.py`` so the facts (``NetplanConfig``,
``NetplanRenderer``, ``NetplanFiles`` and the ``NetplanFile`` whole-content
read), the ``netplan.config`` / ``netplan.absent`` / ``netplan.apply``
operations and the typed command descriptors
(``NetplanFileUploadCommand`` / ``NetplanFileInstallCommand`` /
``NetplanFileRemoveCommand`` and ``NetplanGenerateCommand`` /
``NetplanApplyCommand``) are reachable through the package name alone.

Netplan keeps its configuration as root-owned ``0600`` YAML under
``/etc/netplan``, so writing and validating are separated from activating: the
first two operations stage files (and may ``netplan generate`` them), and only
``apply`` -- a request the deploy yields explicitly, ideally with
``use_try=True`` -- touches the live stack.
"""

from . import netplan
from .netplan import (
    NetplanApplyCommand,
    NetplanConfig,
    NetplanFile,
    NetplanFileInstallCommand,
    NetplanFileRemoveCommand,
    NetplanFiles,
    NetplanFileUploadCommand,
    NetplanGenerateCommand,
    NetplanRenderer,
    absent,
    apply,
    config,
)

__all__ = [
    "NetplanApplyCommand",
    "NetplanConfig",
    "NetplanFile",
    "NetplanFileInstallCommand",
    "NetplanFileRemoveCommand",
    "NetplanFileUploadCommand",
    "NetplanFiles",
    "NetplanGenerateCommand",
    "NetplanRenderer",
    "absent",
    "apply",
    "config",
    "netplan",
]
