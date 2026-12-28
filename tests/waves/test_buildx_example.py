# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/buildx/provision.py``."""

import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import dnf
from reemote.stages import ActionRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "buildx" / "provision.py"

wave_module = importlib.import_module("reemote.provision.buildx.provision")
ALPINE_DAEMON_BACKUP_COMMAND = wave_module.ALPINE_DAEMON_BACKUP_COMMAND
SOCKET_QUIESCE_COMMAND = wave_module.SOCKET_QUIESCE_COMMAND
STORAGE_STATE_RECORD_COMMAND = wave_module.STORAGE_STATE_RECORD_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def load_example():
    spec = importlib.util.spec_from_file_location(
        "buildx_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "RedHat") -> dict:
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

    # The buildx wave opens with a storage/quiesce shell barrier, then the
    # RedHat package-manager work follows once the barrier reports success.
    generator = deploy(Host(name="web1", family="RedHat"))
    first = next(generator)
    assert isinstance(first, ActionRequest)
    expected_command = (
        STORAGE_STATE_RECORD_COMMAND
        if expected_present
        else SOCKET_QUIESCE_COMMAND
    )
    assert first.kwargs["command"] == expected_command
    assert first.kwargs.get("sudo") is True
    assert "doas" not in first.kwargs
    second = generator.send(OK)
    assert second.func is (dnf.repo if expected_present else dnf.packages)
    assert second.kwargs.get("present", True) is expected_present
    generator.close()

    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning buildx on: web1 ==" in captured.out
        assert (
            "== buildx ready (docker buildx version runs on the host) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning buildx on: web1 ==" in captured.out
        assert (
            "== buildx removed (Docker, Buildx and helper files removed) =="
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

    await module.provision_buildx(inventory)
    await module.deprovision_buildx(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_first = next(calls[0][1](Host(name="web1", family="RedHat")))
    remove_first = next(calls[1][1](Host(name="web1", family="RedHat")))
    assert isinstance(install_first, ActionRequest)
    assert install_first.kwargs["command"] == STORAGE_STATE_RECORD_COMMAND
    assert isinstance(remove_first, ActionRequest)
    assert remove_first.kwargs["command"] == SOCKET_QUIESCE_COMMAND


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
    assert "buildx ready" not in captured.out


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


def test_privilege_helpers_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert module.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert module.privilege_kwargs("RedHat") == {"sudo": True}
    assert module.privilege_kwargs("Alpine") == {"doas": True}
    assert module.privilege_kwargs("Unknown") == {"sudo": True}


def test_alpine_barrier_uses_doas():
    module = load_example()
    deploy = module.buildx.provision(
        module._resolved_vars([host_entry("Alpine")], True)
    )
    generator = deploy(Host(name="web1", family="Alpine"))
    first = next(generator)
    assert isinstance(first, ActionRequest)
    assert first.kwargs["command"] == STORAGE_STATE_RECORD_COMMAND
    assert first.kwargs.get("doas") is True
    assert "sudo" not in first.kwargs
    second = generator.send(OK)
    assert isinstance(second, ActionRequest)
    assert second.kwargs["command"] == ALPINE_DAEMON_BACKUP_COMMAND
    generator.close()
