# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The WireGuard facts, operations and typed command descriptors."""

from . import wireguard
from .wireguard import (
    WireguardConfig,
    WireguardConfigInstallCommand,
    WireguardConfigRemoveCommand,
    WireguardConfigUploadCommand,
    WireguardForwardingCommand,
    WireguardInstallCommand,
    WireguardInterfaces,
    WireguardKeypairCommand,
    WireguardMetadataCommand,
    WireguardPeerConfig,
    WireguardPeerInfo,
    WireguardPeers,
    WireguardPublicKey,
    WireguardServiceCommand,
    WireguardServiceState,
    WireguardSyncPeersCommand,
    configure_interface,
    ensure_keypair,
    install_wireguard,
    manage_service,
    sync_peers,
)

__all__ = [
    "WireguardConfig",
    "WireguardConfigInstallCommand",
    "WireguardConfigRemoveCommand",
    "WireguardConfigUploadCommand",
    "WireguardForwardingCommand",
    "WireguardInstallCommand",
    "WireguardInterfaces",
    "WireguardKeypairCommand",
    "WireguardMetadataCommand",
    "WireguardPeerConfig",
    "WireguardPeerInfo",
    "WireguardPeers",
    "WireguardPublicKey",
    "WireguardServiceCommand",
    "WireguardServiceState",
    "WireguardSyncPeersCommand",
    "configure_interface",
    "ensure_keypair",
    "install_wireguard",
    "manage_service",
    "sync_peers",
    "wireguard",
]
