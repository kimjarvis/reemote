# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``tailscale`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``tailscale.provision`` and
``tailscale.TailscaleProvisionVars`` through the package name.
"""

from .provision import TailscaleProvisionVars, provision

__all__ = ["TailscaleProvisionVars", "provision"]
