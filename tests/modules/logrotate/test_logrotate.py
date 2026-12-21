# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline fact, operation, descriptor and simulated-transport tests for logrotate."""

import shlex
from collections.abc import Generator

import pytest

import reemote
from reemote import (
    FactCache,
    Host,
    LogrotateConfig,
    LogrotateInstallCommand,
    LogrotateRemoveCommand,
    LogrotateRotateCommand,
    LogrotateServiceCommand,
    LogrotateStatus,
    LogrotateUploadCommand,
    LogrotateValidateCommand,
    LogrotateVersion,
    OpContext,
    OperationRequest,
    format_log,
    format_plan,
    logrotate,
    op,
    run,
)
from reemote.drivers import command_shell, gather_fact, send_command
from reemote.modules.logrotate.logrotate import _render_rule, _spool_path
from tests.simulated_host import SimulatedHost

CONFIG_PATH = "/etc/logrotate.d/myapp"
SPOOL_PATH = _spool_path(CONFIG_PATH)


class CannedShellHost(Host):
    """Return fixed stdout from ``run_shell`` without opening a transport."""

    def __init__(self, outputs):
        super().__init__(name="canned")
        self.outputs = outputs
        self.shells = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self.outputs[shell]


class TransferHost(Host):
    """Capture the spool preparation shell and uploaded bytes."""

    def __init__(self):
        super().__init__(name="transfer")
        self.shells = []
        self.uploads = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append((shell, check))
        return ""

    async def upload_file(self, src, remote: str) -> None:
        self.uploads.append((src.read(), remote))


async def materialize(host: Host, request: OperationRequest):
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


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("logrotate 3.21.0\n", "3.21.0"),
        ("logrotate version 3.18.0\n", "3.18.0"),
        ("", None),
        ("unrelated output\n", None),
    ],
)
def test_version_parser(output, expected):
    assert LogrotateVersion.parse(output.splitlines()) == expected


async def test_version_real_transport_and_simulated_seam():
    host = CannedShellHost({LogrotateVersion.COMMAND: "logrotate 3.21.0\n"})
    assert await LogrotateVersion.process(host) == "3.21.0"
    assert host.shells == [LogrotateVersion.COMMAND]
    assert await LogrotateVersion.process(SimulatedHost(name="node")) is None
    assert (
        await LogrotateVersion.process(
            SimulatedHost(name="node", logrotate_version="3.22.0")
        )
        == "3.22.0"
    )


def test_config_parser_handles_scripts_unknown_directives_and_quoted_paths():
    main = """weekly
rotate 4
/var/log/syslog {
    weekly
    rotate 4
    missingok
    postrotate
        systemctl reload rsyslog.service
    endscript
}
"""
    dropin = """/var/log/myapp/*.log /var/log/other\\#app.log { # comment
    daily
    rotate\t14
    compress
    delaycompress
    notifempty
    create 0640 myapp adm
    sharedscripts
    prerotate
        echo before
    endscript
    postrotate
        systemctl reload myapp
    endscript
    dateext
}
/var/log/ignored.log
    daily
"""
    output = f"/etc/logrotate.conf\0{main}\0/etc/logrotate.d/myapp\0{dropin}\0"
    rules = LogrotateConfig.parse([output])
    assert len(rules) == 2
    assert rules[0] == {
        "source": "/etc/logrotate.conf",
        "paths": ["/var/log/syslog"],
        "frequency": "weekly",
        "rotate": 4,
        "compress": False,
        "delaycompress": False,
        "missingok": True,
        "notifempty": False,
        "create": None,
        "sharedscripts": False,
        "prerotate": None,
        "postrotate": "systemctl reload rsyslog.service",
        "directives": [],
    }
    assert rules[1]["paths"] == ["/var/log/myapp/*.log", "/var/log/other#app.log"]
    assert rules[1]["frequency"] == "daily"
    assert rules[1]["rotate"] == 14
    assert rules[1]["create"] == ["0640", "myapp", "adm"]
    assert rules[1]["prerotate"] == "echo before"
    assert rules[1]["postrotate"] == "systemctl reload myapp"
    assert rules[1]["directives"] == ["dateext"]


def test_config_parser_sorts_sources_independently_of_shell_locale():
    output = (
        "/etc/logrotate.d/zeta\0/var/log/zeta {\n daily\n}\n\0"
        "/etc/logrotate.conf\0/var/log/main {\n weekly\n}\n\0"
        "/etc/logrotate.d/alpha\0/var/log/alpha {\n monthly\n}\n\0"
    )
    rules = LogrotateConfig.parse([output])
    assert [rule["source"] for rule in rules] == [
        "/etc/logrotate.conf",
        "/etc/logrotate.d/alpha",
        "/etc/logrotate.d/zeta",
    ]


async def test_config_real_transport_and_simulated_projection():
    output = "/etc/logrotate.conf\0/var/log/syslog {\n daily\n rotate 7\n}\n\0"
    host = CannedShellHost({LogrotateConfig.COMMAND: output})
    assert (await LogrotateConfig.process(host))[0]["paths"] == ["/var/log/syslog"]
    simulated = SimulatedHost(name="node")
    simulated.remote_files[CONFIG_PATH] = b"/var/log/myapp/*.log {\n weekly\n}\n"
    simulated.remote_files["/etc/logrotate.d/nested/ignored"] = b"{}"
    rules = await LogrotateConfig.process(simulated)
    assert len(rules) == 1
    rules[0]["paths"].append("mutation")
    assert (await LogrotateConfig.process(simulated))[0]["paths"] == [
        "/var/log/myapp/*.log"
    ]


def test_status_parser_normalizes_timestamps_and_skips_bad_rows():
    output = [
        "logrotate state -- version 2",
        '"/var/log/syslog" 2026-12-2-3:4:5',
        '"/var/log/myapp/*.log" 2026-1-9',
        "malformed",
        '"/bad" not-a-date',
    ]
    assert LogrotateStatus.parse(output) == {
        "/var/log/syslog": {"last_rotated": "2026-12-02T03:04:05"},
        "/var/log/myapp/*.log": {"last_rotated": "2026-01-09"},
    }


async def test_status_real_transport_and_simulated_seam():
    host = CannedShellHost(
        {LogrotateStatus.COMMAND: '"/var/log/syslog" 2026-12-2\n'}
    )
    assert await LogrotateStatus.process(host) == {
        "/var/log/syslog": {"last_rotated": "2026-12-02"}
    }
    simulated = SimulatedHost(name="node")
    assert await LogrotateStatus.process(simulated) == {}
    simulated.remote_files["/var/lib/logrotate/status"] = (
        b'"/var/log/syslog" 2026-12-2\n'
    )
    entries = await LogrotateStatus.process(simulated)
    entries["/var/log/syslog"]["last_rotated"] = "changed"
    assert (await LogrotateStatus.process(simulated))["/var/log/syslog"] == {
        "last_rotated": "2026-12-02"
    }


# --- Descriptors -------------------------------------------------------------


async def test_upload_creates_or_verifies_private_spool_directory():
    host = TransferHost()
    await LogrotateUploadCommand("content", SPOOL_PATH).transfer(host)

    shell, check = host.shells[0]
    assert check is True
    assert "mkdir -m 0700" in shell
    assert "mkdir -p" not in shell
    assert "stat -c %u" in shell
    assert "stat -c %a" in shell
    assert "test ! -L" in shell
    assert host.uploads == [(b"content", SPOOL_PATH)]


def test_descriptor_shell_rendering_and_elevation():
    assert LogrotateValidateCommand("/etc/logrotate.conf").shell() == (
        "logrotate -d /etc/logrotate.conf"
    )
    assert LogrotateRotateCommand(
        "/etc/logrotate.d/my app", "/var/lib/logrotate/status"
    ).shell() == (
        "logrotate -vf -s /var/lib/logrotate/status "
        "'/etc/logrotate.d/my app'"
    )
    assert LogrotateRemoveCommand("/etc/logrotate.d/my app").shell() == (
        "rm -f -- '/etc/logrotate.d/my app'"
    )
    assert LogrotateServiceCommand("start", "logrotate.timer").shell() == (
        "systemctl start logrotate.timer"
    )
    upload = LogrotateUploadCommand("content", SPOOL_PATH)
    assert str(upload) == f"scp <logrotate rule> -> {SPOOL_PATH}"
    assert command_shell(LogrotateValidateCommand(CONFIG_PATH), sudo=True) == (
        f"sudo logrotate -d {CONFIG_PATH}"
    )
    install = LogrotateInstallCommand(SPOOL_PATH, CONFIG_PATH)
    assert command_shell(install, sudo=True).startswith("sudo sh -c ")


def test_spool_validation_runs_from_a_root_owned_copy():
    # Elevated logrotate >= 3.21 exits non-zero on a login-user-owned config,
    # so the spool is validated through a sibling copy (root's cp lands a
    # root-owned file) that is removed whatever the validator reports.
    check = f"{SPOOL_PATH}.check"
    command = LogrotateValidateCommand(SPOOL_PATH, copy_check=True)
    prefix, _flag, inner = shlex.split(command.shell())
    assert prefix == "sh"
    assert inner == (
        f"cp {SPOOL_PATH} {check} && chmod 600 {check} && "
        f"logrotate -d {check}; rc=$?; rm -f {check}; exit $rc"
    )
    assert LogrotateValidateCommand(SPOOL_PATH).shell() == f"logrotate -d {SPOOL_PATH}"


# --- Rules -------------------------------------------------------------------


async def test_rule_renders_spools_validates_and_installs():
    host = SimulatedHost(name="node")
    request = op(
        logrotate.rule,
        name="Rule",
        paths=("/var/log/myapp/*.log",),
        config_file=CONFIG_PATH,
        postrotate="systemctl reload myapp",
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert ctx.reason == f"install logrotate rule at {CONFIG_PATH}"
    assert [type(command) for command in commands] == [
        LogrotateUploadCommand,
        LogrotateValidateCommand,
        LogrotateInstallCommand,
    ]
    assert commands[1].copy_check is True
    content = commands[0].content
    assert content.startswith("'/var/log/myapp/*.log' {\n")
    assert "    rotate 7\n" in content
    assert "    create" not in content
    assert "    postrotate\n        systemctl reload myapp\n    endscript\n" in content
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.remote_files[CONFIG_PATH] == content.encode()

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []


async def test_rule_without_validation_and_with_create():
    host = SimulatedHost(name="node")
    request = op(
        logrotate.rule,
        name="Rule",
        paths=("/var/log/myapp/*.log",),
        config_file=CONFIG_PATH,
        compress=False,
        delaycompress=False,
        create=("0640", "myapp", "adm"),
        validate=False,
    )
    _, commands = await materialize(host, request)
    assert [type(command) for command in commands] == [
        LogrotateUploadCommand,
        LogrotateInstallCommand,
    ]
    assert "create 0640 myapp adm" in commands[0].content
    assert "compress" not in commands[0].content


async def test_rule_removal_is_idempotent():
    host = SimulatedHost(name="node")
    host.remote_files[CONFIG_PATH] = b"old"
    request = op(
        logrotate.rule,
        name="Remove",
        paths=(),
        config_file=CONFIG_PATH,
        present=False,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [LogrotateRemoveCommand(CONFIG_PATH)]
    await send_command(host, commands[0], sudo=True)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"paths": ()},
        {"paths": ("relative/path",)},
        {"paths": ("/var/log/a\nb",)},
        {"config_file": "relative"},
        {"frequency": "sometimes"},
        {"rotate": -1},
        {"rotate": True},
        {"delaycompress": True, "compress": False},
        {"create": ("999", "root", "root")},
        {"create": ("0644", "", "root")},
        {"postrotate": "echo x\nendscript\n"},
    ],
)
async def test_rule_rejects_invalid_arguments(kwargs):
    values = {"paths": ("/var/log/app.log",), "config_file": CONFIG_PATH, **kwargs}
    request = op(logrotate.rule, name="Invalid", **values)
    with pytest.raises(ValueError):
        await materialize(SimulatedHost(name="node"), request)


def test_render_rule_is_deterministic_and_quotes_paths():
    content = _render_rule(
        ("/var/log/my app/*.log",),
        "daily",
        7,
        True,
        True,
        True,
        True,
        None,
        True,
        None,
        None,
    )
    assert content == (
        "'/var/log/my app/*.log' {\n"
        "    daily\n"
        "    rotate 7\n"
        "    compress\n"
        "    delaycompress\n"
        "    missingok\n"
        "    notifempty\n"
        "    sharedscripts\n"
        "}\n"
    )


# --- Stateless operations and service ---------------------------------------


async def test_validate_and_rotate_always_yield_and_quote_paths():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host, op(logrotate.validate, name="Validate", config_file="/etc/log rotate.conf")
    )
    assert ctx.changed and commands == [
        LogrotateValidateCommand("/etc/log rotate.conf")
    ]
    ctx, commands = await materialize(
        host,
        op(
            logrotate.rotate,
            name="Rotate",
            config_file=CONFIG_PATH,
            state="/var/lib/logrotate/status",
        ),
    )
    assert ctx.changed and commands == [
        LogrotateRotateCommand(CONFIG_PATH, "/var/lib/logrotate/status")
    ]


async def test_service_converges_running_and_enabled_state():
    host = SimulatedHost(name="node")
    request = op(logrotate.service, name="Timer", sudo=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [
        LogrotateServiceCommand("start", "logrotate.timer"),
        LogrotateServiceCommand("enable", "logrotate.timer"),
    ]
    for command in commands:
        await send_command(host, command, sudo=True)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []

    stopped = op(logrotate.service, name="Timer", running=False, enabled=False)
    ctx, commands = await materialize(host, stopped)
    assert commands == [
        LogrotateServiceCommand("stop", "logrotate.timer"),
        LogrotateServiceCommand("disable", "logrotate.timer"),
    ]


# --- End to end and exports --------------------------------------------------


async def test_end_to_end_dry_run_apply_and_repeat_noop():
    host = SimulatedHost(name="node")

    def deploy(_host: Host) -> Generator[OperationRequest]:
        yield op(
            logrotate.rule,
            name="Rule",
            paths=("/var/log/myapp/*.log",),
            config_file=CONFIG_PATH,
            sudo=True,
        )
        yield op(logrotate.service, name="Timer", sudo=True)

    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(
        inventory, deploy, host_factory=lambda entry: host, dry=True
    )
    assert report is None
    assert all(item.changed for item in plans["node"])
    assert host.remote_files == {}
    assert "install logrotate rule" in format_plan(plans)

    _, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert CONFIG_PATH in host.remote_files
    assert host.services["logrotate.timer"] == "active"
    assert "logrotate.timer" in host.enabled_services
    assert "$ sudo " in format_log(report, show_commands=True)

    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert all(not item.changed for item in plans["node"])


async def test_public_exports_are_complete():
    for name in logrotate.logrotate.__all__:
        assert hasattr(logrotate, name)
    for name in (
        "LogrotateConfig",
        "LogrotateInstallCommand",
        "LogrotateRemoveCommand",
        "LogrotateRotateCommand",
        "LogrotateRule",
        "LogrotateServiceCommand",
        "LogrotateStatus",
        "LogrotateStatusEntry",
        "LogrotateUploadCommand",
        "LogrotateValidateCommand",
        "LogrotateVersion",
        "logrotate",
    ):
        assert name in reemote.__all__ and hasattr(reemote, name)
    assert "rule" not in reemote.__all__
    assert await gather_fact([SimulatedHost(name="node")], LogrotateVersion) == {
        "node": None
    }
