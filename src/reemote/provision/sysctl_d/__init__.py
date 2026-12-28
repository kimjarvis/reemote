# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``sysctl_d`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``sysctl_d.provision`` and
``sysctl_d.SysctlDProvisionVars`` through the package name.
"""

from .provision import SysctlDProvisionVars, provision

__all__ = ["SysctlDProvisionVars", "provision"]
