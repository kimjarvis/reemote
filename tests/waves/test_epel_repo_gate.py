# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Cross-wave coverage for gating EPEL installation on repository presence."""

import importlib

import pytest

from reemote import OperationRequest
from reemote.drivers import ApplyReport
from reemote.rolevars import VarsSet
from reemote.stages import (
    ActionRequest,
    CheckpointRequest,
    ControlRequest,
    FactRequest,
)
from tests.simulated_host import SimulatedHost

WAVE_NAMES = [
    "server",
    "fail2ban",
    "ruff",
    "caddy",
    "fluent_bit",
    "lxc",
    "lxd",
    "pam_u2f",
    "pip",
    "snap",
    "incus",
]


def _repo(repoid: str, enabled: str) -> dict:
    return {
        "repoid": repoid,
        "name": repoid,
        "options": {"enabled": enabled},
        "filename": f"/etc/yum.repos.d/{repoid}.repo",
    }


def _collect_operations(wave_name: str, repositories: list[dict]) -> list:
    pkg = importlib.import_module(f"reemote.provision.{wave_name}")
    pmod = importlib.import_module(
        f"reemote.provision.{wave_name}.provision"
    )
    models = [
        value
        for key, value in vars(pmod).items()
        if key.endswith("ProvisionVars")
        and isinstance(value, type)
        and value.__module__ == pmod.__name__
    ]
    assert len(models) == 1, (wave_name, models)
    vars_set = VarsSet(role=wave_name, values={"h1": models[0]()})

    host = SimulatedHost.from_inventory(
        {
            "host": "h1",
            "family": "RedHat",
            "connection": {"username": "root"},
        }
    )
    host.privilege_tools = {"sudo": "usable"}
    host.repositories = repositories

    gen = pkg.provision(vars_set)(host)
    operations = []
    saw_repo_fact = False
    sent = None
    for _ in range(80):
        try:
            item = gen.send(sent)
        except StopIteration:
            break
        if isinstance(item, FactRequest):
            cls_name = item.fact_cls.__name__
            if cls_name == "DnfRepositories":
                saw_repo_fact = True
                sent = repositories
            elif cls_name in ("DnfPackages", "AptPackages"):
                sent = []
            elif cls_name == "LinuxDistribution":
                sent = {
                    "family": "RedHat",
                    "name": "Red Hat",
                    "release": "9",
                    "major": 9,
                    "minor": 0,
                    "version": "9.0",
                    "codename": "",
                }
            else:
                sent = None
        elif isinstance(item, ActionRequest):
            sent = {"exit_status": 0, "stdout": "", "stderr": ""}
        elif isinstance(item, CheckpointRequest):
            sent = ApplyReport()
        elif isinstance(item, ControlRequest):
            sent = None
        else:
            sent = None
        if isinstance(item, OperationRequest):
            operations.append(item)
    assert saw_repo_fact, f"{wave_name} never read DnfRepositories"
    return operations


@pytest.mark.parametrize("wave_name", WAVE_NAMES)
def test_epel_install_and_marker_skipped_when_epel_repo_enabled(wave_name):
    operations = _collect_operations(
        wave_name,
        [_repo("epel", "1"), _repo("epel-debuginfo", "0")],
    )
    epel_ops = [op.name for op in operations if "EPEL" in op.name]
    assert epel_ops == []


@pytest.mark.parametrize("wave_name", WAVE_NAMES)
@pytest.mark.parametrize(
    "repositories",
    [
        [],
        [_repo("epel", "0"), _repo("epel-debuginfo", "1")],
        [_repo("epel-debuginfo", "1"), _repo("epel-source", "1")],
    ],
    ids=["empty", "epel-disabled", "secondary-only"],
)
def test_epel_install_planned_once_when_epel_repo_not_enabled(
    wave_name, repositories
):
    operations = _collect_operations(wave_name, repositories)
    epel_installs = [
        op for op in operations if op.name == "Install EPEL repository"
    ]
    assert len(epel_installs) == 1
    assert epel_installs[0].kwargs["packages"] == ("epel-release",)
