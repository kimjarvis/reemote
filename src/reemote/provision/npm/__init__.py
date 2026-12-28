# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``npm`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``npm.provision`` and ``npm.NpmProvisionVars`` through
the package name.
"""

from .provision import NpmProvisionVars, provision

__all__ = ["NpmProvisionVars", "provision"]
