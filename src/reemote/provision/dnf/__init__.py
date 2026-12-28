# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``dnf`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``dnf.provision`` and ``dnf.DnfProvisionVars`` through
the package name.
"""

from .provision import DnfProvisionVars, provision

__all__ = ["DnfProvisionVars", "provision"]
