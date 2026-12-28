# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/ruff/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import dnf, files, server
from reemote.modules import ruff as ruff_module
from reemote.stages import FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "ruff" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location("ruff_wave_provision_example", EXAMPLE_PATH)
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
    deploy_gen = deploy(Host(name="web1", family="RedHat"))
    item = next(deploy_gen)
    if expected_present:
        assert isinstance(item, FactRequest)
        assert item.fact_cls is server.Which
        assert item.args == ("uv",)
        item = deploy_gen.send(None)
        assert item.fact_cls is dnf.DnfRepositories
        item = deploy_gen.send([])
        assert item.func is dnf.packages
        assert item.name == "Install EPEL repository"
        assert item.kwargs.get("present", True) is True
    else:
        assert isinstance(item, FactRequest)
        assert item.fact_cls is files.File
        item = deploy_gen.send(None)
        assert item.func is ruff_module.installed
        assert item.kwargs["present"] is False
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning ruff on: web1 ==" in captured.out
        assert (
            "== ruff ready (ruff --version runs on the login user's PATH) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning ruff on: web1 ==" in captured.out
        assert (
            "== ruff removed (host back to its pre-provision state) =="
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

    await module.provision_ruff(inventory)
    await module.deprovision_ruff(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_gen = calls[0][1](Host(name="web1", family="RedHat"))
    first_item = next(install_gen)
    assert isinstance(first_item, FactRequest)
    assert first_item.fact_cls is server.Which
    install_item = install_gen.send(None)
    assert install_item.fact_cls is dnf.DnfRepositories
    install_item = install_gen.send([])
    remove_gen = calls[1][1](Host(name="web1", family="RedHat"))
    remove_fact = next(remove_gen)
    assert isinstance(remove_fact, FactRequest)
    assert remove_fact.fact_cls is files.File
    remove_item = remove_gen.send(None)
    assert install_item.func is dnf.packages
    assert install_item.kwargs.get("present", True) is True
    assert remove_item.func is ruff_module.installed
    assert remove_item.kwargs["present"] is False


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
    assert "ruff ready" not in captured.out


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


async def test_main_reports_invalid_inventory_file(tmp_path, capsys):
    module = load_example()
    path = tmp_path / "inventory.json"
    path.write_text("not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path
