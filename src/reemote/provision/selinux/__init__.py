# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``selinux`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``selinux.provision`` and
``selinux.SelinuxProvisionVars`` through the package name.
"""

from .provision import SelinuxProvisionVars, provision

__all__ = ["SelinuxProvisionVars", "provision"]
