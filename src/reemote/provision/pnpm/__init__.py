# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``pnpm`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``pnpm.provision`` and ``pnpm.PnpmProvisionVars``
through the package name.
"""

from .provision import PnpmProvisionVars, provision

__all__ = ["PnpmProvisionVars", "provision"]
