# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/fail2ban/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import dnf, systemd

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "fail2ban" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "fail2ban_wave_provision_example", EXAMPLE_PATH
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
    # Only pull the first item: the wave parks on a checkpoint after the
    # configuration requests, and draining past it needs a driver report.
    deploy_gen = deploy(Host(name="web1", family="RedHat"))
    item = next(deploy_gen)
    if expected_present:
        assert item.fact_cls is dnf.DnfRepositories
        item = deploy_gen.send([])
        assert item.func is dnf.packages
        assert item.name == "Install EPEL repository"
        assert item.kwargs.get("present", True) is True
        assert item.sudo.elevates() is True
    else:
        assert item.func is systemd.service
        assert item.name == "Stop and disable fail2ban"
        assert item.kwargs["running"] is False
        assert item.kwargs["enabled"] is False
        assert item.sudo.elevates() is True
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning fail2ban on: web1 ==" in captured.out
        assert (
            "== fail2ban ready (fail2ban-client status lists the sshd jail) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning fail2ban on: web1 ==" in captured.out
        assert "== fail2ban removed ==" in captured.out


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_fail2ban(inventory)
    await module.deprovision_fail2ban(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_gen = calls[0][1](Host(name="web1", family="RedHat"))
    assert next(install_gen).fact_cls is dnf.DnfRepositories
    install_item = install_gen.send([])
    remove_item = next(calls[1][1](Host(name="web1", family="RedHat")))
    assert install_item.func is dnf.packages
    assert install_item.kwargs.get("present", True) is True
    assert remove_item.func is systemd.service
    assert remove_item.kwargs["running"] is False
    assert remove_item.kwargs["enabled"] is False


@pytest.mark.parametrize(
    ("flag", "action", "success_marker"),
    [
        ("True", "provision", "fail2ban ready"),
        ("False", "deprovision", "fail2ban removed"),
    ],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, flag, action, success_marker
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
    assert success_marker not in captured.out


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


def test_inventory_parser_accepts_existing_file(tmp_path):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path


def test_privilege_helpers_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert module.FAIL2BAN_PROVISION_ROLE == "fail2ban.provision"
    assert module.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert module.privilege_kwargs("RedHat") == {"sudo": True}
    assert module.privilege_kwargs("Alpine") == {"doas": True}
    assert module.privilege_kwargs("Unknown") == {"sudo": True}
