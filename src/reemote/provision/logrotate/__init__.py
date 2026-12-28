# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``logrotate`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``logrotate.provision`` and
``logrotate.LogrotateProvisionVars`` through the package name.
"""

from .provision import LogrotateProvisionVars, provision

__all__ = ["LogrotateProvisionVars", "provision"]
