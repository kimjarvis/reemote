# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``netplan`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``netplan.provision`` and
``netplan.NetplanProvisionVars`` through the package name.
"""

from .provision import NetplanProvisionVars, provision

__all__ = ["NetplanProvisionVars", "provision"]
