# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``systemd_networkd`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``systemd_networkd.provision`` and
``systemd_networkd.SystemdNetworkdProvisionVars`` through the package name.
"""

from .provision import SystemdNetworkdProvisionVars, provision

__all__ = ["SystemdNetworkdProvisionVars", "provision"]
