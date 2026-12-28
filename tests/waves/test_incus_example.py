# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/incus/provision.py``."""

import argparse
import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host, HostConnectionError
from reemote.modules import apk, openrc

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "incus" / "provision.py"

provision_module = __import__(
    "reemote.provision.incus.provision", fromlist=["INCUS_PROVISION_ROLE"]
)


def load_example():
    spec = importlib.util.spec_from_file_location(
        "incus_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def host_entry(family: str = "Alpine") -> dict:
    return {
        "host": "web1",
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
    }


def capture_run_waves(monkeypatch):
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(load_example(), "run_waves", fake_run_waves)
    return calls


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
    host = Host(
        name="web1",
        family="Alpine",
        connection={"username": "admin"},
    )
    item = next(deploy(host))
    if expected_present:
        assert item.func is apk.packages
        assert "present" not in item.kwargs
    else:
        assert item.action_cls is Shell
        assert item.kwargs.get("doas") is True
        assert item.kwargs["command"] == provision_module._revoke_group_command(
            "admin"
        )
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning incus on: web1 ==" in captured.out
        assert (
            "== Incus ready (the daemon is up, initialized and socket-accessible) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning incus on: web1 ==" in captured.out
        assert (
            "== incus removed (Incus packages, configuration and state cleaned) =="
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

    await module.provision_incus(inventory)
    await module.deprovision_incus(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_gen = calls[0][1](Host(name="web1", family="Alpine"))
    install_item = next(install_gen)
    assert install_item.func is apk.packages
    assert "present" not in install_item.kwargs
    next(install_gen)
    install_barrier = install_gen.send(None)
    assert install_barrier.action_cls is Shell
    assert install_barrier.kwargs["command"] == provision_module.INIT_PROBE_COMMAND
    remove_item = next(
        calls[1][1](
            Host(
                name="web1",
                family="Alpine",
                connection={"username": "admin"},
            )
        )
    )
    assert remove_item.action_cls is Shell
    assert remove_item.kwargs["doas"] is True
    assert remove_item.kwargs["command"] == provision_module._revoke_group_command(
        "admin"
    )


async def test_provision_helper_forwards_reboot_if_needed(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_incus(inventory, reboot_if_needed=True)

    gen = calls[0][1](Host(name="web1", family="Alpine"))
    first = next(gen)
    assert first.func is apk.packages
    second = gen.send(None)
    assert second.func is openrc.service
    third = gen.send(None)
    assert third.action_cls is Shell
    assert third.kwargs["command"] == provision_module.BRIDGE_PROBE_COMMAND
    assert third.kwargs.get("doas") is True


async def test_main_forwards_reboot_if_needed(monkeypatch, tmp_path, capsys):
    module = load_example()
    inventory = [host_entry()]
    path = write_inventory(tmp_path, inventory)
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.main(
        ["-i", str(path), "-p", "True", "--reboot-if-needed"]
    )

    assert calls and calls[0][0] == inventory
    gen = calls[0][1](Host(name="web1", family="Alpine"))
    next(gen)
    gen.send(None)
    item = gen.send(None)
    assert item.action_cls is Shell
    assert item.kwargs["command"] == provision_module.BRIDGE_PROBE_COMMAND
    assert "== Provisioning incus on: web1 ==" in capsys.readouterr().out


async def test_reboot_if_needed_requires_present_true(tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])

    with pytest.raises(SystemExit) as excinfo:
        await module.main(
            ["-i", str(path), "-p", "False", "--reboot-if-needed"]
        )

    assert excinfo.value.code == 2
    assert "--reboot-if-needed requires --present True" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("present", "message"),
    [
        ("True", "nothing to provision"),
        ("False", "nothing to deprovision"),
    ],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, present, message
):
    module = load_example()
    path = write_inventory(tmp_path, [])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", present])

    captured = capsys.readouterr()
    assert calls == []
    assert message in captured.out
    assert "Provisioning incus" not in captured.out
    assert "Deprovisioning incus" not in captured.out


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            CommandError("web1", "cmd", 1, "boom"),
            "ERROR: command failed on web1",
        ),
        (
            TimeoutError("web1: boot ID did not change within 300 seconds"),
            "ERROR: web1: boot ID did not change",
        ),
        (
            HostConnectionError([("web1", "192.0.2.10", OSError("reset"))]),
            "ERROR: SSH connectivity error",
        ),
    ],
)
async def test_main_maps_wave_errors_to_exit_one(
    monkeypatch, tmp_path, capsys, error, expected
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])

    async def failing_run_waves(*args, **kwargs):
        raise error

    monkeypatch.setattr(module, "run_waves", failing_run_waves)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert expected in capsys.readouterr().err


async def test_main_reports_invalid_json(tmp_path, capsys):
    module = load_example()
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


async def test_main_reports_inventory_errors(tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Archlinux")])

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "-p", "True"])

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err


def test_boolean_and_inventory_parser(tmp_path):
    module = load_example()
    assert module._boolean("TRUE") is True
    assert module._boolean("false") is False
    with pytest.raises(argparse.ArgumentTypeError):
        module._boolean("yes")
    path = write_inventory(tmp_path, [host_entry()])
    args = module.inventory_parser().parse_args(["-i", str(path)])
    assert args.inventory == path
