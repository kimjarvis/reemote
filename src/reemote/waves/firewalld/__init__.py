# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``firewalld`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``firewalld.provision`` and
``firewalld.FirewalldProvisionVars`` through the package name.
"""

from .provision import FirewalldProvisionVars, provision

__all__ = ["FirewalldProvisionVars", "provision"]
