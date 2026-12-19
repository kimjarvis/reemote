# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/pam_u2f/provision.py``."""

import importlib.util
import json
import pathlib

import pytest

from reemote import CommandError
from reemote.hosts import Host
from reemote.modules import apt, dnf

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "pam_u2f" / "provision.py"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "pam_u2f_wave_provision_example", EXAMPLE_PATH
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


@pytest.mark.parametrize(
    ("args", "family", "package_func"),
    [
        (["-i", "{inventory}", "-p", "True"], "Ubuntu", apt.packages),
        (["--inventory", "{inventory}", "--present=False"], "RedHat", dnf.packages),
    ],
)
async def test_main_accepts_the_drop_in_parameters(
    monkeypatch, tmp_path, capsys, args, family, package_func
):
    module = load_example()
    inventory = [host_entry(family)]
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
    expected_present = "-p" in args
    if family == "Ubuntu":
        # Ubuntu's deploy starts with the AptPackages fact barrier.
        barrier = next(deploy(Host(name="web1", family=family)))
        assert barrier.fact_cls is apt.AptPackages
    else:
        # RedHat's deprovision also starts with its File marker fact barrier.
        barrier = next(deploy(Host(name="web1", family=family)))
        assert barrier is not None
    captured = capsys.readouterr()
    assert f"== Inventory loaded from {path} ==" in captured.out
    if expected_present:
        assert "== Provisioning pam-u2f on: web1 ==" in captured.out
        assert (
            "== pam-u2f ready (pamu2fcfg --version runs on the host) =="
            in captured.out
        )
    else:
        assert "== Deprovisioning pam-u2f on: web1 ==" in captured.out
        assert (
            "== pam-u2f removed (host back to its pre-provision state) =="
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

    await module.provision_pam_u2f(inventory)
    await module.deprovision_pam_u2f(inventory)

    assert calls[0][0] == inventory and callable(calls[0][1])
    assert calls[1][0] == inventory and callable(calls[1][1])
    install_item = next(calls[0][1](Host(name="web1", family="Ubuntu")))
    remove_item = next(calls[1][1](Host(name="web1", family="Ubuntu")))
    assert install_item.fact_cls is apt.AptPackages
    # Ubuntu deprovision has no fact barrier; its first item is the removal.
    assert remove_item.func is apt.packages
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
    assert "pam-u2f ready" not in captured.out


async def test_main_skips_unsupported_family_without_running(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("Alpine")])
    calls = []

    async def fake_run_waves(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    await module.main(["-i", str(path), "--present", "False"])

    captured = capsys.readouterr()
    assert calls == []
    assert "nothing to deprovision" in captured.out
    assert "pam-u2f removed" not in captured.out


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


def test_constants_match_the_module_example():
    module = load_example()
    assert module.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    assert module.PAM_U2F_PROVISION_ROLE == "pam_u2f.provision"
