# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``hardware`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``hardware.provision`` and
``hardware.HardwareProvisionVars`` through the package name.
"""

from .provision import HardwareProvisionVars, provision

__all__ = ["HardwareProvisionVars", "provision"]
