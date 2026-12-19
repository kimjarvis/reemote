# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/systemd_journald/provision.py``."""

import argparse
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "systemd_journald" / "provision.py"

NOOP_PRESENT = (
    "== No-op: systemd-journald ships in Ubuntu's and RedHat's "
    "baseline systemd package and is already present; no host contacted =="
)
NOOP_ABSENT = (
    "== No-op: Ubuntu's and RedHat's systemd package stays installed "
    "(systemd-journald ships in it); no host contacted =="
)


def load_example():
    spec = importlib.util.spec_from_file_location(
        "systemd_journald_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "RedHat", host: str = "web1") -> dict:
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
    assert list(deploy(Host(name="web1", family="RedHat"))) == []
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning systemd-journald on: web1 ==" in captured.out
        assert NOOP_PRESENT in captured.out
        assert (
            "== systemd-journald ready (journalctl runs on the host) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning systemd-journald on: web1 ==" in captured.out
        assert NOOP_ABSENT in captured.out
        assert (
            "== systemd-journald teardown done "
            "(host back to its pre-provision state) ==" in captured.out
        )


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_systemd_journald(inventory)
    await module.deprovision_systemd_journald(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    assert list(calls[0][1](Host(name="web1", family="RedHat"))) == []
    assert list(calls[1][1](Host(name="web1", family="RedHat"))) == []
    assert module._resolved_vars(inventory, True)["web1"].present is True
    assert module._resolved_vars(inventory, False)["web1"].present is False


@pytest.mark.parametrize(
    ("inventory", "flag", "action", "success_marker"),
    [
        ([], "True", "provision", "systemd-journald ready"),
        ([], "False", "deprovision", "systemd-journald teardown done"),
        (
            [host_entry("Alpine")],
            "True",
            "provision",
            "systemd-journald ready",
        ),
        (
            [host_entry("Alpine")],
            "False",
            "deprovision",
            "systemd-journald teardown done",
        ),
    ],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, inventory, flag, action, success_marker
):
    module = load_example()
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", flag])

    captured = capsys.readouterr()
    assert calls == []
    assert "No host in the 'Ubuntu' or 'RedHat' family" in captured.out
    assert f"nothing to {action}" in captured.out
    assert success_marker not in captured.out


async def test_main_filters_mixed_inventory_to_supported_hosts(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [host_entry("Alpine", host="alp1"), host_entry("Ubuntu")]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "True"])

    captured = capsys.readouterr()
    assert len(calls) == 1
    assert "== Provisioning systemd-journald on: web1 ==" in captured.out
    assert "alp1" not in captured.out.split("== Provisioning")[1]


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


async def test_main_maps_inventory_json_errors_to_exit_one(tmp_path, capsys):
    module = load_example()
    path = tmp_path / "inventory.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["maybe", "1", ""])
def test_boolean_rejects_values_other_than_true_or_false(value):
    module = load_example()
    with pytest.raises(argparse.ArgumentTypeError):
        module._boolean(value)


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path


def test_constants_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert module.SYSTEMD_JOURNALD_PROVISION_ROLE == "systemd_journald.provision"
