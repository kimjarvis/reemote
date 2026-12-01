# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tailscale facts, runtime configuration operations and command descriptors."""

from .tailscale import (
    TailscaleAuthenticateCommand,
    TailscaleAuthUploadCommand,
    TailscaleConnectionCommand,
    TailscaleIPs,
    TailscalePeerCount,
    TailscalePrefs,
    TailscalePrefsInfo,
    TailscaleSetCommand,
    TailscaleStatus,
    TailscaleStatusInfo,
    configure_ip_forwarding,
    configure_node,
    ensure_authenticated,
    ensure_connection_state,
)

__all__ = [
    "TailscaleAuthUploadCommand",
    "TailscaleAuthenticateCommand",
    "TailscaleConnectionCommand",
    "TailscaleIPs",
    "TailscalePeerCount",
    "TailscalePrefs",
    "TailscalePrefsInfo",
    "TailscaleSetCommand",
    "TailscaleStatus",
    "TailscaleStatusInfo",
    "configure_ip_forwarding",
    "configure_node",
    "ensure_authenticated",
    "ensure_connection_state",
]
