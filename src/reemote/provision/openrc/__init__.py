# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``openrc`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``openrc.provision`` and
``openrc.OpenrcProvisionVars`` through the package name.
"""

from .provision import OpenrcProvisionVars, provision

__all__ = ["OpenrcProvisionVars", "provision"]
