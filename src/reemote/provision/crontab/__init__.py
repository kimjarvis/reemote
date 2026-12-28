# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``crontab`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``crontab.provision`` and ``crontab.CrontabProvisionVars``
through the package name.
"""

from .provision import CrontabProvisionVars, provision

__all__ = ["CrontabProvisionVars", "provision"]
