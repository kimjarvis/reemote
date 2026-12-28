# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``mysql`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``mysql.provision`` and ``mysql.MysqlProvisionVars``
through the package name.
"""

from .provision import MysqlProvisionVars, provision

__all__ = ["MysqlProvisionVars", "provision"]
