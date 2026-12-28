# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/flatpak/provision.py``."""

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
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "flatpak" / "provision.py"

wave_module = importlib.import_module("reemote.provision.flatpak.provision")
REMOTE_ADD_COMMAND = wave_module.REMOTE_ADD_COMMAND
REMOTE_DELETE_COMMAND = wave_module.REMOTE_DELETE_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def load_example():
    spec = importlib.util.spec_from_file_location(
        "flatpak_wave_provision_example", EXAMPLE_PATH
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
    if expected_present:
        # The install branch opens with the package request; the remote-add
        # action follows once that request lands.
        assert first.func is apt.packages
        assert first.kwargs.get("present", True) is expected_present
        second = generator.send(OK)
        assert isinstance(second, ActionRequest)
        assert second.kwargs["command"] == REMOTE_ADD_COMMAND
        assert second.kwargs.get("sudo") is True
    else:
        # The deprovision branch opens by removing the remote while the tool
        # can still run, then removes the package.
        assert isinstance(first, ActionRequest)
        assert first.kwargs["command"] == REMOTE_DELETE_COMMAND
        assert first.kwargs.get("sudo") is True
        second = generator.send(OK)
        assert second.func is apt.packages
        assert second.kwargs.get("present", True) is expected_present
    generator.close()
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning flatpak on: web1 ==" in captured.out
        assert (
            "== flatpak installed and the flathub remote added ==" in captured.out
        )
    else:
        assert "== Deprovisioning flatpak on: web1 ==" in captured.out
        assert (
            "== flatpak removed (host back to its pre-provision state) =="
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

    await module.provision_flatpak(inventory)
    await module.deprovision_flatpak(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_first = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_first = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_first.func is apt.packages
    assert install_first.kwargs.get("present", True) is True
    assert isinstance(remove_first, ActionRequest)
    assert remove_first.kwargs["command"] == REMOTE_DELETE_COMMAND


async def test_redhat_first_request_is_dnf_allowerasing(monkeypatch):
    module = load_example()
    inventory = [host_entry("RedHat")]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.provision_flatpak(inventory)

    first = next(calls[0][1](Host(name="web1", family="RedHat")))
    assert first.func is dnf.packages
    assert first.kwargs["allowerasing"] is True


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
    assert "flatpak installed" not in captured.out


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


def test_supported_families_match_the_wave():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert module.SUPPORTED_FAMILIES == wave_module.SUPPORTED_FAMILIES
