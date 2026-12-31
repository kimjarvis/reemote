# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Simulation seams, private probe/descriptor contracts and run convergence for sysctl_d.

The YAML fixtures under ``tests/fixtures/modules/sysctl_d/`` cover fact command
rendering and parsing, operation branches, exact reasons and elevation. These
pytests keep what the fixture harness cannot model: ``SimulatedHost`` seams and
``send_command`` mutators, ``gather_fact`` fan-out, the private ``_BusyboxSysctl``
probe and ``_SysctlDropInContent`` raw fact, descriptor structure/hashability,
unknown ``**kwargs`` absorption and multi-step ``run`` convergence.
"""

import shlex

import pytest

from reemote import (
    FactCache,
    Host,
    OpContext,
    SysctlDFileInstallCommand,
    SysctlDFileUploadCommand,
    SysctlDReloadCommand,
    SysctlDropInConfig,
    SysctlDropInFiles,
    SysctlEffective,
    format_log,
    format_plan,
    op,
    run,
    sysctl_d,
)
from reemote.drivers import command_shell, gather_fact, send_command
from reemote.modules.sysctl_d.sysctl_d import (
    _SYSTEM_RELOAD_DIRECTORIES,
    _BusyboxSysctl,
    _SysctlDropInContent,
)
from tests.simulated_host import SimulatedHost

PATH = "/etc/sysctl.d/50-network.conf"


class CannedShellHost(Host):
    def __init__(self, outputs):
        super().__init__(name="canned")
        self.outputs = outputs
        self.shells = []
        self.uploads = []
        self.privileged_shells = []
        self.privileged_outputs = {}

    async def run_shell(self, shell):
        self.shells.append(shell)
        if shell in self.outputs:
            return self.outputs[shell]
        if shell.startswith("if [ -e "):
            return ""
        raise KeyError(shell)

    async def run_shell_privileged_auto(self, shell):
        self.privileged_shells.append(shell)
        return self.privileged_outputs[shell]

    async def upload_file(self, source, dest):
        self.uploads.append((source.read(), dest))


async def materialize(host, request):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [command async for command in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Facts -------------------------------------------------------------------


async def test_fact_simulation_seams_are_filtered_and_copied():
    host = SimulatedHost(
        name="node",
        remote_files={
            PATH: b"vm.swappiness = 10\n",
            "/etc/sysctl.d/empty.conf": b"",
            "/etc/sysctl.d/README": b"ignored",
            "/etc/sysctl.d/nested/99-nested.conf": b"a.b = 1\n",
        },
        sysctls={"vm.swappiness": 10, "kern.pair": [1, 2]},
    )
    assert await SysctlDropInFiles.process(host) == [PATH, "/etc/sysctl.d/empty.conf"]
    assert await SysctlDropInConfig.process(host, PATH) == {"vm.swappiness": "10"}
    assert await SysctlDropInConfig.process(host, "/missing.conf") == {}
    effective = await SysctlEffective.process(host)
    assert effective == {"vm.swappiness": "10", "kern.pair": "1 2"}
    effective["vm.swappiness"] = "99"
    assert (await SysctlEffective.process(host))["vm.swappiness"] == "10"


async def test_private_raw_fact_distinguishes_empty_and_absent():
    host = CannedShellHost(
        {
            _SysctlDropInContent.command(PATH): "#reemote-sysctl-d-content\n",
            _SysctlDropInContent.command("/missing.conf"): "",
        }
    )
    assert await _SysctlDropInContent.process(host, PATH) == ""
    assert await _SysctlDropInContent.process(host, "/missing.conf") is None


async def test_unreadable_raw_content_retries_elevated():
    command = _SysctlDropInContent.command(PATH)
    host = CannedShellHost(
        {command: "#reemote-sysctl-d-content\n#reemote-sysctl-d-unreadable\n"}
    )
    host.privileged_outputs[command] = "#reemote-sysctl-d-content\n# keep\n"
    assert await _SysctlDropInContent.process(host, PATH) == "# keep\n"
    assert host.privileged_shells == [command]


async def test_unreadable_on_both_tiers_raises_instead_of_reading_empty():
    command = _SysctlDropInContent.command(PATH)
    unreadable = "#reemote-sysctl-d-content\n#reemote-sysctl-d-unreadable\n"
    host = CannedShellHost({command: unreadable})
    host.privileged_outputs[command] = unreadable
    with pytest.raises(PermissionError, match="cannot read sysctl.d file"):
        await SysctlDropInConfig.process(host, PATH)
    with pytest.raises(PermissionError, match="cannot read sysctl.d file"):
        await _SysctlDropInContent.process(host, PATH)


async def test_simulated_unreadable_file_uses_elevated_read_and_preserves_content():
    original = b"# keep\nvm.swappiness = 10\n"
    host = SimulatedHost(
        name="node",
        connection={"username": "admin"},
        remote_files={PATH: original},
        file_stats={PATH: {"user": "root", "group": "root", "mode": 600}},
    )
    ctx, commands = await materialize(
        host, op(sysctl_d.file, path=PATH, settings=(("vm.swappiness", 10),))
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(sysctl_d.setting, file=PATH, key="net.ipv4.ip_forward", value=1)
    )
    assert ctx.changed
    assert commands[0].content == (
        "# keep\nvm.swappiness = 10\nnet.ipv4.ip_forward = 1\n"
    )


# --- System-reload backend probe ---------------------------------------------


def test_busybox_sysctl_probe_compares_resolved_paths():
    assert _BusyboxSysctl.parse(["busybox\n"]) is True
    assert _BusyboxSysctl.parse([]) is False
    assert _BusyboxSysctl.parse(["/usr/sbin/sysctl"]) is False
    assert 'readlink -f "$(command -v sysctl 2>/dev/null)"' in _BusyboxSysctl.COMMAND
    assert 'readlink -f "$(command -v busybox 2>/dev/null)"' in _BusyboxSysctl.COMMAND


async def test_busybox_sysctl_probe_reads_the_seam_before_transport():
    host = SimulatedHost(name="node", busybox_sysctl=True)
    assert await _BusyboxSysctl.process(host) is True
    host.busybox_sysctl = False
    assert await _BusyboxSysctl.process(host) is False


async def test_busybox_sysctl_probe_runs_one_shell_on_real_transport():
    host = CannedShellHost({_BusyboxSysctl.COMMAND: "busybox\n"})
    assert await _BusyboxSysctl.process(host) is True
    assert host.shells == [_BusyboxSysctl.COMMAND]


# --- Descriptors -------------------------------------------------------------


def test_busybox_reload_walks_the_documented_precedence_with_load_only():
    inner = shlex.split(SysctlDReloadCommand(busybox=True).shell())[2]
    assert "--system" not in inner
    # The precedence the module documents is highest first, so the loop has to
    # visit it backwards: a later, higher-priority file must override the earlier
    # vendor default rather than be overridden by it.
    positions = [inner.index(f"{directory}/*.conf") for directory in _SYSTEM_RELOAD_DIRECTORIES]
    assert positions == sorted(positions)
    assert positions[0] == inner.index("/lib/sysctl.d/*.conf")
    assert inner.count("sysctl -p") == 1
    assert 'if [ -f "$f" ]' in inner and "|| status=1" in inner
    assert inner.index("/etc/sysctl.conf") > positions[-1]
    # A scoped reload is the same command on either backend.
    assert SysctlDReloadCommand(PATH, busybox=True).shell() == f"sysctl -p {PATH}"


def test_upload_is_hashable_non_shell_and_copies_bytes():
    cmd = SysctlDFileUploadCommand("a.b = 1\n", "/tmp/spool file")
    assert not hasattr(cmd, "shell")
    assert command_shell(cmd) == str(cmd)
    assert hash(cmd) == hash(SysctlDFileUploadCommand("a.b = 1\n", "/tmp/spool file"))


async def test_upload_transfer_creates_parent_and_uploads_content():
    host = CannedShellHost({"mkdir -p '/tmp/reemote spool'": ""})
    cmd = SysctlDFileUploadCommand("a.b = 1\n", "/tmp/reemote spool/file")
    await send_command(host, cmd)
    assert host.uploads == [(b"a.b = 1\n", "/tmp/reemote spool/file")]
    assert host.shells == ["mkdir -p '/tmp/reemote spool'"]


# --- Operations --------------------------------------------------------------


async def test_file_writes_deterministic_content_then_converges():
    host = SimulatedHost(name="node")
    request = op(
        sysctl_d.file,
        path=PATH,
        settings=(("vm.swappiness", 10), ("net.ipv4.ip_forward", 1)),
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert [type(cmd) for cmd in commands] == [
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
        SysctlDReloadCommand,
    ]
    assert commands[0].content == (
        "# Managed by reemote\nnet.ipv4.ip_forward = 1\nvm.swappiness = 10\n"
    )
    assert commands[2].path == PATH
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.remote_files[PATH].decode() == commands[0].content
    assert host.file_stats[PATH]["mode"] == 0o644
    assert set(host.remote_files) == {PATH}
    assert host.sysctls == {"net.ipv4.ip_forward": 1, "vm.swappiness": 10}
    ctx2, commands2 = await materialize(host, request)
    assert not ctx2.changed
    assert commands2 == []


async def test_file_absorbs_unknown_kwargs():
    host = SimulatedHost(name="node")
    request = op(sysctl_d.file, path=PATH, apply=False, mode="0600", unknown_option=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert [type(cmd) for cmd in commands] == [
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
    ]


async def test_simulated_busybox_reload_applies_the_same_precedence():
    host = SimulatedHost(
        name="busybox",
        busybox_sysctl=True,
        remote_files={"/etc/sysctl.d/10-a.conf": b"vm.swappiness = 30\n"},
    )
    _, commands = await materialize(host, op(sysctl_d.reload, busybox=True))
    for command in commands:
        await send_command(host, command)
    assert host.sysctls == {"vm.swappiness": 30}


async def test_prune_simulated_removal_converges():
    keep = "/etc/sysctl.d/10-keep.conf"
    host = SimulatedHost(
        name="node",
        busybox_sysctl=True,
        remote_files={
            keep: b"a.b = 1\n",
            "/etc/sysctl.d/20-remove.conf": b"a.b = 2\n",
        },
    )
    request = op(sysctl_d.prune, keep=(keep,))
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    for command in commands:
        await send_command(host, command)
    assert set(host.remote_files) == {keep}
    assert (await materialize(host, request))[1] == []


async def test_simulated_system_reload_matches_procps_precedence_and_masking():
    host = SimulatedHost(
        name="node",
        remote_files={
            "/etc/sysctl.d/10-override.conf": b"shared = etc\netc_only = 1\n",
            "/run/sysctl.d/10-override.conf": b"shared = masked-run\n",
            "/run/sysctl.d/20-run.conf": b"run_only = 1\n",
            "/usr/local/lib/sysctl.d/20-local.conf": b"local_only = 1\n",
            "/usr/lib/sysctl.d/20-local.conf": b"local_only = 99\n",
            "/usr/lib/sysctl.d/30-order.conf": b"order = usr\n",
            "/lib/sysctl.d/30-order.conf": b"order = masked-lib\n",
            "/lib/sysctl.d/40-order.conf": b"order = lib\nlib_only = 1\n",
            "/etc/sysctl.conf": b"shared = legacy\norder = legacy\n",
        },
    )
    host.reload_sysctl_d(None)
    assert host.sysctls == {
        "shared": "legacy",
        "order": "legacy",
        "etc_only": 1,
        "run_only": 1,
        "local_only": 1,
        "lib_only": 1,
    }


async def test_run_prepare_and_apply_show_lockstep_idempotence():
    host = SimulatedHost(name="node")

    inventory = [{"host": "node", "family": "RedHat", "connection": {}}]

    def deploy(host):
        yield op(sysctl_d.file, path=PATH, settings=(("vm.swappiness", 10),), sudo=True)
        yield op(sysctl_d.file, path=PATH, settings=(("vm.swappiness", 10),), sudo=True)

    plans, _, _ = await run(
        inventory, deploy, host_factory=lambda entry: host, dry=True
    )
    assert format_plan(plans).count("[changed:") == 2
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert format_log(report, show_commands=True).count("already up to date") == 1
    assert host.sysctls["vm.swappiness"] == 10
    assert host.remote_files[PATH].decode().endswith("vm.swappiness = 10\n")


async def test_gather_fact_across_hosts():
    hosts = [SimulatedHost(name="a", sysctls={"x": 1}), SimulatedHost(name="b")]
    assert await gather_fact(hosts, SysctlEffective) == {"a": {"x": "1"}, "b": {}}
