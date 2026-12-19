# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/step_ca/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError, Shell
from reemote.hosts import Host
from reemote.modules import apk, apt, step_ca
from reemote.stages import ActionRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "step_ca" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "step_ca_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "Ubuntu") -> dict:
    return {
        "host": "web1",
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    }


@pytest.mark.parametrize(
    ("args", "expected_present"),
    [
        (["-i", "{inventory}", "-p", "True"], True),
        (["--inventory", "{inventory}", "--present=False"], False),
    ],
)
async def test_main_accepts_the_drop_in_parameters(
    monkeypatch, tmp_path, capsys, args, expected_present
):
    module = load_example()
    inventory = [host_entry()]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    argv = [arg.format(inventory=path) for arg in args]
    await module.main(argv)

    assert calls and calls[0][0] == inventory
    deploy = calls[0][1]
    item = next(deploy(Host(name="web1", family="Ubuntu")))
    if expected_present:
        assert item.func is apt.packages
        assert item.kwargs["packages"] == ("curl",)
        assert item.sudo.elevates() is True
        assert item.doas.elevates() is False
    else:
        assert isinstance(item, ActionRequest)
        assert item.action_cls is Shell
        assert item.kwargs["sudo"] is True
        assert item.kwargs.get("doas", False) is False
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning Smallstep binaries on: web1 ==" in captured.out
        assert "== Smallstep binaries ready (step and step-ca run) ==" in captured.out
    else:
        assert "== Deprovisioning Smallstep binaries on: web1 ==" in captured.out
        assert (
            "== Smallstep binaries removed (host back to its pre-provision state) =="
            in captured.out
        )


async def test_alpine_install_uses_apk_and_doas(monkeypatch, tmp_path):
    module = load_example()
    inventory = [host_entry("Alpine")]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "-p", "True"])

    deploy = calls[0][1]
    items = list(deploy(Host(name="web1", family="Alpine")))
    assert [item.func for item in items] == [apk.packages, step_ca.install_binaries]
    assert items[0].doas.elevates() is True
    assert items[0].sudo.elevates() is False


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_step_ca(inventory)
    await module.deprovision_step_ca(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_items = list(calls[0][1](Host(name="web1", family="RedHat")))
    assert [item.func for item in install_items] == [step_ca.install_binaries]
    remove_item = next(calls[1][1](Host(name="web1", family="RedHat")))
    assert isinstance(remove_item, ActionRequest)
    assert remove_item.kwargs["sudo"] is True


async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, [])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "True"])

    captured = capsys.readouterr()
    assert calls == []
    assert "nothing to provision" in captured.out
    assert "Smallstep binaries ready" not in captured.out


async def test_main_maps_wave_errors_to_exit_one(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])

    async def failing_run_waves(*args, **kwargs):
        raise CommandError("web1", "cmd", 1, "boom")

    monkeypatch.setattr(module, "run_waves", failing_run_waves)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR: command failed on web1" in capsys.readouterr().err


async def test_main_maps_invalid_inventory_to_exit_one(tmp_path, capsys):
    module = load_example()
    path = tmp_path / "inventory.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path


def test_role_key_and_families_match_the_wave():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert module.STEP_CA_PROVISION_ROLE == "step_ca.provision"
