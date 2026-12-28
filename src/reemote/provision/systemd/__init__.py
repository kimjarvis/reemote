# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``systemd`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``systemd.provision`` and
``systemd.SystemdProvisionVars`` through the package name.
"""

from .provision import SystemdProvisionVars, provision

__all__ = ["SystemdProvisionVars", "provision"]
