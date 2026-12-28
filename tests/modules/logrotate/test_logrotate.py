# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline logrotate seam, transfer, descriptor and simulation tests.

Fact parsing, command shells and quoting, operation plan/no-op commands and
exact ``reason`` strings, argument validation errors and op-level elevation
shells are covered by the native YAML fixture leaves under
``tests/fixtures/modules/logrotate/`` (all 3 public facts, 3 private probes and
4 public operations). Remaining pytests cover SimulatedHost seams and copy
semantics, the private spool ownership-guard transfer, frozen descriptor and
``__str__`` contracts, ``send_command`` state mutators, unknown ``**kwargs``
absorption, ``op()`` meta-parameter stripping, multi-step ``run``/``dry=True``
convergence and logging, ``gather_fact`` fan-out and public exports.
"""

from collections.abc import Generator
from dataclasses import FrozenInstanceError

import pytest

import reemote
from reemote import (
    FactCache,
    Host,
    LogrotateConfig,
    LogrotateRemoveCommand,
    LogrotateStatus,
    LogrotateUploadCommand,
    LogrotateVersion,
    OpContext,
    OperationRequest,
    format_log,
    format_plan,
    logrotate,
    op,
    run,
)
from reemote.drivers import gather_fact, send_command
from reemote.modules.logrotate.logrotate import _spool_path
from tests.simulated_host import SimulatedHost

CONFIG_PATH = "/etc/logrotate.d/myapp"
SPOOL_PATH = _spool_path(CONFIG_PATH)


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


async def test_version_simulated_seam():
    assert await LogrotateVersion.process(SimulatedHost(name="node")) is None
    assert (
        await LogrotateVersion.process(SimulatedHost(name="empty", logrotate_version=""))
        is None
    )
    assert (
        await LogrotateVersion.process(
            SimulatedHost(name="node", logrotate_version="3.22.0")
        )
        == "3.22.0"
    )


async def test_config_simulated_projection_and_copy():
    simulated = SimulatedHost(name="node")
    simulated.remote_files[CONFIG_PATH] = b"/var/log/myapp/*.log {\n weekly\n}\n"
    simulated.remote_files["/etc/logrotate.d/nested/ignored"] = b"{}"
    rules = await LogrotateConfig.process(simulated)
    assert len(rules) == 1
    rules[0]["paths"].append("mutation")
    assert (await LogrotateConfig.process(simulated))[0]["paths"] == [
        "/var/log/myapp/*.log"
    ]


async def test_status_simulated_seam_and_copy():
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


def test_descriptors_are_frozen_hashable_and_upload_has_str():
    upload = LogrotateUploadCommand("content", SPOOL_PATH)
    assert str(upload) == f"scp <logrotate rule> -> {SPOOL_PATH}"
    assert upload == LogrotateUploadCommand("content", SPOOL_PATH)
    assert len({upload, LogrotateUploadCommand("content", SPOOL_PATH)}) == 1
    with pytest.raises(FrozenInstanceError):
        upload.dest = "/tmp/other"


# --- Simulated state mutators and meta-kwargs ---------------------------------


async def test_send_command_seams_apply_rule_removal_and_service_transitions():
    host = SimulatedHost(name="node")
    install_ctx, install_cmds = await materialize(
        host,
        op(
            logrotate.rule,
            name="Rule",
            paths=("/var/log/myapp/*.log",),
            config_file=CONFIG_PATH,
            sudo=True,
        ),
    )
    assert install_ctx.changed
    for command in install_cmds:
        await send_command(host, command, sudo=True)
    assert host.remote_files[CONFIG_PATH] == install_cmds[0].content.encode()

    remove_ctx, remove_cmds = await materialize(
        host,
        op(
            logrotate.rule,
            name="Remove",
            paths=(),
            config_file=CONFIG_PATH,
            present=False,
            sudo=True,
        ),
    )
    assert remove_ctx.changed and remove_cmds == [LogrotateRemoveCommand(CONFIG_PATH)]
    await send_command(host, remove_cmds[0], sudo=True)
    assert CONFIG_PATH not in host.remote_files

    timer_up = op(logrotate.service, name="Up", sudo=True)
    ctx, commands = await materialize(host, timer_up)
    assert ctx.changed
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.services["logrotate.timer"] == "active"
    assert "logrotate.timer" in host.enabled_services

    timer_down = op(logrotate.service, name="Down", running=False, enabled=False)
    ctx, commands = await materialize(host, timer_down)
    assert ctx.changed
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.services["logrotate.timer"] == "inactive"
    assert "logrotate.timer" not in host.enabled_services


@pytest.mark.parametrize(
    ("operation", "kwargs"),
    [
        (logrotate.rule, {"paths": ("/var/log/a.log",), "config_file": CONFIG_PATH}),
        (logrotate.validate, {}),
        (logrotate.rotate, {}),
        (logrotate.service, {}),
    ],
)
async def test_operations_absorb_unknown_kwargs(operation, kwargs):
    host = SimulatedHost(name="node")
    host.remote_files[CONFIG_PATH] = b"old\n"
    request = op(operation, future_flag=True, **kwargs)
    assert request.kwargs["future_flag"] is True
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands
    assert ctx.reason


def test_meta_parameters_are_not_forwarded_to_operation():
    request = op(
        logrotate.rule,
        name="Rule",
        paths=("/var/log/a.log",),
        sudo=True,
        future_flag=True,
    )
    assert request.kwargs == {
        "paths": ("/var/log/a.log",),
        "future_flag": True,
    }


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
