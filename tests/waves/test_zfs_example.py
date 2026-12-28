# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/zfs/provision.py``."""

import importlib
import importlib.util
import json
import pathlib
from types import SimpleNamespace

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt
from reemote.stages import ActionRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "zfs" / "provision.py"

wave_module = importlib.import_module("reemote.provision.zfs.provision")
REDHAT_REPO_COMMAND = wave_module.REDHAT_REPO_COMMAND
POOL_TEARDOWN_COMMAND = wave_module.POOL_TEARDOWN_COMMAND


def load_example():
    spec = importlib.util.spec_from_file_location(
        "zfs_wave_provision_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
    assert module.SUPPORTED_FAMILIES == wave_module.SUPPORTED_FAMILIES
    assert module.CAPABILITY_PROBE_NAME == wave_module.CAPABILITY_PROBE_NAME
    assert module.POOL_TEARDOWN_NAME == wave_module.POOL_TEARDOWN_NAME
    assert module.HELD_MARKER == wave_module.HELD_MARKER
    assert module.BLOCKED_REASON == wave_module.BLOCKED_REASON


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
        assert item.func is apt.packages
        assert item.kwargs["packages"] == ("zfsutils-linux",)
        assert "present" not in item.kwargs
    else:
        assert isinstance(item, ActionRequest)
        assert item.action_cls is Shell
        assert item.kwargs["command"] == POOL_TEARDOWN_COMMAND
        assert item.kwargs.get("sudo") is True
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning OpenZFS on: web1 ==" in captured.out
        assert (
            "== zfs ready (zpool list shows a 'tank' pool; zfs get runs) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning OpenZFS on: web1 ==" in captured.out
        assert (
            "== zfs removed (host back to its pre-provision state) =="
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

    await module.provision_zfs(inventory)
    await module.deprovision_zfs(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_item = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_item.func is apt.packages
    assert "present" not in install_item.kwargs
    assert isinstance(remove_item, ActionRequest)
    assert remove_item.action_cls is Shell
    assert remove_item.kwargs["command"] == POOL_TEARDOWN_COMMAND


async def test_provision_helper_adds_repo_first_on_redhat(monkeypatch):
    module = load_example()
    inventory = [host_entry("RedHat")]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_zfs(inventory)

    item = next(calls[0][1](Host(name="web1", family="RedHat")))
    assert isinstance(item, ActionRequest)
    assert item.action_cls is Shell
    assert item.name == "Add the zfsonlinux repository"
    assert item.kwargs["command"] == REDHAT_REPO_COMMAND
    assert item.kwargs.get("sudo") is True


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
    assert "zfs ready" not in captured.out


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


def test_blocked_reasons_reads_the_capability_probe_barrier():
    module = load_example()
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={
                    "exit_status": 1,
                    "stdout": "3 of 20 kmod-zfs kernel symbols are not provided\n",
                    "stderr": "",
                },
            ),
            SimpleNamespace(
                host="web2",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 1, "stdout": "", "stderr": ""},
            ),
            SimpleNamespace(
                host="web3",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 0, "stdout": "ok", "stderr": ""},
            ),
            SimpleNamespace(
                host="web4",
                barrier=SimpleNamespace(name=module.POOL_TEARDOWN_NAME),
                outcome={"exit_status": 1, "stdout": "nope", "stderr": ""},
            ),
        ]
    )

    assert module._blocked_reasons(report) == {
        "web1": "3 of 20 kmod-zfs kernel symbols are not provided",
        "web2": module.BLOCKED_REASON,
    }


def test_held_hosts_reads_the_pool_teardown_barrier():
    module = load_example()
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.POOL_TEARDOWN_NAME),
                outcome={
                    "exit_status": 0,
                    "stdout": "MODULE HELD refcnt=2\n",
                    "stderr": "",
                },
            ),
            SimpleNamespace(
                host="web2",
                barrier=SimpleNamespace(name=module.POOL_TEARDOWN_NAME),
                outcome={
                    "exit_status": 0,
                    "stdout": "MODULE HELD\n",
                    "stderr": "",
                },
            ),
            SimpleNamespace(
                host="web3",
                barrier=SimpleNamespace(name=module.POOL_TEARDOWN_NAME),
                outcome={"exit_status": 0, "stdout": "", "stderr": ""},
            ),
            SimpleNamespace(
                host="web4",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={
                    "exit_status": 0,
                    "stdout": "MODULE HELD refcnt=9\n",
                    "stderr": "",
                },
            ),
        ]
    )

    assert module._held_hosts(report) == {
        "web1": "refcnt=2",
        "web2": "refcnt unknown",
    }


def test_print_blocked_lists_skipped_hosts_in_inventory_order(capsys):
    module = load_example()
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web2",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 1, "stdout": "second", "stderr": ""},
            ),
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 1, "stdout": "first", "stderr": ""},
            ),
        ]
    )
    inventory = [{"host": "web1"}, {"host": "web2"}]

    module._print_blocked(inventory, report)

    assert capsys.readouterr().out.splitlines() == [
        "== Skipped (web1): first ==",
        "== Skipped (web2): second ==",
    ]


async def test_provision_prints_skipped_hosts_from_the_wave_report(
    monkeypatch, capsys
):
    module = load_example()
    inventory = [host_entry("RedHat")]
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={
                    "exit_status": 1,
                    "stdout": "no zfs-kmod build matches kernel 6.12\n",
                    "stderr": "",
                },
            )
        ]
    )

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        return report, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_zfs(inventory)

    assert capsys.readouterr().out.splitlines() == [
        "== Skipped (web1): no zfs-kmod build matches kernel 6.12 =="
    ]


async def test_main_prints_held_hosts_after_deprovision(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry()])
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.POOL_TEARDOWN_NAME),
                outcome={
                    "exit_status": 0,
                    "stdout": "MODULE HELD refcnt=2\n",
                    "stderr": "",
                },
            )
        ]
    )

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        return report, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.main(["-i", str(path), "--present", "False"])

    captured = capsys.readouterr().out.splitlines()
    assert (
        "== Held (zfs module retained, no pools left): web1 (refcnt=2) =="
        in captured
    )
    assert (
        "== zfs removed (host back to its pre-provision state) =="
        in captured
    )
