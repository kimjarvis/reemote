# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``apt`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``apt.provision`` and ``apt.AptProvisionVars`` through
the package name.
"""

from .provision import AptProvisionVars, provision

__all__ = ["AptProvisionVars", "provision"]
