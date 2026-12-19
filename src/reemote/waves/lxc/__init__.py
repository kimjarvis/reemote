# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``lxc`` provisioning wave namespace."""

from .provision import LxcProvisionVars, provision

__all__ = ["LxcProvisionVars", "provision"]
