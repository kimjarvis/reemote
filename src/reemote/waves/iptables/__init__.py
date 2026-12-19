# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``iptables`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``iptables.provision`` and ``iptables.IptablesProvisionVars``
through the package name.
"""

from .provision import IptablesProvisionVars, provision

__all__ = ["IptablesProvisionVars", "provision"]
