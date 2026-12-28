# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/nftables/provision.py``."""

import argparse
import importlib
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import dnf, files
from reemote.stages import FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "nftables" / "provision.py"

wave_module = importlib.import_module("reemote.provision.nftables.provision")
MARKER_PATH = wave_module.MARKER_PATH
NFTABLES_PACKAGES = wave_module.NFTABLES_PACKAGES


def load_example():
    spec = importlib.util.spec_from_file_location(
        "nftables_wave_provision_example", EXAMPLE_PATH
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
        item = generator.send([])
        assert item.func is dnf.packages
        assert item.kwargs["packages"] == NFTABLES_PACKAGES
        assert "present" not in item.kwargs
    else:
        assert first.fact_cls is files.File
        assert first.args == (MARKER_PATH,)
        item = generator.send(
            {"user": "root", "group": "root", "mode": 644, "size": 1}
        )
        assert item.func is dnf.packages
        assert item.kwargs["packages"] == NFTABLES_PACKAGES
        assert item.kwargs["present"] is False
    generator.close()
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning nftables on: web1 ==" in captured.out
        assert "== nftables ready (nft --version runs on the host) ==" in captured.out
    else:
        assert "== Deprovisioning nftables on: web1 ==" in captured.out
        assert (
            "== deprovision complete (provisioning-installed nftables removed "
            "where present) =="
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

    await module.provision_nftables(inventory)
    await module.deprovision_nftables(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])

    install_generator = calls[0][1](Host(name="web1", family="RedHat"))
    install_fact = next(install_generator)
    assert isinstance(install_fact, FactRequest)
    assert install_fact.fact_cls is dnf.DnfPackages
    install_item = install_generator.send([])
    assert install_item.func is dnf.packages
    assert "present" not in install_item.kwargs
    install_generator.close()

    remove_generator = calls[1][1](Host(name="web1", family="RedHat"))
    remove_fact = next(remove_generator)
    assert isinstance(remove_fact, FactRequest)
    assert remove_fact.fact_cls is files.File
    remove_item = remove_generator.send(
        {"user": "root", "group": "root", "mode": 644, "size": 1}
    )
    assert remove_item.func is dnf.packages
    assert remove_item.kwargs["present"] is False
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
    assert "nftables ready" not in captured.out
    assert "deprovision complete" not in captured.out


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


def test_privilege_helpers_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert module.NFTABLES_PROVISION_ROLE == "nftables.provision"
    assert module.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert module.privilege_kwargs("RedHat") == {"sudo": True}
    assert module.privilege_kwargs("Alpine") == {"doas": True}
    assert module.privilege_kwargs("Unknown") == {"sudo": True}
