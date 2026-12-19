# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/postgresql/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import dnf, systemd
from reemote.stages import ActionRequest, FactRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "postgresql" / "provision.py"

MODULE_TABLE = (
    "Name        Stream      Profiles                  Summary\n"
    "postgresql  13 [d]      client, server [d]        PostgreSQL module\n"
    "postgresql  16 [e]      client, server [d]        PostgreSQL module\n"
)


def load_example():
    spec = importlib.util.spec_from_file_location(
        "postgresql_wave_provision_example", EXAMPLE_PATH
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


def collect_requests(deploy, host, *, probe_stdout="", action_exit=0):
    """Drain a deploy's operations, answering its fact and action barriers."""
    gen = deploy(host)
    pending = None
    requests = []
    while True:
        try:
            item = next(gen) if pending is None else gen.send(pending)
        except StopIteration:
            break
        pending = None
        if isinstance(item, FactRequest):
            pending = {
                "name": "AlmaLinux",
                "family": "RedHat",
                "major": "9",
                "minor": "",
                "release_meta": {},
            }
        elif isinstance(item, ActionRequest):
            pending = {
                "exit_status": action_exit,
                "stdout": probe_stdout,
                "stderr": "",
            }
        else:
            requests.append(item)
    return requests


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
    requests = collect_requests(
        deploy,
        Host(name="web1", family="RedHat"),
        probe_stdout=MODULE_TABLE,
    )
    package_request = next(request for request in requests if request.func is dnf.packages)
    assert package_request.kwargs.get("present", True) is expected_present
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning postgresql on: web1 ==" in captured.out
        assert (
            "== postgresql ready "
            "(sudo -u postgres psql or doas -n -u postgres psql runs against a "
            "live cluster) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning postgresql on: web1 ==" in captured.out
        assert (
            "== postgresql removed (host back to its pre-provision state) =="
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

    await module.provision_postgresql(inventory)
    await module.deprovision_postgresql(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_requests = collect_requests(
        calls[0][1],
        Host(name="web1", family="RedHat"),
        probe_stdout=MODULE_TABLE,
    )
    remove_requests = collect_requests(
        calls[1][1], Host(name="web1", family="RedHat")
    )
    assert [request.func for request in install_requests] == [
        dnf.module,
        dnf.packages,
        systemd.service,
    ]
    assert install_requests[0].kwargs["stream"] == "16"
    install_package = install_requests[1]
    assert install_package.kwargs.get("present", True) is True
    assert [request.func for request in remove_requests] == [
        systemd.service,
        dnf.packages,
    ]
    assert remove_requests[1].kwargs["present"] is False


@pytest.mark.parametrize(
    ("present", "action"),
    [("True", "provision"), ("False", "deprovision")],
)
async def test_main_reports_no_supported_hosts_without_running(
    monkeypatch, tmp_path, capsys, present, action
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
    assert f"nothing to {action}" in captured.out
    assert "postgresql ready" not in captured.out
    assert "postgresql removed" not in captured.out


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
