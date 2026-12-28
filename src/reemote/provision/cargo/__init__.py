# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``cargo`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``cargo.provision`` and ``cargo.CargoProvisionVars``
through the package name.
"""

from .provision import CargoProvisionVars, provision

__all__ = ["CargoProvisionVars", "provision"]
