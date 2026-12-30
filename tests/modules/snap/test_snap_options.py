# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for snap.options seams not modelled by fixtures.

The YAML fixtures cover parsing (including arrays, JSON literals and malformed
assignments), command rendering, quoting and sudo/su/doas elevation. These
tests retain what the fixtures cannot express: CannedShellHost privilege method
and failure behaviour, SimulatedHost seam copies/fan-out and set mutations, and
seam convergence.
"""

from types import SimpleNamespace

import pytest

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
