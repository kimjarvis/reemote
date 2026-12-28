# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``dev_hosts`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``dev_hosts.provision`` and
``dev_hosts.DevHostsProvisionVars`` through the package name.
"""

from .provision import DevHostsProvisionVars, provision

__all__ = ["DevHostsProvisionVars", "provision"]
