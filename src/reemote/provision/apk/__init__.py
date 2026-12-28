# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``apk`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``apk.provision`` and ``apk.ApkProvisionVars`` through
the package name.
"""

from .provision import ApkProvisionVars, provision

__all__ = ["ApkProvisionVars", "provision"]
