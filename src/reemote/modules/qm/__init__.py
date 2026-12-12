# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Proxmox VE virtual machine facts, operations and command descriptors."""

from . import qm
from .qm import (
    QemuCommand,
    QemuLocalNode,
    QemuNextVmId,
    QemuVm,
    QemuVmConfig,
    QemuVmLock,
    QemuVms,
    QemuVmSnapshots,
    QemuVmStatus,
    clone,
    cloudinit,
    config,
    disk,
    rollback,
    snapshot,
    state,
    suspend,
    template,
    unlock,
    vm,
    wait,
)

__all__ = [
    "QemuCommand",
    "QemuLocalNode",
    "QemuNextVmId",
    "QemuVm",
    "QemuVmConfig",
    "QemuVmLock",
    "QemuVmSnapshots",
    "QemuVmStatus",
    "QemuVms",
    "clone",
    "cloudinit",
    "config",
    "disk",
    "qm",
    "rollback",
    "snapshot",
    "state",
    "suspend",
    "template",
    "unlock",
    "vm",
    "wait",
]
