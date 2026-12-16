# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Regression tests for pam_u2f EPEL detection and teardown gating.

AlmaLinux 10 altarch preinstalls EPEL as ``epel-release-almalinux-altarch``
(which provides ``epel-release``) instead of a package literally named
``epel-release``. The provisioning preflight and the install example's
pre-demo snapshot must recognize that package as existing EPEL, and
deprovisioning must leave it in place when this helper left no marker.
"""

import importlib.util
import json
import sys
from pathlib import Path

from reemote import DnfPackages, PamU2fInstalled

_MODULE_DIR = (
    Path(__file__).resolve().parents[1] / "examples" / "modules" / "pam_u2f"
)
_ALTARCH_PACKAGES = [
    {
        "name": "epel-release-almalinux-altarch",
        "versions": ["10-9.el10.alma_altarch"],
    },
    {"name": "pam-u2f", "versions": ["1.3.0-6.el10_0.alma_altarch"]},
    {"name": "pamu2fcfg", "versions": ["1.3.0-6.el10_0.alma_altarch"]},
]
_INVENTORY = [{"host": "alma10", "family": "RedHat", "connection": {}}]


def _load_example(name: str, filename: str):
    path = _MODULE_DIR / filename
    spec = importlib.util.spec_from_file_location(f"_example_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    saved_path = list(sys.path)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = saved_path
    return module


install = _load_example("pam_u2f_install", "pam_u2f_install.py")
provision = _load_example("provision_pam_u2f", "provision_pam_u2f.py")


def test_epel_release_detection_recognizes_almalinux_altarch():
    assert provision.epel_release_installed(["epel-release"])
    assert provision.epel_release_installed(
        ["epel-release-almalinux-altarch"]
    )
    assert not provision.epel_release_installed(["pam-u2f", "pamu2fcfg"])
    assert install.epel_release_installed is not None
    assert install.epel_release_installed(
        ["epel-release-almalinux-altarch"]
    )


async def test_provisioner_recognizes_preexisting_altarch_epel(monkeypatch):
    requests: list = []

    async def fake_gather_fact(hosts, fact, **kwargs):
        assert fact is DnfPackages
        return {host.name: _ALTARCH_PACKAGES for host in hosts}

    async def fake_run(entries, deploy):
        for entry in entries:
            requests.append(list(deploy(provision.Host.from_inventory(entry))))

    monkeypatch.setattr(provision, "gather_fact", fake_gather_fact)
    monkeypatch.setattr(provision, "run", fake_run)
    monkeypatch.setattr(provision, "PAM_U2F_WAS_INSTALLED", {})
    monkeypatch.setattr(provision, "EPEL_WAS_MISSING", {})

    await provision.provision_pam_u2f(_INVENTORY)

    assert provision.EPEL_WAS_MISSING == {"alma10": False}
    assert [request.name for request in requests[0]] == [
        "Install EPEL repository",
        "Install pam-u2f packages",
    ]


async def test_deprovision_without_marker_preserves_preexisting_altarch_epel(
    monkeypatch,
):
    requests: list = []

    async def fake_gather_fact(hosts, fact, *args):
        assert fact is provision.File
        assert args == (provision.EPEL_STATE_PATH,)
        return {host.name: None for host in hosts}

    async def fake_run(entries, deploy):
        for entry in entries:
            requests.append(list(deploy(provision.Host.from_inventory(entry))))

    monkeypatch.setattr(provision, "gather_fact", fake_gather_fact)
    monkeypatch.setattr(provision, "run", fake_run)
    monkeypatch.setattr(provision, "EPEL_MARKER_PRESENT", {})

    await provision.deprovision_pam_u2f(_INVENTORY)

    assert provision.EPEL_MARKER_PRESENT == {"alma10": False}
    assert [request.name for request in requests[0]] == [
        "Remove pam-u2f packages",
    ]


async def test_install_example_reports_preexisting_altarch_epel(
    monkeypatch, tmp_path, capsys
):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(json.dumps(_INVENTORY), encoding="utf-8")
    run_calls: list[dict] = []

    async def fake_gather_values(inventory, fact, **kwargs):
        if fact is PamU2fInstalled:
            assert kwargs == {"elevated": False}
            return {"alma10": True}
        assert fact is DnfPackages
        assert kwargs == {"elevated": False, "families": ("RedHat",)}
        return {"alma10": _ALTARCH_PACKAGES}

    async def fake_run_example(inventory, deploy, *, check=False, cleanup=None):
        run_calls.append(
            {"inventory": inventory, "check": check, "cleanup": cleanup}
        )

    monkeypatch.setattr(install, "gather_values", fake_gather_values)
    monkeypatch.setattr(install, "run_example", fake_run_example)
    monkeypatch.setattr(install, "ORIGINAL_INSTALLED", {})
    monkeypatch.setattr(install, "ORIGINAL_EPEL", {})

    await install.main(["--inventory", str(inventory_path), "--check"])

    output = capsys.readouterr().out
    assert install.ORIGINAL_EPEL == {"alma10": True}
    assert '"epel_installed": true' in output
    assert '"module_installed": true' in output
    assert run_calls == [
        {
            "inventory": _INVENTORY,
            "check": True,
            "cleanup": install.restore_deploy,
        }
    ]
