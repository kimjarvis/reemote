# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline fact, operation, descriptor and simulation tests for sysctl_d."""

import shlex

import pytest

from reemote import (
    FactCache,
    Host,
    OpContext,
    SysctlDFileInstallCommand,
    SysctlDFileRemoveCommand,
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
    _BUSYBOX_SYSTEM_RELOAD,
    _SYSTEM_RELOAD_DIRECTORIES,
    _BusyboxSysctl,
    _spool_path,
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


def test_drop_in_files_parsing_and_command_quoting():
    assert SysctlDropInFiles.parse(["/b.conf", "", "/a.conf"]) == [
        "/a.conf",
        "/b.conf",
    ]
    command = SysctlDropInFiles.command("/etc/sysctl.d/my dir")
    assert shlex.quote("/etc/sysctl.d/my dir") + "/*.conf" in command


def test_drop_in_config_parser_preserves_inline_comment_characters():
    output = [
        "# comment",
        "; comment",
        "vm.swappiness = 10",
        "net.ipv4.ip_forward=1",
        "kernel.core_pattern = |/usr/bin/core %p # literal",
        "vm.swappiness = 20",
        "= invalid",
        "not an assignment",
    ]
    assert SysctlDropInConfig.parse(output) == {
        "vm.swappiness": "20",
        "net.ipv4.ip_forward": "1",
        "kernel.core_pattern": "|/usr/bin/core %p # literal",
    }
    assert SysctlDropInConfig.parse([]) == {}


def test_effective_parser_keeps_strings_and_skips_malformed_rows():
    assert SysctlEffective.parse(
        ["vm.swappiness = 10", "kernel.pid_max = 4194304", "bad", "x = "]
    ) == {"vm.swappiness": "10", "kernel.pid_max": "4194304", "x": ""}


async def test_facts_real_transport():
    host = CannedShellHost(
        {
            SysctlDropInFiles.command(): "/etc/sysctl.d/50-a.conf\n",
            SysctlDropInConfig.command(PATH): (
                "#reemote-sysctl-d-content\nvm.swappiness = 10\n"
            ),
            SysctlEffective.COMMAND: "vm.swappiness = 10\n",
        }
    )
    assert await SysctlDropInFiles.process(host) == ["/etc/sysctl.d/50-a.conf"]
    assert await SysctlDropInConfig.process(host, PATH) == {"vm.swappiness": "10"}
    assert await SysctlEffective.process(host) == {"vm.swappiness": "10"}
    assert host.shells == [
        SysctlDropInFiles.command(),
        SysctlDropInConfig.command(PATH),
        SysctlEffective.COMMAND,
    ]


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


async def test_unreadable_config_retries_elevated_without_losing_content():
    command = _SysctlDropInContent.command(PATH)
    host = CannedShellHost(
        {command: "#reemote-sysctl-d-content\n#reemote-sysctl-d-unreadable\n"}
    )
    host.privileged_outputs[command] = (
        "#reemote-sysctl-d-content\n# keep\nvm.swappiness = 10\n"
    )
    assert await SysctlDropInConfig.process(host, PATH) == {"vm.swappiness": "10"}
    assert host.privileged_shells == [command]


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


def test_reload_and_remove_descriptors_quote_paths_and_elevate():
    assert SysctlDReloadCommand().shell() == "sysctl --system"
    reload_cmd = SysctlDReloadCommand("/etc/sysctl.d/my file.conf")
    assert reload_cmd.shell() == "sysctl -p '/etc/sysctl.d/my file.conf'"
    assert command_shell(reload_cmd, sudo=True) == f"sudo {reload_cmd.shell()}"
    remove_cmd = SysctlDFileRemoveCommand("/etc/sysctl.d/my file.conf")
    assert remove_cmd.shell() == "rm -f '/etc/sysctl.d/my file.conf'"


def test_upload_is_hashable_non_shell_and_copies_bytes():
    cmd = SysctlDFileUploadCommand("a.b = 1\n", "/tmp/spool file")
    assert not hasattr(cmd, "shell")
    assert command_shell(cmd) == str(cmd)
    assert hash(cmd) == hash(SysctlDFileUploadCommand("a.b = 1\n", "/tmp/spool file"))


def test_install_wraps_complete_chain_and_quotes_every_path():
    spool = _spool_path(PATH)
    cmd = SysctlDFileInstallCommand(spool, PATH, "0600", "/etc/sysctl.d")
    inner = shlex.split(cmd.shell())[2]
    assert "mkdir -p /etc/sysctl.d /etc/sysctl.d" in inner
    assert f"cp {spool} {PATH}" in inner
    assert f"chmod 0600 {PATH}" in inner
    assert command_shell(cmd, sudo=True) == f"sudo {cmd.shell()}"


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


async def test_file_semantic_match_ignores_order_and_comments():
    host = SimulatedHost(
        name="node",
        remote_files={PATH: b"# custom\nnet.ipv4.ip_forward = 1\nvm.swappiness=10\n"},
    )
    ctx, commands = await materialize(
        host, op(sysctl_d.file, path=PATH, settings=(("vm.swappiness", 10),))
    )
    assert ctx.changed  # the unmanaged ip_forward key is removed
    assert commands[0].content.endswith("vm.swappiness = 10\n")
    assert "ip_forward" not in commands[0].content
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(
        host, op(sysctl_d.file, path=PATH, settings=(("vm.swappiness", 10),))
    )
    assert not ctx.changed and commands == []


async def test_file_empty_settings_and_apply_false():
    host = SimulatedHost(name="node")
    request = op(sysctl_d.file, path=PATH, apply=False, mode="0600", unknown_option=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert len(commands) == 2
    assert commands[0].content == "# Managed by reemote\n"
    for command in commands:
        await send_command(host, command)
    assert host.file_stats[PATH]["mode"] == 0o600
    assert (await materialize(host, request))[1] == []


async def test_file_removes_an_existing_empty_file_and_reloads_system():
    host = SimulatedHost(name="node", remote_files={PATH: b""})
    ctx, commands = await materialize(host, op(sysctl_d.file, path=PATH, present=False))
    assert ctx.changed
    assert [type(cmd) for cmd in commands] == [SysctlDFileRemoveCommand, SysctlDReloadCommand]
    assert commands[1].path is None
    for command in commands:
        await send_command(host, command)
    assert PATH not in host.remote_files
    assert (await materialize(host, op(sysctl_d.file, path=PATH, present=False)))[1] == []


async def test_setting_preserves_comments_collapses_duplicates_and_removes():
    original = b"# keep\nvm.swappiness = 1\nvm.swappiness = 2\nnet.ipv4.ip_forward = 0\n"
    host = SimulatedHost(name="node", remote_files={PATH: original})
    ctx, commands = await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", value=20)
    )
    assert ctx.changed
    assert commands[0].content == (
        "# keep\nvm.swappiness = 20\nnet.ipv4.ip_forward = 0\n"
    )
    for command in commands:
        await send_command(host, command)
    assert (await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", value=20)
    ))[1] == []
    _, commands = await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", present=False, apply=False)
    )
    assert len(commands) == 2
    assert commands[0].content == "# keep\nnet.ipv4.ip_forward = 0\n"
    assert (await materialize(
        host, op(sysctl_d.setting, file=PATH, key="missing.key", present=False)
    ))[1] == []


async def test_setting_absent_key_removal_preserves_missing_final_newline():
    original = b"# keep\nnet.ipv4.ip_forward = 0"
    host = SimulatedHost(name="node", remote_files={PATH: original})
    ctx, commands = await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", present=False)
    )
    assert not ctx.changed
    assert commands == []
    assert host.remote_files[PATH] == original


async def test_setting_creates_absent_file_but_absent_removal_is_noop():
    host = SimulatedHost(name="node")
    assert (await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", present=False)
    ))[1] == []
    _, commands = await materialize(
        host, op(sysctl_d.setting, file=PATH, key="vm.swappiness", value=10, apply=False)
    )
    assert commands[0].content == "vm.swappiness = 10\n"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"path": PATH, "settings": (("bad key", 1),)},
        {"path": PATH, "settings": (("a.b", "1\ninjected = 2"),)},
    ],
)
async def test_file_rejects_assignment_injection(kwargs):
    with pytest.raises(ValueError):
        await materialize(SimulatedHost(name="node"), op(sysctl_d.file, **kwargs))


async def test_setting_rejects_invalid_key():
    with pytest.raises(ValueError, match="sysctl key"):
        await materialize(
            SimulatedHost(name="node"),
            op(sysctl_d.setting, file=PATH, key="a.b\ninjected", value=1),
        )


async def test_reload_is_stateless_for_system_and_single_file():
    host = SimulatedHost(name="node")
    for target in (None, PATH):
        ctx, commands = await materialize(host, op(sysctl_d.reload, file=target))
        assert ctx.changed
        assert commands == [SysctlDReloadCommand(target)]


async def test_system_reload_backend_follows_the_probe():
    procps = SimulatedHost(name="procps", remote_files={PATH: b""})
    _, commands = await materialize(procps, op(sysctl_d.reload))
    assert commands[0].shell() == "sysctl --system"
    busybox = SimulatedHost(
        name="busybox", busybox_sysctl=True, remote_files={PATH: b""}
    )
    _, commands = await materialize(busybox, op(sysctl_d.reload))
    assert commands[0].shell() == f"sh -c {shlex.quote(_BUSYBOX_SYSTEM_RELOAD)}"
    # The removal paths of the write operations select the same backend.
    _, commands = await materialize(
        busybox, op(sysctl_d.file, path=PATH, present=False)
    )
    assert commands[-1].busybox is True
    _, commands = await materialize(
        procps, op(sysctl_d.file, path=PATH, present=False)
    )
    assert commands[-1].busybox is False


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


async def test_explicit_busybox_argument_skips_the_probe():
    host = CannedShellHost({})
    _, commands = await materialize(host, op(sysctl_d.reload, busybox=True))
    assert "--system" not in commands[0].shell()
    _, commands = await materialize(host, op(sysctl_d.reload, busybox=False))
    assert commands[0].shell() == "sysctl --system"
    # CannedShellHost raises KeyError on any command it was not told about, so
    # an empty shell log proves the probe fact was never consulted.
    assert host.shells == []


async def test_prune_allowlist_removes_only_unmanaged_drop_ins():
    keep = "/etc/sysctl.d/10-keep.conf"
    host = SimulatedHost(
        name="node",
        remote_files={
            keep: b"a.b = 1\n",
            "/etc/sysctl.d/20-remove.conf": b"a.b = 2\n",
            "/etc/sysctl.d/30-remove.conf": b"a.b = 3\n",
            "/etc/sysctl.d/README": b"ignored",
        },
    )
    request = op(sysctl_d.prune, keep=(keep,))
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert [cmd.path for cmd in commands[:-1]] == [
        "/etc/sysctl.d/20-remove.conf",
        "/etc/sysctl.d/30-remove.conf",
    ]
    assert commands[-1] == SysctlDReloadCommand()
    for command in commands:
        await send_command(host, command)
    assert set(host.remote_files) == {keep, "/etc/sysctl.d/README"}
    assert (await materialize(host, request))[1] == []
    assert (await materialize(host, op(sysctl_d.prune, keep=(keep,), apply=False)))[1] == []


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
