# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared helpers for reemote examples."""

from reemote.hosts import Host


def is_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Alpine``."""
    return host.family == "Alpine"


def is_redhat(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``RedHat``."""
    return host.family == "RedHat"


def is_ubuntu(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Ubuntu``."""
    return host.family == "Ubuntu"


BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


__all__ = ["is_alpine", "is_redhat", "is_ubuntu", "privilege_kwargs"]
