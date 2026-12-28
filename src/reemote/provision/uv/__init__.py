# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``uv`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``uv.provision`` and ``uv.UvProvisionVars`` through the
package name.
"""

from .provision import UvProvisionVars, provision

__all__ = ["UvProvisionVars", "provision"]
