# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""The ``crowdsec`` module namespace.

Re-exports the CrowdSec facts, operations and typed command descriptors so a
deploy can use ``crowdsec.decision`` and ``crowdsec.CrowdSecCollections`` through
the package name alone.
"""

from . import crowdsec
from .crowdsec import (
    CrowdSecAcquisConfigFile,
    CrowdSecAcquisInstallCommand,
    CrowdSecAcquisUploadCommand,
    CrowdSecBouncerCommand,
    CrowdSecBouncers,
    CrowdSecCollectionCommand,
    CrowdSecCollections,
    CrowdSecDecisionCommand,
    CrowdSecDecisions,
    CrowdSecHubCommand,
    CrowdSecHubStatus,
    CrowdSecMachineAddCommand,
    CrowdSecMachineCommand,
    CrowdSecMachinePasswordCommand,
    CrowdSecMachines,
    CrowdSecVersion,
    acquis_config,
    bouncer,
    collection,
    collections,
    decision,
    hub_upgrade,
    machine,
)

__all__ = [
    "CrowdSecAcquisConfigFile",
    "CrowdSecAcquisInstallCommand",
    "CrowdSecAcquisUploadCommand",
    "CrowdSecBouncerCommand",
    "CrowdSecBouncers",
    "CrowdSecCollectionCommand",
    "CrowdSecCollections",
    "CrowdSecDecisionCommand",
    "CrowdSecDecisions",
    "CrowdSecHubCommand",
    "CrowdSecHubStatus",
    "CrowdSecMachineAddCommand",
    "CrowdSecMachineCommand",
    "CrowdSecMachinePasswordCommand",
    "CrowdSecMachines",
    "CrowdSecVersion",
    "acquis_config",
    "bouncer",
    "collection",
    "collections",
    "crowdsec",
    "decision",
    "hub_upgrade",
    "machine",
]
