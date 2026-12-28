# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Full-preview tests for the ``incus.provision`` wave (Stage 4, F7).

The existing ``tests/waves/test_incus_provision.py`` covers apply and the
conservative one-wave preview. This module pins the ``preview_barriers=True``
outcome for an Alpine host with ``reboot_if_needed=True``: the bridge probe's
assumed exit 0 skips the reboot lane (including ``WaitForConnection`` and both
incus controls) and the remaining daemon probes plan their steps without IO.
"""

import importlib

from reemote import resolve_vars, run_waves
from reemote.actions import Shell, WaitForConnection
from reemote.provision.incus import IncusProvisionVars
from reemote.provision.incus import provision as provision_wave
from reemote.stages import ActionRequest, ControlRequest
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("reemote.provision.incus.provision")

PROVISION_ROLE = "incus.provision"
ALPINE_PACKAGES = provision_module.ALPINE_PACKAGES
OPENRC_SERVICE_NAME = provision_module.OPENRC_SERVICE_NAME
SHELL_STAND_IN = {"exit_status": 0, "stdout": "", "stderr": ""}


def make_inventory(family: str = "Alpine", host: str = "host1") -> list[dict]:
    return [
        {
            "host": host,
            "family": family,
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def provision_vars(inventory: list[dict], *, reboot_if_needed: bool = True):
    return resolve_vars(
        IncusProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True, "reboot_if_needed": reboot_if_needed},
    )


def make_host(entry: dict) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.linux_distribution = {
        "name": "Alpine",
        "family": "Alpine",
        "major": None,
        "minor": None,
        "release_meta": {},
    }
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.apk_packages = {}
    host.openrc_service_states = {}
    host.openrc_runlevels = {}
    host.remote_files = {}
    host.shell_results = {}
    return host


async def test_full_preview_alpine_skips_reboot_lane_and_all_controls():
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory, reboot_if_needed=True)),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.ran_shells == []
    assert host.apk_packages == {}
    assert host.openrc_service_states == {}
    assert not any(record.truncated for record in report.records)
    assert not any(record.unknown for record in report.records)

    planned = [record for record in report.records if record.planned]
    assert [
        (record.planned.request.name, record.planned.request.func, record.estimated)
        for record in planned
    ] == [
        ("Install Incus", provision_module.apk.packages, False),
        ("Start the Incus service", provision_module.openrc.service, False),
    ]
    assert planned[0].planned.request.kwargs["packages"] == ALPINE_PACKAGES
    assert planned[1].planned.request.kwargs["service"] == OPENRC_SERVICE_NAME

    actions = [
        record
        for record in report.records
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [
        (
            record.barrier.name,
            record.barrier.action_cls,
            record.assumed,
            record.estimated,
            record.outcome,
        )
        for record in actions
    ] == [
        ("Probe bridge support before reboot", Shell, True, False, SHELL_STAND_IN),
        ("Probe the Incus daemon", Shell, True, True, SHELL_STAND_IN),
        ("Probe bridge support", Shell, True, True, SHELL_STAND_IN),
        ("Initialize the Incus daemon", Shell, True, True, SHELL_STAND_IN),
        ("Ensure the default profile root device", Shell, True, True, SHELL_STAND_IN),
        ("Grant the admin socket group to the login user", Shell, True, True, SHELL_STAND_IN),
        ("Give root a subordinate-ID range", Shell, True, True, SHELL_STAND_IN),
    ]
    assert not any(
        isinstance(record.barrier, ControlRequest) for record in report.records
    )
    assert not any(
        isinstance(record.barrier, ActionRequest)
        and record.barrier.action_cls is WaitForConnection
        for record in report.records
    )
    action_names = {record.barrier.name for record in actions}
    assert "Reboot the host" not in action_names
    assert "Wait for the host to reconnect" not in action_names
    assert "Wait for a new boot ID" not in action_names
    assert "Load the bridge module" not in action_names
