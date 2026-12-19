# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/gpg/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import apk

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "gpg" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location("gpg_wave_provision_example", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "Alpine", host: str = "web1") -> dict:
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

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    argv = [arg.format(inventory=path) for arg in args]
    await module.main(argv)

    assert calls and calls[0][0] == inventory
    deploy = calls[0][1]
    items = list(deploy(Host(name="web1", family="Alpine")))
    assert len(items) == 1
    assert items[0].func is apk.packages
    assert items[0].kwargs["packages"] == ("gnupg",)
    assert items[0].kwargs.get("present", True) is expected_present
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert items[0].name == "Install gnupg"
        assert "== Provisioning gpg on: web1 ==" in captured.out
        assert "== gpg ready (gpg --version runs on the host) ==" in captured.out
    else:
        assert items[0].name == "Remove gnupg"
        assert "== Deprovisioning gpg on: web1 ==" in captured.out
        assert (
            "== gpg removed (host back to its pre-provision state) =="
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

    await module.provision_gpg(inventory)
    await module.deprovision_gpg(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Alpine")))
    remove_item = next(calls[1][1](Host(name="web1", family="Alpine")))
    assert install_item.kwargs.get("present", True) is True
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
    assert "gpg ready" not in captured.out


async def test_main_skips_deprovision_for_ubuntu_and_redhat(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [host_entry("Ubuntu", "u1"), host_entry("RedHat", "r1")]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "False"])

    captured = capsys.readouterr()
    assert calls == []
    assert "Ubuntu and RedHat ship GnuPG in their base system" in captured.out
    assert "nothing to deprovision" in captured.out
    assert "gpg removed" not in captured.out


async def test_main_reports_left_as_found_hosts_when_deprovisioning_mixed_fleet(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [host_entry("Alpine", "a1"), host_entry("Ubuntu", "u1")]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "False"])

    captured = capsys.readouterr()
    assert len(calls) == 1 and calls[0][0] == inventory
    assert "== Deprovisioning gpg on: a1 ==" in captured.out
    assert (
        "== Ubuntu and RedHat hosts left as found (GnuPG ships in the "
        "base system): u1 =="
    ) in captured.out
    assert "== gpg removed (host back to its pre-provision state) ==" in captured.out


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
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert module.DEPROVISION_FAMILIES == ("Alpine",)
    assert module.GPG_PROVISION_ROLE == "gpg.provision"
