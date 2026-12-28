# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``git`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``git.provision`` and ``git.GitProvisionVars`` through
the package name.
"""

from .provision import GitProvisionVars, provision

__all__ = ["GitProvisionVars", "provision"]
