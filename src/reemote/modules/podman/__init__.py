# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``podman`` module namespace.

Re-exports the Podman facts, operations and command descriptors so both
``podman.PodmanPs``/``podman.container`` and the top-level fact/descriptor
spellings are available.
"""

from . import podman
from .podman import (
    PodmanBuildCommand,
    PodmanComposeCommand,
    PodmanContainerCommand,
    PodmanContainerExecCommand,
    PodmanContainerInspect,
    PodmanImageCommand,
    PodmanImageInspect,
    PodmanImages,
    PodmanNetworkCommand,
    PodmanNetworks,
    PodmanPods,
    PodmanPruneCommand,
    PodmanPs,
    PodmanQuadlets,
    PodmanSystemInfo,
    PodmanVolumeCommand,
    PodmanVolumes,
    build,
    compose,
    container,
    container_exec,
    image,
    network,
    prune,
    volume,
)

__all__ = [
    "PodmanBuildCommand",
    "PodmanComposeCommand",
    "PodmanContainerCommand",
    "PodmanContainerExecCommand",
    "PodmanContainerInspect",
    "PodmanImageCommand",
    "PodmanImageInspect",
    "PodmanImages",
    "PodmanNetworkCommand",
    "PodmanNetworks",
    "PodmanPods",
    "PodmanPruneCommand",
    "PodmanPs",
    "PodmanQuadlets",
    "PodmanSystemInfo",
    "PodmanVolumeCommand",
    "PodmanVolumes",
    "build",
    "compose",
    "container",
    "container_exec",
    "image",
    "network",
    "podman",
    "prune",
    "volume",
]
