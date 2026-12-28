# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``quadlet`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``quadlet.provision`` and ``quadlet.QuadletProvisionVars``
through the package name.
"""

from .provision import QuadletProvisionVars, provision

__all__ = ["QuadletProvisionVars", "provision"]
