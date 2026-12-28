# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/snap/provision.py``."""

import argparse
import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import dnf, files
from reemote.stages import ActionRequest, FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "snap" / "provision.py"

wave_module = importlib.import_module("reemote.provision.snap.provision")
EPEL_PACKAGES = wave_module.EPEL_PACKAGES
SNAPD_PACKAGES = wave_module.SNAPD_PACKAGES
EPEL_STATE_PATH = wave_module.EPEL_STATE_PATH
SNAPD_STATE_PATH = wave_module.SNAPD_STATE_PATH
SNAP_SETUP_COMMAND = wave_module.SNAP_SETUP_COMMAND


def load_example():
    spec = importlib.util.spec_from_file_location(
        "snap_wave_provision_example", EXAMPLE_PATH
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
    generator = deploy(Host(name="web1", family="RedHat"))
    first = next(generator)
    assert isinstance(first, FactRequest)
    if expected_present:
        assert first.fact_cls is dnf.DnfPackages
        repo_fact = generator.send([])
        assert isinstance(repo_fact, FactRequest)
        assert repo_fact.fact_cls is dnf.DnfRepositories
        marker_item = generator.send([])
        assert marker_item.func is files.install
        assert marker_item.kwargs["dest"] == EPEL_STATE_PATH
        epel_item = generator.send(None)
        assert epel_item.func is dnf.packages
        assert epel_item.kwargs["packages"] == EPEL_PACKAGES
        snapd_marker = generator.send(None)
        assert snapd_marker.func is files.install
        assert snapd_marker.kwargs["dest"] == SNAPD_STATE_PATH
        snapd_item = generator.send(None)
        assert snapd_item.func is dnf.packages
        assert snapd_item.kwargs["packages"] == SNAPD_PACKAGES
        shell_item = generator.send(None)
        assert isinstance(shell_item, ActionRequest)
        assert shell_item.action_cls is Shell
        assert shell_item.kwargs["command"] == SNAP_SETUP_COMMAND
    else:
        assert first.fact_cls is files.File
        assert first.args == (EPEL_STATE_PATH,)
        snapd_marker = generator.send({})
        assert isinstance(snapd_marker, FactRequest)
        assert snapd_marker.fact_cls is files.File
        assert snapd_marker.args == (SNAPD_STATE_PATH,)
        item = generator.send(False)
        assert item.func is dnf.packages
        assert item.kwargs["packages"] == EPEL_PACKAGES
        assert item.kwargs["present"] is False
        marker_remove = generator.send(None)
        assert marker_remove.func is files.file
        assert marker_remove.kwargs["path"] == EPEL_STATE_PATH
        assert marker_remove.kwargs["present"] is False
    generator.close()
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning snapd on: web1 ==" in captured.out
        assert (
            "== snap ready (sudo snap list runs on the host) ==" in captured.out
        )
    else:
        assert "== Deprovisioning snapd on: web1 ==" in captured.out
        assert (
            "== snapd deprovisioning complete (only packages and markers "
            "this helper installed were removed) =="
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

    await module.provision_snap(inventory)
    await module.deprovision_snap(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])

    install_generator = calls[0][1](Host(name="web1", family="RedHat"))
    install_fact = next(install_generator)
    assert isinstance(install_fact, FactRequest)
    assert install_fact.fact_cls is dnf.DnfPackages
    repo_fact = install_generator.send([])
    assert isinstance(repo_fact, FactRequest)
    assert repo_fact.fact_cls is dnf.DnfRepositories
    install_item = install_generator.send([])
    assert install_item.func is files.install
    install_generator.close()

    remove_generator = calls[1][1](Host(name="web1", family="RedHat"))
    remove_fact = next(remove_generator)
    assert isinstance(remove_fact, FactRequest)
    assert remove_fact.fact_cls is files.File
    remove_marker = remove_generator.send({})
    assert isinstance(remove_marker, FactRequest)
    remove_item = remove_generator.send(False)
    assert remove_item.func is dnf.packages
    assert remove_item.kwargs["present"] is False
    assert remove_item.kwargs["packages"] == EPEL_PACKAGES
    remove_generator.close()


@pytest.mark.parametrize(
    ("flag", "action"), [("True", "provision"), ("False", "deprovision")]
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, flag, action
):
    module = load_example()
    path = write_inventory(tmp_path, [])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", flag])

    captured = capsys.readouterr()
    assert calls == []
    assert f"nothing to {action}" in captured.out
    assert "'RedHat'" in captured.out
    assert "snap ready" not in captured.out
    assert "deprovisioning complete" not in captured.out


async def test_main_skips_ubuntu_only_inventory(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Ubuntu")])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "True"])

    captured = capsys.readouterr()
    assert calls == []
    assert "nothing to provision" in captured.out
    assert "'RedHat'" in captured.out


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


async def test_main_maps_inventory_errors_to_exit_one(tmp_path, capsys):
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


def test_inventory_parser_rejects_missing_file(tmp_path):
    module = load_example()
    with pytest.raises(SystemExit) as excinfo:
        module.inventory_parser().parse_args(
            ["-i", str(tmp_path / "missing.json")]
        )
    assert excinfo.value.code == 2


def test_boolean_flag_is_case_insensitive():
    module = load_example()
    assert module._boolean("TRUE") is True
    assert module._boolean("false") is False
    with pytest.raises(argparse.ArgumentTypeError):
        module._boolean("maybe")


def test_constants_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert module.PROVISIONED_FAMILIES == ("RedHat",)
    assert module.SNAP_PROVISION_ROLE == "snap.provision"
