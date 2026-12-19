# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/rustup/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.stages import ActionRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "rustup" / "provision.py"

RUSTUP_DOWNLOAD_COMMAND = (
    "sh -c 'set -e; "
    "if [ -x /usr/local/bin/rustup ]; then exit 0; fi; "
    "if command -v curl >/dev/null 2>&1; then "
    "curl -fsSL https://static.rust-lang.org/rustup/dist/"
    "x86_64-unknown-linux-gnu/rustup-init -o /usr/local/bin/rustup; "
    "elif command -v wget >/dev/null 2>&1; then "
    "wget -qO /usr/local/bin/rustup https://static.rust-lang.org/rustup/dist/"
    "x86_64-unknown-linux-gnu/rustup-init; "
    "else echo curl or wget is required to download rustup >&2; exit 1; fi; "
    "chmod 755 /usr/local/bin/rustup'"
)
BIN_CLEANUP_COMMAND = (
    "sh -c 'if [ -e /usr/local/bin/rustup ] || [ -L /usr/local/bin/rustup ]; "
    "then rm -f /usr/local/bin/rustup; fi'"
)


def load_example():
    spec = importlib.util.spec_from_file_location("rustup_wave_provision_example", EXAMPLE_PATH)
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
    item = next(deploy(Host(name="web1", family="RedHat")))
    assert isinstance(item, ActionRequest)
    assert item.action_cls is Shell
    expected_command = RUSTUP_DOWNLOAD_COMMAND if expected_present else BIN_CLEANUP_COMMAND
    assert item.kwargs["command"] == expected_command
    assert item.kwargs.get("sudo") is True
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning rustup on: web1 ==" in captured.out
        assert "== rustup ready (rustup toolchain list runs on the host) ==" in captured.out
    else:
        assert "== Deprovisioning rustup on: web1 ==" in captured.out
        assert "== rustup removed (host back to its pre-provision state) ==" in captured.out


async def test_provision_helpers_call_the_new_wave(monkeypatch):
    module = load_example()
    inventory = [host_entry()]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_rustup(inventory)
    await module.deprovision_rustup(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="RedHat")))
    remove_item = next(calls[1][1](Host(name="web1", family="RedHat")))
    assert install_item.kwargs["command"] == RUSTUP_DOWNLOAD_COMMAND
    assert remove_item.kwargs["command"] == BIN_CLEANUP_COMMAND


async def test_main_reports_no_supported_hosts_without_running(monkeypatch, tmp_path, capsys):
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
    assert "rustup ready" not in captured.out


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
