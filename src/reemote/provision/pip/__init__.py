# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``pip`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``pip.provision`` and ``pip.PipProvisionVars`` through
the package name.
"""

from .provision import PipProvisionVars, provision

__all__ = ["PipProvisionVars", "provision"]
