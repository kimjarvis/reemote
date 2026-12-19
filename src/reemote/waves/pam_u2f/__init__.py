# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``pam_u2f`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``pam_u2f.provision`` and
``pam_u2f.PamU2fProvisionVars`` through the package name.
"""

from .provision import PamU2fProvisionVars, provision

__all__ = ["PamU2fProvisionVars", "provision"]
