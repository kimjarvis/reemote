# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``fluent_bit`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``fluent_bit.provision`` and
``fluent_bit.FluentBitProvisionVars`` through the package name.
"""

from .provision import FluentBitProvisionVars, provision

__all__ = ["FluentBitProvisionVars", "provision"]
