# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared helpers for reemote examples."""

from collections.abc import Iterable, Mapping
from typing import Any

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


def is_ubuntu_or_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Ubuntu`` or ``Alpine``."""
    return host.family in ("Ubuntu", "Alpine")


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Allow only hosts whose static inventory family is ``Ubuntu`` or ``RedHat``."""
    return host.family in ("Ubuntu", "RedHat")


def is_ubuntu_or_redhat_or_alpine(host: Host) -> bool:
    """Allow only hosts whose static inventory family is Ubuntu, RedHat or Alpine."""
    return host.family in ("Ubuntu", "RedHat", "Alpine")


BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def epel_repo_configured(repositories: Iterable[Mapping[str, Any]]) -> bool:
    """Whether an enabled primary EPEL repository is configured in dnf.

    Checks ``DnfRepositories`` entries for the primary ``epel`` section (as
    written by both ``epel-release`` and distro-shipped files such as
    AlmaLinux's ``/etc/yum.repos.d/epel.repo``) rather than the ``epel-release``
    RPM, so a host whose image already configures EPEL skips redundant
    ``epel-release`` requests. Sections with ``enabled=0`` do not count.
    """
    for repo in repositories:
        if str(repo.get("repoid", "")).lower() != "epel":
            continue
        enabled = str(repo.get("options", {}).get("enabled", "1")).strip().lower()
        if enabled not in ("0", "false", "no"):
            return True
    return False


__all__ = [
    "epel_repo_configured",
    "is_alpine",
    "is_redhat",
    "is_ubuntu",
    "is_ubuntu_or_alpine",
    "is_ubuntu_or_redhat",
    "is_ubuntu_or_redhat_or_alpine",
    "privilege_kwargs",
]
