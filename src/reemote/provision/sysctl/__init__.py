# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``sysctl`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``sysctl.provision`` and
``sysctl.SysctlProvisionVars`` through the package name.
"""

from .provision import SysctlProvisionVars, provision

__all__ = ["SysctlProvisionVars", "provision"]
