# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for systemd-journald facts, descriptors and operations."""

import asyncio
import os
import shlex
import subprocess
from collections.abc import Generator
from types import SimpleNamespace

import pytest

import reemote
from reemote import Host, format_log, format_plan, gather_fact, op, run, run_prepare
from reemote.core import FactCache, OpContext, OperationRequest
from reemote.drivers import command_shell, send_command
from reemote.modules import systemd_journald
from reemote.modules.systemd_journald.systemd_journald import (
    JournaldConfig,
    JournaldConfigInstallCommand,
    JournaldConfigRemoveCommand,
    JournaldConfigUploadCommand,
    JournaldDirectoryCommand,
    JournaldDiskUsage,
    JournaldMaintenanceCommand,
    JournaldRestartCommand,
    JournaldStorageMode,
    JournaldVerifyStatus,
    _dropin_path,
    _JournaldPersistentDirectory,
    _parse_config,
    _parse_size,
    _render_config,
    _spool_path,
    config,
    flush,
    persistent,
    rotate,
    vacuum,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
]
DROPIN = "/etc/systemd/journald.conf.d/99-reemote.conf"
PERSISTENT_DROPIN = "/etc/systemd/journald.conf.d/99-reemote-persistent.conf"
SETTINGS = (("SystemMaxUse", "500M"), ("Compress", True))


class CannedShellHost(Host):
    """Return fixed stdout while recording every real-transport shell."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._stdout


async def materialize(host: Host, operation, **kwargs):
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


# --- Facts -------------------------------------------------------------------


def test_parse_config_honors_sections_comments_and_last_value():
    output = [
        "# /etc/systemd/journald.conf",
        "[Journal]",
        "Storage=persistent",
        "SystemMaxUse=100M",
        "; comment",
        "[Other]",
        "Ignored=yes",
        "[Journal]",
        "SystemMaxUse = 500M",
        "ForwardToSyslog=no",
        "malformed",
    ]
    assert _parse_config(output) == {
        "Storage": "persistent",
        "SystemMaxUse": "500M",
        "ForwardToSyslog": "no",
    }


async def test_config_real_transport_and_command():
    host = CannedShellHost("[Journal]\nStorage=persistent\nSystemMaxUse=500M\n")
    assert await JournaldConfig.process(host) == {
        "Storage": "persistent",
        "SystemMaxUse": "500M",
    }
    assert host.shells == [JournaldConfig.COMMAND]
    assert "cat-config systemd/journald.conf" in JournaldConfig.COMMAND


async def test_config_simulated_seam_merges_dropins_and_copies():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/journald.conf": b"[Journal]\nStorage=auto\n",
            "/etc/systemd/journald.conf.d/90-first.conf": b"[Journal]\nCompress=no\n",
            "/etc/systemd/journald.conf.d/99-last.conf": b"[Journal]\nCompress=yes\n",
            "/etc/systemd/journald.conf.d/ignored.txt": b"[Journal]\nBad=yes\n",
        },
    )
    result = await JournaldConfig.process(host)
    assert result == {"Storage": "auto", "Compress": "yes"}
    result["Storage"] = "none"
    assert await JournaldConfig.process(host) == {"Storage": "auto", "Compress": "yes"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Archived and active journals take up 0B in the file system.", 0),
        ("Archived and active journals take up 1.5G in the file system.", 1610612736),
        ("Archived and active journals take up 512K in the file system.", 524288),
        ("Archived and active journals take up 2M in the file system.", 2097152),
        ("no journals available", None),
        ("", None),
    ],
)
def test_disk_usage_parser(text, expected):
    assert JournaldDiskUsage.parse([text]) == expected


async def test_disk_usage_real_transport_and_seam():
    host = CannedShellHost("Archived and active journals take up 1.5G in the file system.\n")
    assert await JournaldDiskUsage.process(host) == 1610612736
    assert host.shells == ["LC_ALL=C journalctl --disk-usage 2>/dev/null || true"]
    simulated = SimulatedHost(name="h", journald_disk_usage=1234)
    assert await JournaldDiskUsage.process(simulated) == 1234


@pytest.mark.parametrize(
    ("config", "persistent_dir", "expected"),
    [
        ("", False, "volatile"),
        ("", True, "persistent"),
        ("Storage=persistent", False, "persistent"),
        ("Storage=volatile", True, "volatile"),
        ("Storage=none", True, "none"),
        ("Storage=invalid", False, "volatile"),
    ],
)
def test_storage_mode_parser(config, persistent_dir, expected):
    lines = ["[Journal]", config] if config else []
    if persistent_dir:
        lines.append(JournaldStorageMode._MARKER)
    assert JournaldStorageMode.parse(lines) == expected


async def test_storage_mode_real_transport_and_simulated_directory():
    host = CannedShellHost("[Journal]\n" + JournaldStorageMode._MARKER + "\n")
    assert await JournaldStorageMode.process(host) == "persistent"
    simulated = SimulatedHost(name="h")
    assert await JournaldStorageMode.process(simulated) == "volatile"
    simulated.make_directory("/var/log/journal")
    assert await JournaldStorageMode.process(simulated) == "persistent"


@pytest.mark.parametrize(
    ("configured", "persistent_dir", "expected"),
    [
        ("persistent", False, "persistent"),
        ("volatile", True, "volatile"),
        ("none", True, "none"),
        ("auto", False, "volatile"),
        ("auto", True, "persistent"),
    ],
)
async def test_storage_mode_simulated_seam_honors_explicit_storage(
    configured, persistent_dir, expected
):
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/journald.conf": f"[Journal]\nStorage={configured}\n".encode()
        },
    )
    if persistent_dir:
        host.make_directory("/var/log/journal")
    assert await JournaldStorageMode.process(host) == expected


@pytest.mark.parametrize(("marker", "expected"), [("True", True), ("False", False)])
def test_verify_status_parser(marker, expected):
    assert JournaldVerifyStatus.parse([f"#reemote-journald-verify {marker}"]) is expected
    assert JournaldVerifyStatus.parse([]) is False


async def test_verify_status_real_transport_and_seam():
    host = CannedShellHost("#reemote-journald-verify False\n")
    assert await JournaldVerifyStatus.process(host) is False
    assert await JournaldVerifyStatus.process(
        SimulatedHost(name="h", journald_verify_status=True)
    ) is True


async def test_gather_fact_forwards_all_public_facts():
    host = SimulatedHost(name="h")
    assert await gather_fact([host], JournaldConfig) == {"h": {}}
    assert await gather_fact([host], JournaldDiskUsage) == {"h": 0}
    assert await gather_fact([host], JournaldStorageMode) == {"h": "volatile"}
    assert await gather_fact([host], JournaldVerifyStatus) == {"h": False}


# --- Descriptors and validation ---------------------------------------------


def test_render_config_is_sorted_hashable_and_collapses_duplicates():
    assert _render_config((("Storage", "persistent"), ("Compress", True))) == (
        "[Journal]\nCompress=yes\nStorage=persistent\n"
    )
    assert _render_config((("Compress", True), ("Compress", False))) == (
        "[Journal]\nCompress=no\n"
    )
    with pytest.raises(ValueError):
        _render_config((("bad key", "x"),))
    with pytest.raises(ValueError):
        _render_config((("Compress", "yes\nStorage=none"),))
    with pytest.raises(ValueError):
        _render_config((("Compress", "yes\\"),))


@pytest.mark.parametrize("name", ["../x.conf", "/tmp/x.conf", "x.txt", "x\n.conf"])
def test_dropin_name_rejects_traversal_and_non_conf_names(name):
    with pytest.raises(ValueError):
        _dropin_path(name)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("500M", 524288000),
        ("1G", 1073741824),
        ("1024", 1024),
        ("9007199254740993", 9007199254740993),
    ],
)
def test_parse_size(value, expected):
    assert _parse_size(value) == expected


def test_install_and_maintenance_shell_rendering():
    spool = _spool_path(DROPIN)
    install = JournaldConfigInstallCommand(spool=spool, dest=DROPIN)
    assert "install -m 0644" in install.shell()
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    upload = JournaldConfigUploadCommand(content="[Journal]\n", dest=spool)
    assert str(upload) == f"scp <journald drop-in> -> {spool}"
    assert not hasattr(upload, "shell")
    assert JournaldConfigRemoveCommand(path=DROPIN).shell() == f"rm -f {DROPIN}"
    assert JournaldRestartCommand().shell() == "systemctl restart systemd-journald.service"
    assert JournaldMaintenanceCommand(action="vacuum", size="500M", time="14d", files=2).shell() == (
        "journalctl --vacuum-size=500M --vacuum-time=14d --vacuum-files=2"
    )
    assert JournaldMaintenanceCommand(action="rotate").shell() == "journalctl --rotate"
    assert JournaldMaintenanceCommand(action="flush").shell() == "journalctl --flush"


# --- config ------------------------------------------------------------------


async def test_config_writes_spool_restarts_and_converges():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, config, settings=SETTINGS)
    assert ctx.changed is True
    assert "will write" in ctx.reason
    assert [type(command) for command in commands] == [
        JournaldConfigUploadCommand,
        JournaldConfigInstallCommand,
        JournaldRestartCommand,
    ]
    assert commands[0].content == "[Journal]\nCompress=yes\nSystemMaxUse=500M\n"
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[DROPIN] == commands[0].content.encode()
    assert _spool_path(DROPIN) not in host.remote_files
    ctx, commands = await materialize(host, config, settings=SETTINGS)
    assert ctx.changed is False
    assert commands == []


async def test_config_removal_restart_option_and_no_restart_branch():
    host = SimulatedHost(name="h", remote_files={DROPIN: b"[Journal]\nCompress=yes\n"})
    ctx, commands = await materialize(host, config, present=False)
    assert ctx.changed is True
    assert [type(command) for command in commands] == [
        JournaldConfigRemoveCommand,
        JournaldRestartCommand,
    ]
    await send_command(host, commands[0])
    assert DROPIN not in host.remote_files
    host.remote_files[DROPIN] = b"[Journal]\nCompress=yes\n"
    ctx, commands = await materialize(host, config, present=False, restarted=False)
    assert [type(command) for command in commands] == [JournaldConfigRemoveCommand]
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, config, settings=SETTINGS, restarted=False)
    assert JournaldRestartCommand not in [type(command) for command in commands]
    ctx, commands = await materialize(host, config, present=False)
    assert ctx.changed is False
    assert commands == []


async def test_config_rejects_invalid_settings_before_reading_fact():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError):
        await materialize(host, config, settings=(("bad key", "x"),))


# --- persistent --------------------------------------------------------------


async def test_persistent_enabled_repairs_directory_config_restarts_and_flushes():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, persistent, enabled=True)
    assert ctx.changed is True
    assert [type(command) for command in commands] == [
        JournaldDirectoryCommand,
        JournaldConfigUploadCommand,
        JournaldConfigInstallCommand,
        JournaldRestartCommand,
        JournaldMaintenanceCommand,
    ]
    for command in commands:
        await send_command(host, command)
    assert host.directory_stats["/var/log/journal"] == {
        "mode": 2755,
        "user": "root",
        "group": "systemd-journal",
    }
    assert host.remote_files[PERSISTENT_DROPIN] == b"[Journal]\nStorage=persistent\n"
    assert await JournaldStorageMode.process(host) == "persistent"
    ctx, commands = await materialize(host, persistent, enabled=True)
    assert ctx.changed is False
    assert commands == []


async def test_persistent_disabled_switches_to_volatile_then_removes_directory():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/journald.conf": b"[Journal]\nStorage=persistent\n",
        },
    )
    host.make_directory("/var/log/journal")
    ctx, commands = await materialize(host, persistent, enabled=False)
    assert ctx.changed is True
    assert [type(command) for command in commands] == [
        JournaldConfigUploadCommand,
        JournaldConfigInstallCommand,
        JournaldRestartCommand,
        JournaldDirectoryCommand,
    ]
    for command in commands:
        await send_command(host, command)
    assert "/var/log/journal" not in host.directory_stats
    assert await JournaldStorageMode.process(host) == "volatile"
    ctx, commands = await materialize(host, persistent, enabled=False)
    assert ctx.changed is False
    assert commands == []


# --- elevation of the compound directory repair -------------------------------


JOURNAL_DIR = "/var/log/journal"
DIRECTORY_REPAIR = (
    f"mkdir -p {JOURNAL_DIR} && chown root:systemd-journal {JOURNAL_DIR} "
    f"&& chmod 2755 {JOURNAL_DIR}"
)


def test_directory_repair_renders_as_one_elevated_shell():
    command = JournaldDirectoryCommand(enabled=True)
    assert command.shell() == f"sh -c {shlex.quote(DIRECTORY_REPAIR)}"
    rendered = command_shell(command, sudo=True)
    assert rendered == f"sudo sh -c {shlex.quote(DIRECTORY_REPAIR)}"
    # sudo execs its argument directly, so the whole repair has to reach it as
    # ONE argument; an unwrapped ``&&`` chain parses as `sudo mkdir ... && chown
    # ...`, elevating only mkdir and leaving chown/chmod to the login user.
    assert shlex.split(rendered) == ["sudo", "sh", "-c", DIRECTORY_REPAIR]
    for script in (rendered, DIRECTORY_REPAIR):
        syntax = subprocess.run(
            ["sh", "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert syntax.returncode == 0, syntax.stderr


def test_directory_removal_stays_a_single_elevated_command():
    command = JournaldDirectoryCommand(enabled=False)
    assert command.shell() == f"rm -rf -- {JOURNAL_DIR}"
    assert command_shell(command, sudo=True) == f"sudo rm -rf -- {JOURNAL_DIR}"


async def test_directory_repair_elevates_every_verb(tmp_path, monkeypatch):
    """Run the rendered repair locally with stub tools that refuse a plain call.

    The offline seam applies a descriptor's effect without building shell text,
    so this is the test that actually exercises the escalation: each stub exits
    93 unless the fake sudo marked the call elevated, which is only possible
    when mkdir/chown/chmod all sit inside the single ``sh -c`` payload.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = bin_dir / "calls.txt"
    sudo = bin_dir / "sudo"
    sudo.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = -u ]; then shift 2; fi\n'
        "export REEMOTE_TEST_ELEVATED=1\n"
        'exec "$@"\n'
    )
    sudo.chmod(0o755)
    for tool in ("mkdir", "chown", "chmod"):
        script = bin_dir / tool
        script.write_text(
            "#!/bin/sh\n"
            '[ "$REEMOTE_TEST_ELEVATED" = 1 ] || exit 93\n'
            f"printf '{tool}\\n' >> {shlex.quote(str(calls))}\n"
        )
        script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.delenv("REEMOTE_TEST_ELEVATED", raising=False)

    class LocalShellHost(Host):
        """Keep Host's real escalation builders; replace only the transport."""

        async def _run_shell(self, shell: str):
            result = await asyncio.to_thread(
                subprocess.run,
                ["sh", "-c", shell],
                capture_output=True,
                text=True,
                check=False,
            )
            return SimpleNamespace(
                exit_status=result.returncode, stdout=result.stdout, stderr=result.stderr
            )

    host = LocalShellHost(name="local", privilege={})
    await send_command(host, JournaldDirectoryCommand(enabled=True), sudo=True)
    assert calls.read_text().splitlines() == ["mkdir", "chown", "chmod"]


async def test_persistent_repairs_wrong_directory_metadata_without_config_write():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/journald.conf": b"[Journal]\nStorage=persistent\n",
            PERSISTENT_DROPIN: b"[Journal]\nStorage=persistent\n",
        },
    )
    host.directory_stats["/var/log/journal"] = {
        "mode": 755,
        "user": "root",
        "group": "root",
    }
    _ctx, commands = await materialize(host, persistent)
    assert [type(command) for command in commands] == [
        JournaldDirectoryCommand,
        JournaldMaintenanceCommand,
    ]
    for command in commands:
        await send_command(host, command)
    assert await _JournaldPersistentDirectory.process(host) == (
        "2755",
        "root",
        "systemd-journal",
    )


@pytest.mark.parametrize(
    "current_dropin",
    [None, b"[Journal]\nStorage=volatile\n"],
)
async def test_persistent_manages_dedicated_dropin_when_effective_mode_already_matches(
    current_dropin,
):
    remote_files = {
        "/etc/systemd/journald.conf": b"[Journal]\nStorage=persistent\n",
        "/etc/systemd/journald.conf.d/zz-effective.conf": (
            b"[Journal]\nStorage=persistent\n"
        ),
    }
    if current_dropin is not None:
        remote_files[PERSISTENT_DROPIN] = current_dropin
    host = SimulatedHost(name="h", remote_files=remote_files)
    host.directory_stats["/var/log/journal"] = {
        "mode": 2755,
        "user": "root",
        "group": "systemd-journal",
    }
    ctx, commands = await materialize(host, persistent, enabled=True)
    assert ctx.changed is True
    assert [type(command) for command in commands] == [
        JournaldConfigUploadCommand,
        JournaldConfigInstallCommand,
        JournaldRestartCommand,
    ]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, persistent, enabled=True)
    assert ctx.changed is False
    assert commands == []


@pytest.mark.parametrize(
    ("enabled", "managed_mode", "override_mode"),
    [(True, "persistent", "volatile"), (False, "volatile", "persistent")],
)
async def test_persistent_reports_later_dropin_override(
    enabled, managed_mode, override_mode
):
    host = SimulatedHost(
        name="h",
        remote_files={
            PERSISTENT_DROPIN: f"[Journal]\nStorage={managed_mode}\n".encode(),
            "/etc/systemd/journald.conf.d/zz-override.conf": (
                f"[Journal]\nStorage={override_mode}\n"
            ).encode(),
        },
    )
    with pytest.raises(ValueError, match="later drop-in overrides it"):
        await materialize(host, persistent, enabled=enabled)


# --- vacuum / rotate / flush --------------------------------------------------


async def test_vacuum_size_threshold_skips_or_runs():
    host = SimulatedHost(name="h", journald_disk_usage=100)
    ctx, commands = await materialize(host, vacuum, size="1K")
    assert ctx.changed is False
    assert commands == []
    host.journald_disk_usage = 2048
    ctx, commands = await materialize(host, vacuum, size="1K")
    assert ctx.changed is True
    assert commands == [JournaldMaintenanceCommand(action="vacuum", size="1K")]
    await send_command(host, commands[0])
    assert host.journald_disk_usage == 0


async def test_vacuum_time_and_files_are_stateless_but_validated():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, vacuum, time="14d", files=2)
    assert ctx.changed is True
    assert len(commands) == 1
    for kwargs in (
        {},
        {"size": "bad"},
        {"size": 1},
        {"files": -1},
        {"files": "2"},
        {"files": True},
        {"time": "14d\nbad"},
        {"time": 14},
    ):
        with pytest.raises(ValueError):
            await materialize(host, vacuum, **kwargs)


async def test_rotate_and_flush_always_yield_maintenance_commands():
    host = SimulatedHost(name="h")
    for operation, action in ((rotate, "rotate"), (flush, "flush")):
        ctx, commands = await materialize(host, operation, ignored=True)
        assert ctx.changed is True
        assert commands == [JournaldMaintenanceCommand(action=action)]


# --- End-to-end and exports --------------------------------------------------


def configure(host: Host) -> Generator[OperationRequest]:
    yield op(systemd_journald.config, name="Configure journald", settings=SETTINGS, sudo=True)
    yield op(systemd_journald.config, name="Configure again", settings=SETTINGS, sudo=True)


def persist(host: Host) -> Generator[OperationRequest]:
    yield op(
        systemd_journald.persistent,
        name="Enable persistent journal storage",
        enabled=True,
        sudo=True,
    )


def empty_factory(entry: dict) -> Host:
    return SimulatedHost.from_inventory(entry)


async def test_config_end_to_end_lockstep_dry_and_second_pass_noop():
    plans, report, hosts = await run(INVENTORY, configure, host_factory=empty_factory)
    assert [entry.changed for entry in plans["web1"]] == [True, True]
    assert report is not None
    assert [entry.name for entry in report.log] == [
        "Configure journald",
        "Configure journald",
        "Configure again",
        "Configure again",
    ]
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl restart systemd-journald.service") == 2
    assert "Configure journald" in format_plan(plans)
    for host in hosts:
        assert host.remote_files[DROPIN].endswith(b"SystemMaxUse=500M\n")
        _runtimes, converged = await run_prepare([host], configure)
        assert [entry.changed for entry in converged[host.name]] == [False, False]

    _plans, dry_report, dry_hosts = await run(
        INVENTORY, configure, host_factory=empty_factory, dry=True
    )
    assert dry_report is None
    assert all(host.remote_files == {} for host in dry_hosts)


async def test_persistent_apply_log_shows_the_repair_inside_one_sudo():
    """The apply log renders the elevation the transport actually sends."""
    _plans, report, _hosts = await run(INVENTORY, persist, host_factory=empty_factory)
    assert report is not None
    log = format_log(report, show_commands=True)
    assert f"$ sudo sh -c {shlex.quote(DIRECTORY_REPAIR)}" in log
    assert "$ sudo mkdir -p /var/log/journal && " not in log


def test_exports_are_namespace_and_top_level_for_facts_and_descriptors():
    for symbol in (
        JournaldConfig,
        JournaldDiskUsage,
        JournaldStorageMode,
        JournaldVerifyStatus,
        JournaldConfigUploadCommand,
        JournaldConfigInstallCommand,
        JournaldConfigRemoveCommand,
        JournaldDirectoryCommand,
        JournaldMaintenanceCommand,
        JournaldRestartCommand,
    ):
        assert getattr(systemd_journald, symbol.__name__) is symbol
        assert getattr(reemote, symbol.__name__) is symbol
    for operation in (config, persistent, vacuum, rotate, flush):
        assert getattr(systemd_journald, operation.__name__) is operation
        assert operation.__name__ not in reemote.__all__
