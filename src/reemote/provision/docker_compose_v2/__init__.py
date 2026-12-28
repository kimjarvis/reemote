# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``docker_compose_v2`` wave namespace.

Re-exports the wave factory and its role variables from ``provision.py`` so
they are reachable as ``docker_compose_v2.provision`` and
``docker_compose_v2.DockerComposeV2ProvisionVars`` through the package name.
"""

from .provision import DockerComposeV2ProvisionVars, provision

__all__ = ["DockerComposeV2ProvisionVars", "provision"]
