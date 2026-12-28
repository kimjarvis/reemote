# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``incus`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``incus.provision`` and ``incus.IncusProvisionVars``
through the package name.
"""

from .provision import IncusProvisionVars, provision

__all__ = ["IncusProvisionVars", "provision"]
