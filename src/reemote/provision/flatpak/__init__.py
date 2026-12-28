# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``flatpak`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``flatpak.provision`` and ``flatpak.FlatpakProvisionVars``
through the package name.
"""

from .provision import FlatpakProvisionVars, provision

__all__ = ["FlatpakProvisionVars", "provision"]
