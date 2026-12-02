# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""systemd-networkd unit files, link state facts and command descriptors."""

from .systemd_networkd import (
    NetworkctlCommand,
    NetworkdConfig,
    NetworkdFileInstallCommand,
    NetworkdFileRemoveCommand,
    NetworkdFileUploadCommand,
    NetworkdLinkInfo,
    NetworkdLinks,
    NetworkdUnitFile,
    NetworkdUnitInfo,
    NetworkdUnits,
    link_state,
    network_unit,
    reconfigure_links,
    reload,
)

__all__ = [
    "NetworkctlCommand",
    "NetworkdConfig",
    "NetworkdFileInstallCommand",
    "NetworkdFileRemoveCommand",
    "NetworkdFileUploadCommand",
    "NetworkdLinkInfo",
    "NetworkdLinks",
    "NetworkdUnitFile",
    "NetworkdUnitInfo",
    "NetworkdUnits",
    "link_state",
    "network_unit",
    "reconfigure_links",
    "reload",
]
