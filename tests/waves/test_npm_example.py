# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/npm/provision.py``."""

import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import apt, dnf
from reemote.stages import ActionRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "npm" / "provision.py"

wave_module = importlib.import_module("reemote.provision.npm.provision")
NPM_PROBE_COMMAND = wave_module.NPM_PROBE_COMMAND


def load_example():
    spec = importlib.util.spec_from_file_location(
        "npm_wave_provision_example", EXAMPLE_PATH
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
    generator = deploy(Host(name="web1", family="Ubuntu"))
    first = next(generator)
    assert first.func is apt.packages
    assert first.kwargs.get("present", True) is expected_present
    if expected_present:
        assert first.kwargs["packages"] == ("nodejs",)
        probe = generator.send(None)
        assert isinstance(probe, ActionRequest)
        assert probe.kwargs["command"] == NPM_PROBE_COMMAND
        second = generator.send(
            {"exit_status": 0, "stdout": "", "stderr": ""}
        )
        assert second.func is apt.packages
        assert second.kwargs["packages"] == ("npm",)
    else:
        assert first.kwargs["packages"] == ("nodejs", "npm")
    generator.close()
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning npm on: web1 ==" in captured.out
        assert "== npm ready (npm -v runs on the host) ==" in captured.out
    else:
        assert "== Deprovisioning npm on: web1 ==" in captured.out
        assert (
            "== npm removed (host back to its pre-provision state) =="
            in captured.out
        )


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_npm(inventory)
    await module.deprovision_npm(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_first = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_item = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_first.func is apt.packages
    assert install_first.kwargs.get("present", True) is True
    assert remove_item.func is apt.packages
    assert remove_item.kwargs["present"] is False


async def test_redhat_first_request_is_dnf_nodejs_and_npm(monkeypatch):
    module = load_example()
    inventory = [host_entry("RedHat")]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.provision_npm(inventory)

    first = next(calls[0][1](Host(name="web1", family="RedHat")))
    assert first.func is dnf.packages
    assert first.kwargs["packages"] == ("nodejs", "npm")


async def test_ubuntu_install_reaches_the_probe_barrier(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.provision_npm(inventory)

    generator = calls[0][1](Host(name="web1", family="Ubuntu"))
    first = next(generator)
    assert first.func is apt.packages
    barrier = generator.send(None)
    assert isinstance(barrier, ActionRequest)
    assert barrier.kwargs["command"] == NPM_PROBE_COMMAND
    assert barrier.kwargs.get("sudo", False) is False
    generator.close()


async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Alpine")])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "True"])

    captured = capsys.readouterr()
    assert calls == []
    assert "No host in the 'Ubuntu' or 'RedHat' family" in captured.out
    assert "nothing to provision" in captured.out
    assert "npm ready" not in captured.out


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


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path


def test_role_key_and_families_match_the_wave():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert module.NPM_PROVISION_ROLE == "npm.provision"
