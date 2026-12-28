# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``zfs`` provisioning wave namespace."""

from .provision import ZfsProvisionVars, provision

__all__ = ["ZfsProvisionVars", "provision"]
