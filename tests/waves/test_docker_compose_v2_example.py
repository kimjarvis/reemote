# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/docker_compose_v2/provision.py``."""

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
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "docker_compose_v2" / "provision.py"

wave_module = importlib.import_module("reemote.provision.docker_compose_v2.provision")
PROJECT_DOWN_COMMAND = wave_module.PROJECT_DOWN_COMMAND
PROJECT_STATE_RECORD_COMMAND = wave_module.PROJECT_STATE_RECORD_COMMAND
ALPINE_DAEMON_BACKUP_COMMAND = wave_module.ALPINE_DAEMON_BACKUP_COMMAND
STORAGE_STATE_RECORD_COMMAND = wave_module.STORAGE_STATE_RECORD_COMMAND

OK = {"exit_status": 0, "stdout": "", "stderr": ""}


def load_example():
    spec = importlib.util.spec_from_file_location(
        "docker_compose_v2_wave_provision_example", EXAMPLE_PATH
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


def first_operation(deploy, host):
    """Drive a wave generator past its leading shell barriers to the first op."""
    generator = deploy(host)
    try:
        item = next(generator)
        while isinstance(item, ActionRequest):
            item = generator.send(dict(OK))
        return item
    finally:
        generator.close()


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

    # The docker_compose_v2 wave opens with elevated shell barriers (storage
    # and demo-project state for install; project teardown for deprovision),
    # then the RedHat package-manager work follows once they report success.
    generator = deploy(Host(name="web1", family="RedHat"))
    first = next(generator)
    assert isinstance(first, ActionRequest)
    expected_command = (
        STORAGE_STATE_RECORD_COMMAND
        if expected_present
        else PROJECT_DOWN_COMMAND
    )
    assert first.kwargs["command"] == expected_command
    assert first.kwargs.get("sudo") is True
    assert "doas" not in first.kwargs
    generator.close()

    item = first_operation(deploy, Host(name="web1", family="RedHat"))
    assert item.func is (dnf.repo if expected_present else dnf.packages)
    assert item.kwargs.get("present", True) is expected_present
    assert item.sudo.elevates() is True
    assert item.doas.elevates() is False

    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning docker_compose_v2 on: web1 ==" in captured.out
        assert (
            "== docker compose ready (docker compose v2 runs against /srv/app) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning docker_compose_v2 on: web1 ==" in captured.out
        assert (
            "== docker compose removed (Docker, Compose, helper files and "
            "the demo project removed) ==" in captured.out
        )


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_docker_compose_v2(inventory)
    await module.deprovision_docker_compose_v2(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_first = next(calls[0][1](Host(name="web1", family="RedHat")))
    remove_first = next(calls[1][1](Host(name="web1", family="RedHat")))
    assert isinstance(install_first, ActionRequest)
    assert install_first.kwargs["command"] == STORAGE_STATE_RECORD_COMMAND
    assert install_first.kwargs.get("sudo") is True
    assert isinstance(remove_first, ActionRequest)
    assert remove_first.kwargs["command"] == PROJECT_DOWN_COMMAND
    assert remove_first.kwargs.get("sudo") is True

    install_item = first_operation(
        calls[0][1], Host(name="web1", family="RedHat")
    )
    remove_item = first_operation(
        calls[1][1], Host(name="web1", family="RedHat")
    )
    assert install_item.func is dnf.repo
    assert "present" not in install_item.kwargs
    assert remove_item.func is dnf.packages
    assert remove_item.kwargs["present"] is False


@pytest.mark.parametrize(
    ("flag", "action", "success_marker"),
    [
        ("True", "provision", "docker compose ready"),
        ("False", "deprovision", "docker compose removed"),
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
    assert module.BECOME_METHODS == {
        "Ubuntu": "sudo",
        "RedHat": "sudo",
        "Alpine": "doas",
    }
    assert module.DOCKER_COMPOSE_V2_PROVISION_ROLE == "docker_compose_v2.provision"
    assert module.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert module.privilege_kwargs("RedHat") == {"sudo": True}
    assert module.privilege_kwargs("Alpine") == {"doas": True}
    assert module.privilege_kwargs("Unknown") == {"sudo": True}
    assert module._boolean("TRUE") is True
    assert module._boolean("false") is False


def test_alpine_shell_barriers_use_doas():
    module = load_example()
    deploy = module.docker_compose_v2.provision(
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
    assert second.kwargs["command"] == PROJECT_STATE_RECORD_COMMAND
    assert second.kwargs.get("doas") is True
    assert "sudo" not in second.kwargs
    third = generator.send(OK)
    assert isinstance(third, ActionRequest)
    assert third.kwargs["command"] == ALPINE_DAEMON_BACKUP_COMMAND
    assert third.kwargs.get("doas") is True
    assert "sudo" not in third.kwargs
    generator.close()
