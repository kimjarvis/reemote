# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/lxc/provision.py``."""

import importlib
import importlib.util
import json
import pathlib
from types import SimpleNamespace

import pytest

from reemote import CommandError
from reemote.actions import Shell
from reemote.hosts import Host
from reemote.modules import apt, server
from reemote.stages import ActionRequest, FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "lxc" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "lxc_wave_provision_example", EXAMPLE_PATH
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
    wave = importlib.import_module("reemote.provision.lxc.provision")
    assert module.SUPPORTED_FAMILIES == wave.SUPPORTED_FAMILIES
    assert module.BRIDGE_NAME == wave.BRIDGE_NAME
    assert module.FIXTURE_CONTAINER == wave.FIXTURE_CONTAINER
    assert module.BLOCKED_REASON == wave.BLOCKED_REASON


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
        assert item.kwargs["packages"] == ("lxc", "lxc-templates")
        assert "present" not in item.kwargs
    else:
        assert isinstance(item, FactRequest)
        assert item.fact_cls is server.Which
        assert item.args == ("lxc-ls",)
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning classic LXC on: web1 ==" in captured.out
        assert (
            "== classic LXC ready (the tools are installed, lxcbr0 is up "
            "and web-01 is running) =="
        ) in captured.out
    else:
        assert "== Deprovisioning classic LXC on: web1 ==" in captured.out
        assert (
            "== classic LXC removed (host back to its pre-provision state) =="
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

    await module.provision_lxc(inventory)
    await module.deprovision_lxc(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_item = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_item.func is apt.packages
    assert install_item.kwargs["packages"] == ("lxc", "lxc-templates")
    assert "present" not in install_item.kwargs
    assert isinstance(remove_item, FactRequest)
    assert remove_item.fact_cls is server.Which


async def test_provision_helper_probes_kernel_first_on_redhat(monkeypatch):
    module = load_example()
    inventory = [host_entry("RedHat")]
    calls = []

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        calls.append((received_inventory, deploy))
        return None, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_lxc(inventory)

    item = next(calls[0][1](Host(name="web1", family="RedHat")))
    assert isinstance(item, ActionRequest)
    assert item.action_cls is Shell
    assert item.name == "Probe kernel LXC bridge support"
    assert item.kwargs["command"] == "modprobe iptable_nat && modprobe xt_MASQUERADE"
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
    assert "classic LXC ready" not in captured.out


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
                    "stdout": "",
                    "stderr": (
                        "modprobe: FATAL: Module iptable_nat not found\n"
                    ),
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
                outcome={"exit_status": 0, "stdout": "", "stderr": ""},
            ),
            SimpleNamespace(
                host="web4",
                barrier=SimpleNamespace(name="Probe the LXC bridge"),
                outcome={"exit_status": 1, "stdout": "", "stderr": "nope"},
            ),
        ]
    )

    assert module._blocked_reasons(report) == {
        "web1": "modprobe: FATAL: Module iptable_nat not found",
        "web2": module.BLOCKED_REASON,
    }


def test_print_blocked_lists_skipped_hosts_in_inventory_order(capsys):
    module = load_example()
    report = SimpleNamespace(
        records=[
            SimpleNamespace(
                host="web2",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 1, "stdout": "", "stderr": "second"},
            ),
            SimpleNamespace(
                host="web1",
                barrier=SimpleNamespace(name=module.CAPABILITY_PROBE_NAME),
                outcome={"exit_status": 1, "stdout": "", "stderr": "first"},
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
                    "stdout": "",
                    "stderr": "modprobe: FATAL: Module iptable_nat not found\n",
                },
            )
        ]
    )

    async def fake_run_waves(received_inventory, deploy, **kwargs):
        return report, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)

    await module.provision_lxc(inventory)

    assert capsys.readouterr().out.splitlines() == [
        "== Skipped (web1): modprobe: FATAL: Module iptable_nat not found =="
    ]
