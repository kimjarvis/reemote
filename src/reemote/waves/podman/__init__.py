# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``podman`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``podman.provision`` and ``podman.PodmanProvisionVars``
through the package name.
"""

from .provision import PodmanProvisionVars, provision

__all__ = ["PodmanProvisionVars", "provision"]
