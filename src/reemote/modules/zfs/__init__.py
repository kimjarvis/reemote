# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``zfs`` module namespace.

Re-exports the five facts and four operations so both ``zfs.ZfsPools`` and the
top-level ``reemote.ZfsPools`` spellings are available. Operation functions
are namespace-only at the top level; descriptors are exported everywhere.
"""

from . import zfs
from .zfs import (
    ZfsDatasetCommand,
    ZfsDatasets,
    ZfsFilesystems,
    ZfsPools,
    ZfsSnapshotCommand,
    ZfsSnapshots,
    ZfsVolumes,
    dataset,
    filesystem,
    snapshot,
    volume,
)

__all__ = [
    "ZfsDatasetCommand",
    "ZfsDatasets",
    "ZfsFilesystems",
    "ZfsPools",
    "ZfsSnapshotCommand",
    "ZfsSnapshots",
    "ZfsVolumes",
    "dataset",
    "filesystem",
    "snapshot",
    "volume",
    "zfs",
]
