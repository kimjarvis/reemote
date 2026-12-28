# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``buildx`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``buildx.provision`` and ``buildx.BuildxProvisionVars``
through the package name.
"""

from .provision import BuildxProvisionVars, provision

__all__ = ["BuildxProvisionVars", "provision"]
