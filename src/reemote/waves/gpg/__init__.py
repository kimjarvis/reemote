# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``gpg`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``gpg.provision`` and ``gpg.GpgProvisionVars``
through the package name.
"""

from .provision import GpgProvisionVars, provision

__all__ = ["GpgProvisionVars", "provision"]
