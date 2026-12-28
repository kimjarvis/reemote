# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/lxd/provision.py``."""

import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import dnf, snap
from reemote.stages import ActionRequest, FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "lxd" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "lxd_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wave_module():
    return importlib.import_module("reemote.provision.lxd.provision")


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


def test_example_constants_match_the_wave():
    module = load_example()
    wave = wave_module()
    assert module.SUPPORTED_FAMILIES == wave.SUPPORTED_FAMILIES
    assert module.LXD_PROVISION_ROLE == "lxd.provision"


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
        assert item.func is snap.package
        assert item.kwargs["packages"] == ("lxd",)
        assert item.kwargs["channel"] == "6/stable"
        assert "present" not in item.kwargs
    else:
        assert isinstance(item, ActionRequest)
        assert item.action_cls is Shell
        assert item.name == "Remove the login user from the lxd group"
        assert item.kwargs["command"] == wave_module().GROUP_UNSET_COMMAND
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning lxd on: web1 ==" in captured.out
        assert "== lxd snap installed and the daemon initialized ==" in captured.out
    else:
        assert "== Deprovisioning lxd on: web1 ==" in captured.out
        assert "== lxd removed (host back to its pre-provision state) ==" in captured.out


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_lxd(inventory)
    await module.deprovision_lxd(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_item = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_item.func is snap.package
    assert install_item.kwargs["packages"] == ("lxd",)
    assert "present" not in install_item.kwargs
    assert isinstance(remove_item, ActionRequest)
    assert remove_item.action_cls is Shell


async def test_provision_helper_installs_snapd_first_on_redhat(monkeypatch):
    module = load_example()
    inventory = [host_entry("RedHat")]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_lxd(inventory)

    gen = calls[0][1](Host(name="web1", family="RedHat"))
    first = next(gen)
    assert isinstance(first, FactRequest)
    assert first.fact_cls is dnf.DnfRepositories
    item = gen.send([])
    assert item.func is dnf.packages
    assert item.kwargs["packages"] == ("epel-release",)


@pytest.mark.parametrize(
    ("present", "verb"),
    [("True", "provision"), ("False", "deprovision")],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, present, verb
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Alpine")])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", present])

    captured = capsys.readouterr()
    assert calls == []
    assert "No host in the 'Ubuntu' or 'RedHat' family" in captured.out
    assert f"nothing to {verb}" in captured.out
    assert "lxd snap installed" not in captured.out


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
