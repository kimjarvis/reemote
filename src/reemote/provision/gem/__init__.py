# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``gem`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``gem.provision`` and ``gem.GemProvisionVars`` through
the package name.
"""

from .provision import GemProvisionVars, provision

__all__ = ["GemProvisionVars", "provision"]