# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for snap configuration facts and idempotent updates."""

import json
import shlex
from types import SimpleNamespace

import pytest

import examples.modules.snap.snap_options as example_module
from examples.modules.snap.snap_options import deploy as example_deploy
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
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


def test_snap_options_command_defaults_to_system_and_quotes():
    assert SnapOptions.command("system") == "snap get -d system"
    assert SnapOptions.command("lxd;reboot") == "snap get -d 'lxd;reboot'"


async def test_snap_options_parses_nested_json_and_stringifies_scalars():
    output = json.dumps(
        {
            "proxy": {"http": "http://proxy:3128", "https": "https://proxy:3128"},
            "refresh": {"timer": "00:00-18:00"},
            "enabled": True,
            "attempts": 3,
            "ratio": 1.5,
            "disabled": False,
        }
    )
    host = CannedShellHost(output)
    assert await SnapOptions.process(host) == {
        "proxy.http": "http://proxy:3128",
        "proxy.https": "https://proxy:3128",
        "refresh.timer": "00:00-18:00",
        "enabled": "True",
        "attempts": "3",
        "ratio": "1.5",
        "disabled": "False",
    }
    assert host.shells == [SnapOptions.command("system")]


@pytest.mark.parametrize(
    "output",
    ["", "  \n", 'snap "lxd" has no configuration', "error: no snap found for lxd"],
)
async def test_snap_options_empty_or_no_configuration_reads_as_empty(output):
    assert await SnapOptions.process(CannedShellHost(output), "lxd") == {}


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


async def test_snap_options_missing_client_reads_as_empty_without_elevation():
    host = CannedShellHost("", exit_status=127, stderr="sh: snap: not found")
    assert await SnapOptions.process(host, "lxd") == {}
    assert host.shells == ["snap get -d lxd"]


@pytest.mark.parametrize(
    "stderr",
    [
        "error: no snap found for lxd",
        'error: snap "lxd" not found',
        'snap "lxd" has no configuration',
    ],
)
async def test_snap_options_known_empty_failures_read_as_empty(stderr):
    host = CannedShellHost("", exit_status=1, stderr=stderr)
    assert await SnapOptions.process(host, "lxd") == {}
    assert host.shells == ["snap get -d lxd"]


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


async def test_snap_options_parses_arrays_as_deterministic_json_strings():
    output = json.dumps(
        {
            "empty": [],
            "values": [1, "two", False, None],
            "objects": [{"z": 2, "a": {"y": 1, "b": 0}}],
        }
    )
    assert SnapOptions.parse(output.splitlines()) == {
        "empty": "[]",
        "values": '[1,"two",false,null]',
        "objects": '[{"a":{"b":0,"y":1},"z":2}]',
    }


@pytest.mark.parametrize(
    ("current", "requested"),
    [
        ('{"items": [1, 2]}', "items=[1, 2]"),
        ('{"items": [{"z": 2, "a": 1}]}', 'items=[{"a": 1, "z": 2}]'),
    ],
)
async def test_options_converges_against_equivalent_array_current_value(
    current, requested
):
    host = CannedShellHost(current)
    ctx, commands = await collect(host, packages=("lxd",), options=(requested,))
    assert not ctx.changed
    assert ctx.reason == "snap options already configured"
    assert commands == []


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


# --- Command rendering ------------------------------------------------------


def test_snap_options_set_command_renders_and_quotes():
    command = SnapOptionsSetCommand(
        package="lxd",
        options=("core.https_proxy=http://proxy:3128", "message=hello world"),
    )
    assert command.shell() == (
        "snap set -s lxd core.https_proxy=http://proxy:3128 'message=hello world'"
    )
    hostile = SnapOptionsSetCommand(package="lxd;reboot", options=("a=b;reboot",))
    assert hostile.shell() == f"snap set -s {shlex.quote('lxd;reboot')} 'a=b;reboot'"
    assert command_shell(hostile, sudo=True) == f"sudo {hostile.shell()}"


@pytest.mark.parametrize("value", ["true", "false", "null"])
async def test_options_force_string_storage_for_json_literals(value):
    host = SimulatedHost(name="h")
    assignment = f"literal={value}"
    ctx, commands = await collect(host, packages=("lxd",), options=(assignment,))
    assert ctx.changed
    assert commands == [SnapOptionsSetCommand(package="lxd", options=(assignment,))]
    assert commands[0].shell() == f"snap set -s lxd {assignment}"

    await send_command(host, commands[0])
    ctx, commands = await collect(host, packages=("lxd",), options=(assignment,))
    assert not ctx.changed
    assert ctx.reason == "snap options already configured"
    assert commands == []
    assert await SnapOptions.process(host, "lxd") == {"literal": value}


# --- Idempotent updates -----------------------------------------------------


async def test_options_sets_system_configuration():
    host = SimulatedHost(name="h")
    ctx, commands = await collect(
        host,
        packages=("system",),
        options=("proxy.http=http://proxy:3128", "proxy.https=https://proxy:3128"),
    )
    assert ctx.changed
    assert ctx.reason == "2 option(s) to set for system"
    assert commands == [
        SnapOptionsSetCommand(
            package="system",
            options=(
                "proxy.http=http://proxy:3128",
                "proxy.https=https://proxy:3128",
            ),
        )
    ]
    assert commands[0].shell().startswith("snap set -s system ")


async def test_options_only_writes_changed_values():
    host = SimulatedHost(
        name="h",
        snap_options={"lxd": {"a": "same", "b": "old", "unmanaged": "keep"}},
    )
    ctx, commands = await collect(
        host, packages="lxd", options=("a=same", "b=new", "c=added")
    )
    assert ctx.changed
    assert ctx.reason == "2 option(s) to set for lxd"
    assert commands == [
        SnapOptionsSetCommand(package="lxd", options=("b=new", "c=added"))
    ]


async def test_options_noop_when_values_match():
    host = SimulatedHost(name="h", snap_options={"lxd": {"a": "1", "b": "2"}})
    ctx, commands = await collect(host, packages=("lxd",), options=("a=1", "b=2"))
    assert not ctx.changed
    assert ctx.reason == "snap options already configured"
    assert commands == []


async def test_options_applies_bare_assignments_to_every_package():
    host = SimulatedHost(name="h")
    ctx, commands = await collect(
        host, packages=("lxd", "microk8s"), options=("core.https_proxy=http://p",)
    )
    assert ctx.changed
    assert ctx.reason == "1 option(s) to set for lxd; 1 option(s) to set for microk8s"
    assert commands == [
        SnapOptionsSetCommand(package="lxd", options=("core.https_proxy=http://p",)),
        SnapOptionsSetCommand(
            package="microk8s", options=("core.https_proxy=http://p",)
        ),
    ]


async def test_options_routes_prefixed_assignments_to_one_package():
    host = SimulatedHost(name="h")
    ctx, commands = await collect(
        host,
        packages=("lxd", "microk8s"),
        options=("common=yes", "lxd:specific=one", "microk8s:specific=two"),
    )
    assert ctx.changed
    assert commands == [
        SnapOptionsSetCommand(package="lxd", options=("common=yes", "specific=one")),
        SnapOptionsSetCommand(
            package="microk8s", options=("common=yes", "specific=two")
        ),
    ]


async def test_options_last_duplicate_assignment_wins():
    host = SimulatedHost(name="h")
    ctx, commands = await collect(
        host, packages=("lxd",), options=("a=old", "a=new", "a=new")
    )
    assert commands == [SnapOptionsSetCommand(package="lxd", options=("a=new",))]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await collect(host, packages=("lxd",), options=("a=new",))
    assert not ctx.changed
    assert commands == []


async def test_options_accepts_empty_and_multiword_values():
    host = SimulatedHost(name="h")
    _ctx, commands = await collect(
        host, packages=("lxd",), options=("empty=", "message = hello world ")
    )
    assert commands == [
        SnapOptionsSetCommand(package="lxd", options=("empty=", "message=hello world"))
    ]


@pytest.mark.parametrize(
    "option", ["missing-equals", "=value", "lxd:=value", " :bad=value"]
)
async def test_options_rejects_malformed_assignments(option):
    with pytest.raises(ValueError, match="Invalid snap option"):
        await collect(SimulatedHost(name="h"), packages=("lxd",), options=(option,))


async def test_options_rejects_prefix_outside_requested_packages():
    with pytest.raises(ValueError, match="not in the requested packages"):
        await collect(
            SimulatedHost(name="h"),
            packages=("lxd",),
            options=("microk8s:a=1",),
        )


async def test_options_empty_requests_are_noops():
    ctx, commands = await collect(
        SimulatedHost(name="h"), packages=(), options=("a=1",)
    )
    assert not ctx.changed
    assert ctx.reason == "no packages requested"
    assert commands == []
    ctx, commands = await collect(
        SimulatedHost(name="h"), packages=("lxd",), options=()
    )
    assert not ctx.changed
    assert ctx.reason == "no options requested"
    assert commands == []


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
        # Five requests: the two writes, their two no-op repeats, and the trailing
        # unset, which is a change because it clears what the second request wrote.
        assert [entry.changed for entry in report.log] == [True, True, False, False, True]
        assert example_module.PROXY_URL in str(report.log[1].commands)
        # ``system`` is snapd's own namespace, so the placeholder proxy would outlive
        # the row and break every later store transaction: the example leaves both
        # keys empty rather than set.
        assert host.snap_options == {
            "lxd": {"daemon.user.group": "lxd"},
            "system": {"proxy.http": "", "proxy.https": ""},
        }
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
    assert [entry.changed for entry in report.log] == [False, True, False, False, True]
    assert [entry.reason for entry in report.log] == [
        "when guard has_lxd",
        "2 option(s) to set for system",
        "when guard has_lxd",
        "snap options already configured",
        "2 option(s) to set for system",
    ]
    # The unset runs on this host too -- it is guarded on the family, not on the snap --
    # so the namespace ends empty-valued rather than pointing at the placeholder.
    assert host.snap_options == {"system": {"proxy.http": "", "proxy.https": ""}}
