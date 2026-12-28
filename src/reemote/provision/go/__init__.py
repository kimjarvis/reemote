# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``go`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``go.provision`` and ``go.GoProvisionVars`` through the
package name.
"""

from .provision import GoProvisionVars, provision

__all__ = ["GoProvisionVars", "provision"]
