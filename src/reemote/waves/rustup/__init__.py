# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``rustup`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``rustup.provision`` and ``rustup.RustupProvisionVars``
through the package name.
"""

from .provision import RustupProvisionVars, provision

__all__ = ["RustupProvisionVars", "provision"]
