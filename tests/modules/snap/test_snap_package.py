# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for the snap.package example and its base-snap cleanup."""

import json
from types import SimpleNamespace

import pytest

import examples.modules.snap.snap_package as example_module
from examples.modules.snap.snap_package import cleanup as example_cleanup
from examples.modules.snap.snap_package import deploy as example_deploy
from reemote import CommandError
from reemote.drivers import run_apply, run_prepare
from tests.simulated_host import SimulatedHost


def _snap_info(name: str, channel: str = "latest/stable") -> dict:
    return {
        "name": name,
        "publisher": "",
        "snap_id": "",
        "channel": channel,
        "version": "",
    }


def _write_inventory(tmp_path, inventory=None) -> object:
    path = tmp_path / "inventory.json"
    path.write_text(
        json.dumps(
            inventory
            if inventory is not None
            else [{"host": "h", "family": "Ubuntu", "connection": {}}]
        ),
        encoding="utf-8",
    )
    return path


def test_cleanup_snaps_preserves_preexisting_base_snaps(monkeypatch):
    monkeypatch.setattr(example_module, "PREEXISTING", {})
    host = SimpleNamespace(name="h")

    assert example_module._cleanup_snaps(host) == (
        *example_module.BASELINE_SNAPS,
        *example_module.CLASSIC_SNAPS,
        *example_module.BASE_SNAPS,
    )

    example_module.PREEXISTING["h"] = frozenset({"core24", "hello-world"})
    assert example_module._cleanup_snaps(host) == (
        "hello-world",
        "micro",
        "bare",
        "core",
        "core18",
        "core20",
        "core22",
        "core26",
    )


async def test_package_example_deploy_and_cleanup_converge(monkeypatch):
    monkeypatch.setattr(example_module, "PREEXISTING", {"h": frozenset({"core24"})})
    host = SimulatedHost(
        name="h",
        family="Ubuntu",
        snap_package_info={"core24": _snap_info("core24")},
    )

    runtimes, plans = await run_prepare([host], example_deploy)
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [
        True,
        False,
        True,
        False,
        True,
        False,
        True,
        True,
    ]
    assert "hello-world" not in host.snap_package_info
    assert "micro" not in host.snap_package_info

    # Installations pull base snaps; the pre-existing core24 must survive cleanup.
    host.install_snap_packages(("bare", "core22"), "latest/stable")
    runtimes, plans = await run_prepare([host], example_cleanup)
    cleanup_report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in cleanup_report.log] == [True]
    assert set(host.snap_package_info) == {"core24"}

    runtimes, plans = await run_prepare([host], example_cleanup)
    cleanup_again = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in cleanup_again.log] == [False]


async def test_package_example_skips_unsupported_family(monkeypatch):
    monkeypatch.setattr(example_module, "PREEXISTING", {})
    host = SimulatedHost(
        name="h",
        family="Alpine",
        snap_package_info={"core24": _snap_info("core24")},
    )

    runtimes, plans = await run_prepare([host], example_deploy)
    report = await run_apply(runtimes, plans=plans)
    assert all(not entry.changed for entry in report.log)
    assert {entry.reason for entry in report.log} == {
        "when guard is_ubuntu_or_redhat"
    }

    runtimes, plans = await run_prepare([host], example_cleanup)
    cleanup_report = await run_apply(runtimes, plans=plans)
    assert not cleanup_report.log[0].changed
    assert cleanup_report.log[0].reason == "when guard is_ubuntu_or_redhat"
    assert set(host.snap_package_info) == {"core24"}


async def test_gather_preexisting_reads_supported_hosts_and_closes(monkeypatch):
    built = []
    closed = []

    class FakeHost:
        def __init__(self, entry):
            self.name = entry["host"]
            self.family = entry["family"]
            built.append(self)

        @classmethod
        def from_inventory(cls, entry):
            return cls(entry)

        async def aclose(self):
            closed.append(self.name)

    async def fake_gather_fact(hosts, fact):
        assert fact is example_module.SnapPackages
        return {host.name: ["hello-world", "core24"] for host in hosts}

    monkeypatch.setattr(example_module, "Host", FakeHost)
    monkeypatch.setattr(example_module, "gather_fact", fake_gather_fact)

    result = await example_module._gather_preexisting(
        [
            {"host": "u", "family": "Ubuntu", "connection": {}},
            {"host": "a", "family": "Alpine", "connection": {}},
            {"host": "r", "family": "RedHat", "connection": {}},
        ]
    )

    assert result == {
        "u": frozenset({"hello-world", "core24"}),
        "r": frozenset({"hello-world", "core24"}),
    }
    assert [host.name for host in built] == ["u", "r"]
    assert sorted(closed) == ["r", "u"]


async def test_package_example_main_snapshots_preexisting_and_cleans_up(
    monkeypatch, tmp_path
):
    inventory_path = _write_inventory(tmp_path)
    calls = []

    async def fake_gather_preexisting(inventory):
        return {"h": frozenset({"core24"})}

    async def fake_run(entries, deploy, *, dry=False):
        calls.append((deploy, dry))
        if dry:
            return {}, None, []
        return {}, SimpleNamespace(), []

    monkeypatch.setattr(example_module, "_gather_preexisting", fake_gather_preexisting)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    monkeypatch.setattr(
        example_module, "PREEXISTING", {"stale": frozenset({"core"})}
    )

    await example_module.main(["--inventory", str(inventory_path)])

    assert example_module.PREEXISTING == {"h": frozenset({"core24"})}
    assert calls == [
        (example_deploy, True),
        (example_deploy, False),
        (example_cleanup, False),
    ]


async def test_package_example_main_check_stops_after_dry_plan(
    monkeypatch, tmp_path
):
    inventory_path = _write_inventory(tmp_path)
    calls = []

    async def fake_gather_preexisting(inventory):
        return {"h": frozenset()}

    async def fake_run(entries, deploy, *, dry=False):
        calls.append((deploy, dry))
        return {}, None, []

    monkeypatch.setattr(example_module, "_gather_preexisting", fake_gather_preexisting)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "PREEXISTING", {})

    await example_module.main(["--inventory", str(inventory_path), "--check"])

    assert calls == [(example_deploy, True)]


async def test_package_example_main_prints_cleanup_log(
    monkeypatch, tmp_path, capsys
):
    inventory_path = _write_inventory(tmp_path)

    async def fake_gather_preexisting(inventory):
        return {"h": frozenset()}

    async def fake_run(entries, deploy, *, dry=False):
        if dry:
            return {}, None, []
        if deploy is example_deploy:
            return {}, SimpleNamespace(label="deploy-log"), []
        return {}, SimpleNamespace(label="cleanup-log"), []

    monkeypatch.setattr(example_module, "_gather_preexisting", fake_gather_preexisting)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: report.label)
    monkeypatch.setattr(example_module, "PREEXISTING", {})

    await example_module.main(["--inventory", str(inventory_path)])

    out = capsys.readouterr().out
    assert "deploy-log" in out
    assert out.index("== Cleaning up ==") < out.index("cleanup-log")


async def test_package_example_cleanup_failure_exits_nonzero_after_success(
    monkeypatch, tmp_path, capsys
):
    inventory_path = _write_inventory(tmp_path)

    async def fake_gather_preexisting(inventory):
        return {"h": frozenset()}

    async def fake_run(entries, deploy, *, dry=False):
        if deploy is example_cleanup:
            raise RuntimeError("cleanup failed")
        return ({}, None, []) if dry else ({}, SimpleNamespace(), [])

    monkeypatch.setattr(example_module, "_gather_preexisting", fake_gather_preexisting)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    monkeypatch.setattr(example_module, "PREEXISTING", {})

    with pytest.raises(SystemExit) as excinfo:
        await example_module.main(["--inventory", str(inventory_path)])

    assert excinfo.value.code == 1
    assert "ERROR: cleanup: cleanup failed" in capsys.readouterr().err


async def test_package_example_cleanup_failure_does_not_mask_main_failure(
    monkeypatch, tmp_path, capsys
):
    inventory_path = _write_inventory(tmp_path)

    async def fake_gather_preexisting(inventory):
        return {"h": frozenset()}

    async def fake_run(entries, deploy, *, dry=False):
        if dry:
            return {}, None, []
        if deploy is example_deploy:
            raise CommandError("h", "sudo snap install hello-world", 1, "boom")
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(example_module, "_gather_preexisting", fake_gather_preexisting)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    monkeypatch.setattr(example_module, "PREEXISTING", {})

    with pytest.raises(SystemExit) as excinfo:
        await example_module.main(["--inventory", str(inventory_path)])

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "boom" in err
    assert "cleanup failed" in err
