# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/quadlet/provision.py``."""

import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, server

quadlet_wave = importlib.import_module("reemote.provision.quadlet.provision")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "quadlet" / "provision.py"

OK = {"exit_status": 0, "stdout": "", "stderr": ""}
GENERATOR_PATH = "/usr/lib/systemd/system-generators/podman-system-generator"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "quadlet_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "Ubuntu", host: str = "web1") -> dict:
    return {
        "host": host,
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
    gather_calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    async def fake_gather_generator_paths(entries):
        gather_calls.append(entries)
        return {"web1": GENERATOR_PATH}

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    monkeypatch.setattr(module, "gather_generator_paths", fake_gather_generator_paths)

    argv = [arg.format(inventory=path) for arg in args]
    await module.main(argv)

    assert calls and calls[0][0] == inventory
    deploy = calls[0][1]
    item = next(deploy(Host(name="web1", family="Ubuntu")))
    if expected_present:
        assert item.func is apt.packages
        assert gather_calls and [entry["host"] for entry in gather_calls[0]] == ["web1"]
    else:
        assert item.action_cls is Shell
        assert item.kwargs["command"] == quadlet_wave.LINGER_DISABLE_COMMAND
        assert item.kwargs.get("sudo") is True
        assert gather_calls == []
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    assert (
        "== "
        f"{'Provisioning' if expected_present else 'Deprovisioning'} podman and "
        "the 'admin' quadlet user on: web1 =="
    ) in captured.out
    if expected_present:
        assert "== Quadlet generator located ==" in captured.out
        assert f"web1: {GENERATOR_PATH}" in captured.out
        assert "== podman installed, 'admin' ready (home exists, linger enabled) ==" in (
            captured.out
        )
    else:
        assert "== Quadlet generator located ==" not in captured.out
        assert (
            "== podman and the admin user removed, linger disabled, Podman "
            "runtime storage cleared =="
        ) in captured.out


async def test_main_reports_hosts_without_a_quadlet_generator(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        return None, []

    async def fake_gather_generator_paths(entries):
        return {"web1": None}

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    monkeypatch.setattr(module, "gather_generator_paths", fake_gather_generator_paths)

    await module.main(["-i", str(path), "-p", "True"])

    captured = capsys.readouterr()
    assert "== Quadlet generator located ==" not in captured.out
    assert (
        "== Installed, but no Quadlet generator to run (generator-dependent "
        "examples skip these hosts): web1 =="
    ) in captured.out
    assert "== podman installed, 'admin' ready (home exists, linger enabled) ==" in (
        captured.out
    )


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_quadlet(inventory)
    await module.deprovision_quadlet(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    assert install_item.func is apt.packages
    assert install_item.kwargs["packages"] == quadlet_wave.PODMAN_PACKAGES
    remove_deploy = calls[1][1](Host(name="web1", family="Ubuntu"))
    remove_item = next(remove_deploy)
    assert remove_item.action_cls is Shell
    assert remove_item.kwargs["command"] == quadlet_wave.LINGER_DISABLE_COMMAND
    user_item = remove_deploy.send(dict(OK))
    assert user_item.func is server.user
    assert user_item.kwargs["present"] is False
    assert user_item.kwargs["user"] == quadlet_wave.QUADLET_USER
    remove_deploy.close()


@pytest.mark.parametrize(
    ("present_arg", "expected_action"),
    [("True", "provision"), ("False", "deprovision")],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, present_arg, expected_action
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Alpine", "alpine1")])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", present_arg])

    captured = capsys.readouterr()
    assert calls == []
    assert f"nothing to {expected_action}" in captured.out
    assert "podman installed" not in captured.out


async def test_main_skips_non_systemd_entries_and_reports_them(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    ubuntu = host_entry("Ubuntu", "web1")
    alpine = host_entry("Alpine", "alpine1")
    path = write_inventory(tmp_path, [ubuntu, alpine])
    calls = []
    gather_calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    async def fake_gather_generator_paths(entries):
        gather_calls.append(entries)
        return {"web1": GENERATOR_PATH}

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    monkeypatch.setattr(module, "gather_generator_paths", fake_gather_generator_paths)

    await module.main(["-i", str(path), "-p", "True"])

    captured = capsys.readouterr()
    assert calls and calls[0][0] == [ubuntu, alpine]
    assert [entry["host"] for entry in gather_calls[0]] == ["web1"]
    assert "== Skipped (not a systemd family): alpine1 ==" in captured.out
    assert (
        "== Provisioning podman and the 'admin' quadlet user on: web1 =="
        in captured.out
    )


@pytest.mark.parametrize("present_arg", ["True", "False"])
async def test_main_maps_wave_errors_to_exit_one(
    monkeypatch, tmp_path, capsys, present_arg
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])

    async def failing_run_waves(*args, **kwargs):
        raise CommandError("web1", "cmd", 1, "boom")

    monkeypatch.setattr(module, "run_waves", failing_run_waves)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", present_arg])

    assert excinfo.value.code == 1
    assert "ERROR: command failed on web1" in capsys.readouterr().err


async def test_main_maps_invalid_inventory_to_exit_one(tmp_path, capsys):
    module = load_example()
    path = tmp_path / "inventory.json"
    path.write_text("not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


async def test_gather_generator_paths_empty_returns_empty_mapping():
    module = load_example()
    assert await module.gather_generator_paths([]) == {}


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path
