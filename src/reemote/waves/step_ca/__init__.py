# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``step_ca`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``step_ca.provision`` and ``step_ca.StepCaProvisionVars``
through the package name.
"""

from .provision import StepCaProvisionVars, provision

__all__ = ["StepCaProvisionVars", "provision"]
