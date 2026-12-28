# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``systemd_journald`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``systemd_journald.provision`` and
``systemd_journald.SystemdJournaldProvisionVars`` through the package name.
"""

from .provision import SystemdJournaldProvisionVars, provision

__all__ = ["SystemdJournaldProvisionVars", "provision"]
