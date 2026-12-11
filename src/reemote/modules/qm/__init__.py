# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Proxmox VE virtual machine facts, operations and command descriptors."""

from . import qm
from .qm import (
    QemuCommand,
    QemuNextVmId,
    QemuVm,
    QemuVmConfig,
    QemuVms,
    QemuVmSnapshots,
    QemuVmStatus,
    clone,
    config,
    disk,
    rollback,
    snapshot,
    state,
    vm,
)

__all__ = [
    "QemuCommand",
    "QemuNextVmId",
    "QemuVm",
    "QemuVmConfig",
    "QemuVmSnapshots",
    "QemuVmStatus",
    "QemuVms",
    "clone",
    "config",
    "disk",
    "qm",
    "rollback",
    "snapshot",
    "state",
    "vm",
]
