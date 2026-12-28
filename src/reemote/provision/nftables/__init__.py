# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``nftables`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``nftables.provision`` and ``nftables.NftablesProvisionVars``
through the package name.
"""

from .provision import NftablesProvisionVars, provision

__all__ = ["NftablesProvisionVars", "provision"]
