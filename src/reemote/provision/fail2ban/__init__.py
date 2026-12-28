# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``fail2ban`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``fail2ban.provision`` and
``fail2ban.Fail2banProvisionVars`` through the package name.
"""

from .provision import Fail2banProvisionVars, provision

__all__ = ["Fail2banProvisionVars", "provision"]
