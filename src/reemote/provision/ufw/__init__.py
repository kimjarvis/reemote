# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``ufw`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``ufw.provision`` and ``ufw.UfwProvisionVars`` through
the package name.
"""

from .provision import UfwProvisionVars, provision

__all__ = ["UfwProvisionVars", "provision"]
