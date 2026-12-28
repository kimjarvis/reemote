# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for snap.options seams and examples not modelled by fixtures.

The YAML fixtures cover parsing (including arrays, JSON literals and malformed
assignments), command rendering, quoting and sudo/su/doas elevation. These
tests retain what the fixtures cannot express: CannedShellHost privilege method
and failure behaviour, SimulatedHost seam copies/fan-out and set mutations,
seam convergence, and the example script's offline lifecycle.
"""

import json
from types import SimpleNamespace

import pytest

import examples.modules.snap.snap_options as example_module
from examples.modules.snap.snap_options import cleanup as example_cleanup
from examples.modules.snap.snap_options import deploy as example_deploy
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    gather_fact,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, Host
from reemote.modules import snap
from reemote.modules.snap.snap import SnapOptions, SnapOptionsSetCommand
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    def __init__(
        self,
        stdout: str,
        *,
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
        privilege: dict | None = None,
    ):
        super().__init__(name="canned", privilege=privilege or {})
        self.stdout = stdout
        self.exit_status = exit_status
        self.stderr = stderr
        self.elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.shells.append(shell)
        if shell.startswith(("sudo ", "doas ", "su ")) and self.elevated_stdout is not None:
            return SimpleNamespace(
                exit_status=0, stdout=self.elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self.exit_status, stdout=self.stdout, stderr=self.stderr
        )


def context(host: Host) -> OpContext:
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


async def collect(host: Host, *args, **kwargs):
    ctx = context(host)
    commands = [command async for command in snap.options(ctx, *args, **kwargs)]
    return ctx, commands


# --- SnapOptions ------------------------------------------------------------


async def test_snap_options_denied_read_uses_host_selected_privilege_method():
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="error: access denied (try with sudo)",
        elevated_stdout='{"proxy": {"http": "http://proxy:3128"}}',
        privilege={"method": "doas"},
    )
    assert await SnapOptions.process(host, "system") == {
        "proxy.http": "http://proxy:3128"
    }
    assert host.shells == [
        "snap get -d system",
        "doas -n snap get -d system",
    ]


async def test_options_converges_when_denied_read_is_reread_elevated():
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="error: access denied (try with sudo)",
        elevated_stdout='{"literal": "true", "proxy": {"http": "http://proxy:3128"}}',
        privilege={"method": "sudo"},
    )
    ctx, commands = await collect(
        host,
        packages=("system",),
        options=("literal=true", "proxy.http=http://proxy:3128"),
    )
    assert not ctx.changed
    assert ctx.reason == "snap options already configured"
    assert commands == []
    assert host.shells == [
        "snap get -d system",
        "sudo snap get -d system",
    ]


async def test_snap_options_unexpected_failure_raises_command_error():
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="cannot communicate with server: timeout exceeded",
    )
    with pytest.raises(CommandError) as excinfo:
        await SnapOptions.process(host, "system")
    assert excinfo.value.host == "canned"
    assert excinfo.value.command == "snap get -d system"
    assert excinfo.value.exit_status == 1
    assert "timeout exceeded" in excinfo.value.stderr
    assert host.shells == ["snap get -d system"]


async def test_options_writes_canonical_array_value():
    host = SimulatedHost(name="h")
    ctx, commands = await collect(
        host, packages=("lxd",), options=('items=[{ "z": 2, "a": 1 }]',)
    )
    assert ctx.changed
    assert commands == [
        SnapOptionsSetCommand(package="lxd", options=('items=[{"a":1,"z":2}]',))
    ]
    await send_command(host, commands[0])
    ctx, commands = await collect(
        host, packages=("lxd",), options=('items=[{ "a": 1, "z": 2 }]',)
    )
    assert not ctx.changed
    assert commands == []


@pytest.mark.parametrize("output", ["not json", "[]"])
async def test_snap_options_rejects_invalid_shapes(output):
    with pytest.raises((TypeError, ValueError)):
        SnapOptions.parse(output.splitlines())


async def test_snap_options_simulated_seam_copies_and_fans_out():
    host1 = SimulatedHost(name="web1", snap_options={"lxd": {"a": "1"}})
    host2 = SimulatedHost(name="web2")
    result = await gather_fact([host1, host2], SnapOptions, "lxd")
    assert result == {"web1": {"a": "1"}, "web2": {}}
    result["web1"]["a"] = "mutated"
    assert host1.snap_options["lxd"] == {"a": "1"}
    assert await SnapOptions.process(SimulatedHost(name="h")) == {}


# --- Seam convergence for quoted literals ---------------------------------


@pytest.mark.parametrize("value", ["true", "false", "null"])
async def test_options_force_string_storage_for_json_literals(value):
    """The SimulatedHost seam stores JSON literals as strings, so a rerun
    converges -- the yielded command itself is covered by fixture cases."""
    host = SimulatedHost(name="h")
    assignment = f"literal={value}"
    ctx, commands = await collect(host, packages=("lxd",), options=(assignment,))
    assert ctx.changed
    await send_command(host, commands[0])
    ctx, commands = await collect(host, packages=("lxd",), options=(assignment,))
    assert not ctx.changed
    assert ctx.reason == "snap options already configured"
    assert commands == []
    assert await SnapOptions.process(host, "lxd") == {"literal": value}


# --- Simulation and end-to-end convergence ---------------------------------


async def test_options_set_seam_updates_and_removal_clears_configuration():
    host = SimulatedHost(
        name="h",
        snap_package_info={
            "lxd": {
                "name": "lxd",
                "publisher": "",
                "snap_id": "",
                "channel": "latest/stable",
                "version": "1",
            }
        },
    )
    await send_command(
        host, SnapOptionsSetCommand(package="lxd", options=("a=1", "b=two words"))
    )
    assert await SnapOptions.process(host, "lxd") == {"a": "1", "b": "two words"}
    await send_command(host, snap.SnapRemoveCommand(packages=("lxd",)))
    assert "lxd" not in host.snap_options


async def test_options_end_to_end_system_set_then_noop():
    def deploy(host):
        yield op(
            snap.options,
            name="Configure snapd proxy",
            packages=("system",),
            options=("proxy.http=http://proxy:3128",),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        SnapOptionsSetCommand(
            package="system", options=("proxy.http=http://proxy:3128",)
        ),
    )
    assert host.snap_options["system"] == {"proxy.http": "http://proxy:3128"}
    _runtimes, second = await run_prepare([host], deploy)
    assert not second["h"][0].changed
    assert second["h"][0].reason == "snap options already configured"


async def test_options_end_to_end_mixed_namespaces():
    def deploy(host):
        yield op(
            snap.options,
            name="Configure proxy",
            packages=("lxd", "system"),
            options=(
                "lxd:core.https_proxy=http://lxd-proxy:3128",
                "system:proxy.http=http://proxy:3128",
            ),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    assert host.snap_options == {
        "lxd": {"core.https_proxy": "http://lxd-proxy:3128"},
        "system": {"proxy.http": "http://proxy:3128"},
    }
    assert len(report.log[0].commands) == 2
    _runtimes, second = await run_prepare([host], deploy)
    assert not second["h"][0].changed
    assert second["h"][0].reason == "snap options already configured"


async def test_options_example_deploy_converges_offline():
    # ``main()`` fills this control-side, from the ``SnapPackage`` fact, before either
    # deploy runs; seed the same shape so the example's ``has_lxd`` guard passes here.
    example_module.INSTALLED["h"] = True
    try:
        host = SimulatedHost(name="h", family="Ubuntu")
        runtimes, plans = await run_prepare([host], example_deploy)
        report = await run_apply(runtimes, plans=plans)
        # Four requests: the two writes and their two no-op repeats.
        assert [entry.changed for entry in report.log] == [True, True, False, False]
        assert example_module.PROXY_URL in str(report.log[1].commands)
        # The mixed-package request names both namespaces but scopes both
        # assignments to ``system``, so only snapd's namespace is written.
        assert host.snap_options == {
            "lxd": {"daemon.user.group": "lxd"},
            "system": {
                "proxy.http": example_module.PROXY_URL,
                "proxy.https": example_module.PROXY_URL,
            },
        }
        # The cleanup deploy clears the proxy and the lxd option the deploy
        # wrote, leaving both namespaces empty-valued rather than pointing at
        # the placeholder proxy.
        runtimes, plans = await run_prepare([host], example_cleanup)
        cleanup_report = await run_apply(runtimes, plans=plans)
        assert [entry.changed for entry in cleanup_report.log] == [True, True]
        assert host.snap_options == {
            "lxd": {"daemon.user.group": ""},
            "system": {"proxy.http": "", "proxy.https": ""},
        }
        runtimes, plans = await run_prepare([host], example_cleanup)
        cleanup_again = await run_apply(runtimes, plans=plans)
        assert [entry.changed for entry in cleanup_again.log] == [False, False]
    finally:
        example_module.INSTALLED.pop("h", None)


async def test_options_example_skips_a_host_without_the_snap():
    """Snapd but no lxd snap is a skip, not a failed row.

    ``snap set -s lxd`` answers ``error: snap "lxd" not found`` on such a host, so the
    example guards the per-snap request on the presence snapshot while the ``system``
    namespace -- snapd's own, needing no snap -- still converges.
    """
    assert "h" not in example_module.INSTALLED
    host = SimulatedHost(name="h", family="Ubuntu")
    runtimes, plans = await run_prepare([host], example_deploy)
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [False, True, False, False]
    assert [entry.reason for entry in report.log] == [
        "when guard has_lxd",
        "2 option(s) to set for system",
        "when guard has_lxd",
        "snap options already configured",
    ]
    # The proxy unset runs on this host too -- it is guarded on the family, not
    # on the snap -- so the namespace ends empty-valued rather than pointing at
    # the placeholder; the lxd unset stays skipped.
    runtimes, plans = await run_prepare([host], example_cleanup)
    cleanup_report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in cleanup_report.log] == [True, False]
    assert [entry.reason for entry in cleanup_report.log] == [
        "2 option(s) to set for system",
        "when guard has_lxd",
    ]
    assert host.snap_options == {"system": {"proxy.http": "", "proxy.https": ""}}


async def test_options_example_cleanup_restores_preexisting_values():
    """Cleanup writes back the pre-run values instead of clearing them.

    A pre-existing proxy is restored verbatim and a key that was absent is
    written with the empty value, while the pre-existing ``lxd`` option keeps
    its value rather than becoming empty.
    """
    example_module.INSTALLED["h"] = True
    example_module.ORIGINAL_LXD["h"] = {"daemon.user.group": "staff"}
    example_module.ORIGINAL_SYSTEM["h"] = {"proxy.http": "http://corp:3128"}
    try:
        host = SimulatedHost(name="h", family="Ubuntu")
        runtimes, plans = await run_prepare([host], example_deploy)
        await run_apply(runtimes, plans=plans)

        runtimes, plans = await run_prepare([host], example_cleanup)
        cleanup_report = await run_apply(runtimes, plans=plans)
        assert [entry.changed for entry in cleanup_report.log] == [True, True]
        assert host.snap_options == {
            "lxd": {"daemon.user.group": "staff"},
            "system": {"proxy.http": "http://corp:3128", "proxy.https": ""},
        }

        runtimes, plans = await run_prepare([host], example_cleanup)
        cleanup_again = await run_apply(runtimes, plans=plans)
        assert [entry.changed for entry in cleanup_again.log] == [False, False]
    finally:
        example_module.INSTALLED.pop("h", None)
        example_module.ORIGINAL_LXD.pop("h", None)
        example_module.ORIGINAL_SYSTEM.pop("h", None)


async def test_options_example_main_snapshots_pre_run_values(
    monkeypatch, tmp_path
):
    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    snapshot_calls = []
    run_calls = []

    async def fake_snapshot(received_inventory):
        snapshot_calls.append(received_inventory)
        return (
            {"h": True},
            {"h": {"daemon.user.group": "staff"}},
            {"h": {"proxy.http": "http://corp:3128", "proxy.https": ""}},
        )

    async def fake_run(entries, deploy, *, dry=False):
        run_calls.append((entries, deploy, dry))
        return {}, None, []

    monkeypatch.setattr(example_module, "_gather_snapshot", fake_snapshot)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    example_module.INSTALLED.clear()
    example_module.ORIGINAL_LXD.clear()
    example_module.ORIGINAL_SYSTEM.clear()
    example_module.INSTALLED["stale"] = True
    example_module.ORIGINAL_LXD["stale"] = {"daemon.user.group": "old"}
    example_module.ORIGINAL_SYSTEM["stale"] = {"proxy.http": "http://old"}
    try:
        await example_module.main(
            ["--inventory", str(inventory_path), "--check"]
        )

        assert snapshot_calls == [inventory]
        assert example_module.INSTALLED == {"h": True}
        assert example_module.ORIGINAL_LXD == {
            "h": {"daemon.user.group": "staff"}
        }
        assert example_module.ORIGINAL_SYSTEM == {
            "h": {"proxy.http": "http://corp:3128", "proxy.https": ""}
        }
        assert run_calls == [(inventory, example_deploy, True)]
    finally:
        example_module.INSTALLED.clear()
        example_module.ORIGINAL_LXD.clear()
        example_module.ORIGINAL_SYSTEM.clear()


async def test_options_example_main_prints_cleanup_log(
    monkeypatch, tmp_path, capsys
):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        json.dumps([{"host": "h", "family": "Ubuntu", "connection": {}}]),
        encoding="utf-8",
    )

    async def fake_snapshot(received_inventory):
        return {}, {}, {}

    async def fake_run(entries, deploy, *, dry=False):
        if dry:
            return {}, None, []
        if deploy is example_deploy:
            return {}, SimpleNamespace(label="deploy-log"), []
        return {}, SimpleNamespace(label="cleanup-log"), []

    monkeypatch.setattr(example_module, "_gather_snapshot", fake_snapshot)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: report.label)
    example_module.INSTALLED.clear()
    example_module.ORIGINAL_LXD.clear()
    example_module.ORIGINAL_SYSTEM.clear()
    try:
        await example_module.main(["--inventory", str(inventory_path)])
    finally:
        example_module.INSTALLED.clear()
        example_module.ORIGINAL_LXD.clear()
        example_module.ORIGINAL_SYSTEM.clear()

    out = capsys.readouterr().out
    assert "deploy-log" in out
    assert out.index("== Cleaning up ==") < out.index("cleanup-log")


async def test_options_example_main_cleanup_failure_exits_nonzero_after_success(
    monkeypatch, tmp_path, capsys
):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        json.dumps([{"host": "h", "family": "Ubuntu", "connection": {}}]),
        encoding="utf-8",
    )

    async def fake_snapshot(received_inventory):
        return {}, {}, {}

    async def fake_run(entries, deploy, *, dry=False):
        if dry:
            return {}, None, []
        if deploy is example_cleanup:
            raise RuntimeError("cleanup failed")
        return {}, SimpleNamespace(), []

    monkeypatch.setattr(example_module, "_gather_snapshot", fake_snapshot)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    example_module.INSTALLED.clear()
    example_module.ORIGINAL_LXD.clear()
    example_module.ORIGINAL_SYSTEM.clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            await example_module.main(["--inventory", str(inventory_path)])
    finally:
        example_module.INSTALLED.clear()
        example_module.ORIGINAL_LXD.clear()
        example_module.ORIGINAL_SYSTEM.clear()

    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert "== Cleaning up ==" in captured.out
    assert "ERROR: cleanup: cleanup failed" in captured.err


async def test_options_example_main_cleanup_failure_does_not_mask_main_failure(
    monkeypatch, tmp_path, capsys
):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text(
        json.dumps([{"host": "h", "family": "Ubuntu", "connection": {}}]),
        encoding="utf-8",
    )

    async def fake_snapshot(received_inventory):
        return {}, {}, {}

    async def fake_run(entries, deploy, *, dry=False):
        if dry:
            return {}, None, []
        if deploy is example_deploy:
            raise CommandError(
                "h", "sudo snap set -s system proxy.http=http://x", 1, "boom"
            )
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(example_module, "_gather_snapshot", fake_snapshot)
    monkeypatch.setattr(example_module, "run", fake_run)
    monkeypatch.setattr(example_module, "format_plan", lambda plans: "")
    monkeypatch.setattr(example_module, "format_log", lambda report: "")
    example_module.INSTALLED.clear()
    example_module.ORIGINAL_LXD.clear()
    example_module.ORIGINAL_SYSTEM.clear()
    try:
        with pytest.raises(SystemExit) as excinfo:
            await example_module.main(["--inventory", str(inventory_path)])
    finally:
        example_module.INSTALLED.clear()
        example_module.ORIGINAL_LXD.clear()
        example_module.ORIGINAL_SYSTEM.clear()

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert "boom" in err
    assert "cleanup failed" in err
