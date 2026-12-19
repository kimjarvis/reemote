# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``lxd`` provisioning wave namespace."""

from .provision import LxdProvisionVars, provision

__all__ = ["LxdProvisionVars", "provision"]
