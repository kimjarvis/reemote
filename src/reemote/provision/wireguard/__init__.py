# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``wireguard`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``wireguard.provision`` and
``wireguard.WireguardProvisionVars`` through the package name.
"""

from .provision import WireguardProvisionVars, provision

__all__ = ["WireguardProvisionVars", "provision"]
