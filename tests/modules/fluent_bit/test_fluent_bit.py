# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Fluent Bit fact parsing, command rendering and operation idempotence."""

import asyncio
import io
import json
import os
import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest

from reemote import fluent_bit
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    gather_fact,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, Host
from reemote.modules.files.files import (
    FileCommand,
    InstallCommand,
    InstallSpoolCommand,
    InstallValidateCommand,
)
from reemote.modules.fluent_bit.fluent_bit import (
    FluentBitBufferStats,
    FluentBitConfigCheck,
    FluentBitPackageCommand,
    FluentBitPlugins,
    FluentBitVersion,
)
from reemote.modules.openrc.openrc import RcServiceCommand, RcUpdateCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from tests.simulated_host import SimulatedHost

HELP = """\
Fluent Bit v4.2.0

Inputs:
              dummy  Dummy input
               tail  Tail files

Filters:
              grep  Grep records

Processors:
             modify  Modify records

Outputs:
             stdout  Stdout output
"""

# Fluent Bit decorates ``--help`` with bold and cursor-column escapes even when
# stdout is a pipe, so the raw stream looks nothing like a rendered terminal.
COLOURED_HELP = (
    "Usage: /opt/fluent-bit/bin/fluent-bit [OPTION]\n"
    "\n"
    " \x1b[1mAvailable Options\x1b[0m\n"
    "  \x1b[24G-c  --config=FILE\x1b[0m   specify a configuration file\n"
    "\n"
    " \x1b[1mInputs\x1b[0m\n"
    "  \x1b[24Gcpu\x1b[0m    \x1b[24G\x1b[1mCPU Usage\x1b[0m\n"
    "  \x1b[24Gmem\x1b[0m    \x1b[24G\x1b[1mMemory Usage\x1b[0m\n"
    "  \x1b[24Gprocess_exporter_metricsProcess Exporter Metrics (Prometheus)\x1b[0m\n"
    "\x1b[24G\x1b[0m\n"
    " \x1b[1mOutputs\x1b[0m\n"
    "  \x1b[24Gstdout\x1b[0m  \x1b[24G\x1b[1mStandard Output\x1b[0m\n"
    " \x1b[1mHelp options\x1b[0m\n"
    "  \x1b[24G-h  --help\x1b[0m   print this help\n"
)
CONFIG = """\
[SERVICE]
    Flush 1

[INPUT]
    Name tail
    Path /var/log/syslog

[OUTPUT]
    Name stdout
    Match *
"""


class CannedShellHost(Host):
    def __init__(self, stdout="", *, stderr="", exit_status=0):
        super().__init__(name="canned")
        self.stdout = stdout
        self.stderr = stderr
        self.exit_status = exit_status
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self.stdout

    async def run_shell_result(self, shell: str):
        self.shells.append(shell)
        return SimpleNamespace(
            stdout=self.stdout, stderr=self.stderr, exit_status=self.exit_status
        )


def context(host: SimulatedHost) -> OpContext:
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


def distro(family: str, name: str | None = None) -> dict:
    return {
        "name": name or family,
        "family": family,
        "major": 1,
        "minor": 0,
        "release_meta": {},
    }


# --- Facts -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (["Fluent Bit v4.2.0"], "4.2.0"),
        (["Fluent Bit 3.2.9"], "3.2.9"),
        (["Fluent Bit v4.0.0-rc1"], "4.0.0-rc1"),
        (["not fluent bit"], None),
        ([], None),
    ],
)
def test_version_parse(output, expected):
    assert FluentBitVersion.parse(output) == expected


async def test_version_uses_binary_fallback_and_simulated_seam():
    host = CannedShellHost("Fluent Bit v4.2.0\n")
    assert await FluentBitVersion.process(host) == "4.2.0"
    assert "/opt/fluent-bit/bin/fluent-bit --version" in host.shells[0]
    assert host.shells[0].endswith("|| true")
    simulated = SimulatedHost(name="h", fluent_bit_version="3.2.9")
    assert await FluentBitVersion.process(simulated) == "3.2.9"
    assert await FluentBitVersion.process(SimulatedHost(name="h")) is None


def test_plugins_parse_qualified_sorted_unique_names():
    plugins = FluentBitPlugins.parse(
        HELP.splitlines() + HELP.splitlines() + ["Options:", "  -c, --config file"]
    )
    assert plugins == [
        "filter:grep",
        "input:dummy",
        "input:tail",
        "output:stdout",
        "processor:modify",
    ]


def test_plugins_parse_colourised_column_aligned_help():
    assert FluentBitPlugins.parse(COLOURED_HELP.splitlines()) == [
        "input:cpu",
        "input:mem",
        "input:process_exporter_metrics",
        "output:stdout",
    ]


async def test_plugins_use_help_and_simulated_seam():
    host = CannedShellHost(HELP)
    assert "output:stdout" in await FluentBitPlugins.process(host)
    assert "--help" in host.shells[0]
    simulated = SimulatedHost(name="h", fluent_bit_plugins=["input:tail"])
    result = await FluentBitPlugins.process(simulated)
    result.append("output:stdout")
    assert simulated.fluent_bit_plugins == ["input:tail"]


def test_config_check_parses_success_and_diagnostics():
    assert FluentBitConfigCheck.parse("", "", 0) == {"valid": True, "errors": []}
    assert FluentBitConfigCheck.parse("output\n", "bad input\n", 1) == {
        "valid": False,
        "errors": ["bad input", "output"],
    }


async def test_config_check_uses_dry_run_and_simulated_seam():
    host = CannedShellHost(stderr="invalid config", exit_status=1)
    assert await FluentBitConfigCheck.process(host, "/etc/fluent bit.conf") == {
        "valid": False,
        "errors": ["invalid config"],
    }
    assert "--dry-run -c '/etc/fluent bit.conf'" in host.shells[0]
    simulated = SimulatedHost(
        name="h",
        fluent_bit_config_checks={
            "/etc/fluent-bit/fluent-bit.conf": {"valid": True, "errors": []}
        },
    )
    result = await FluentBitConfigCheck.process(simulated)
    result["errors"].append("mutated")
    assert (
        simulated.fluent_bit_config_checks["/etc/fluent-bit/fluent-bit.conf"]["errors"]
        == []
    )
    assert (await FluentBitConfigCheck.process(SimulatedHost(name="h")))[
        "valid"
    ] is False


@pytest.mark.parametrize("output", ["", "not json", "[]", "null"])
def test_buffer_stats_tolerates_unavailable_or_non_object(output):
    assert FluentBitBufferStats.parse(output) == {}


def test_buffer_stats_parses_json_and_quotes_endpoint():
    stats = {"input_chunks": {"up": 1, "down": 0}, "output_chunks": {}}
    assert FluentBitBufferStats.parse(json.dumps(stats)) == stats
    assert "http://127.0.0.1:2021/api/v1/storage" in FluentBitBufferStats.command(
        port=2021
    )
    with pytest.raises(ValueError, match="port"):
        FluentBitBufferStats.command(port=0)


async def test_buffer_stats_uses_guarded_curl_and_simulated_seam():
    host = CannedShellHost('{"storage": {"chunks": 1}}')
    assert await FluentBitBufferStats.process(host) == {"storage": {"chunks": 1}}
    assert host.shells[0].startswith("if command -v curl")
    stats = {"chunks": 2}
    simulated = SimulatedHost(name="h", fluent_bit_buffer_stats=stats)
    result = await FluentBitBufferStats.process(simulated)
    result["chunks"] = 99
    assert simulated.fluent_bit_buffer_stats == stats


async def test_gather_fact_forwards_arguments_to_each_simulated_host():
    hosts = [
        SimulatedHost(name="a", fluent_bit_version="4.2.0"),
        SimulatedHost(name="b"),
    ]
    assert await gather_fact(hosts, FluentBitVersion) == {"a": "4.2.0", "b": None}


# --- Package commands --------------------------------------------------------


@pytest.mark.parametrize(
    ("manager", "present", "expected"),
    [
        ("apt", True, "apt-get install -y fluent-bit"),
        ("dnf", True, "dnf install -y fluent-bit"),
        ("apk", True, "apk add fluent-bit"),
        ("apt", False, "apt-get remove -y fluent-bit"),
        ("dnf", False, "dnf remove -y fluent-bit"),
        ("apk", False, "apk del fluent-bit"),
    ],
)
def test_package_command_rendering(manager, present, expected):
    command = FluentBitPackageCommand(manager=manager, present=present)
    assert command.shell() == expected
    assert command_shell(command, sudo=True) == f"sudo {expected}"


def test_package_command_quotes_version():
    command = FluentBitPackageCommand(manager="apt", version="4.2.0; reboot")
    assert command.shell() == "apt-get install -y 'fluent-bit=4.2.0; reboot'"


@pytest.mark.parametrize(
    ("family", "manager"),
    [("Debian", "apt"), ("RedHat", "dnf"), ("Alpine", "apk")],
)
async def test_install_dispatches_by_family(family, manager):
    host = SimulatedHost(name="h", linux_distribution=distro(family))
    ctx = context(host)
    commands = [command async for command in fluent_bit.install(ctx)]
    assert commands == [FluentBitPackageCommand(manager=manager)]
    assert ctx.changed
    await send_command(host, commands[0])
    assert await FluentBitVersion.process(host) is not None
    next_ctx = context(host)
    assert [c async for c in fluent_bit.install(next_ctx)] == []
    assert not next_ctx.changed


async def test_install_pin_and_removal_converge():
    host = SimulatedHost(name="h", linux_distribution=distro("Debian"))
    ctx = context(host)
    commands = [c async for c in fluent_bit.install(ctx, version="4.2.0")]
    assert commands == [FluentBitPackageCommand(manager="apt", version="4.2.0")]
    await send_command(host, commands[0])
    remove_ctx = context(host)
    remove = [c async for c in fluent_bit.install(remove_ctx, present=False)]
    assert remove == [FluentBitPackageCommand(manager="apt", present=False)]
    await send_command(host, remove[0])
    assert await FluentBitVersion.process(host) is None
    noop = context(host)
    assert [c async for c in fluent_bit.install(noop, present=False)] == []
    assert not noop.changed


async def test_install_rejects_unsupported_distribution():
    host = SimulatedHost(name="h", linux_distribution=distro("Archlinux"))
    with pytest.raises(ValueError, match="unsupported distribution"):
        _ = [c async for c in fluent_bit.install(context(host))]


# --- Configuration -----------------------------------------------------------


def command_types(commands):
    return [type(command) for command in commands]


async def test_configure_spools_validates_then_installs_and_restarts():
    host = SimulatedHost(name="h", services={"fluent-bit.service": "active"})
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.configure(
            ctx, io.StringIO(CONFIG), parsers=io.StringIO("[PARSER]\n")
        )
    ]
    assert command_types(commands) == [
        InstallSpoolCommand,
        InstallValidateCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
        SystemctlCommand,
    ]
    assert commands[1].validate.startswith("sh -c ")
    assert '--dry-run -c "$1"' in commands[1].validate
    assert commands[1].validate.endswith(" -- {spool}")
    assert commands[2].dest == "/etc/fluent-bit/fluent-bit.conf"
    assert commands[4].dest.endswith("parsers.conf")
    assert commands[-1] == SystemctlCommand(action="restart", unit="fluent-bit.service")
    assert ctx.changed


@pytest.mark.parametrize(
    "operation", [fluent_bit.configure, fluent_bit.pipeline_include]
)
@pytest.mark.parametrize("use_fallback", [False, True])
@pytest.mark.parametrize("exit_status", [0, 23])
async def test_validation_executes_under_sudo_with_quoted_paths(
    operation, use_fallback, exit_status, tmp_path, monkeypatch
):
    bin_dir = tmp_path / "bin with 'quotes'"
    bin_dir.mkdir()
    sudo = bin_dir / "sudo"
    sudo.write_text('#!/bin/sh\nexec "$@"\n')
    sudo.chmod(0o755)
    binary_path = bin_dir / "fluent-bit"
    binary_path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@"\nexit {exit_status}\n')
    binary_path.chmod(0o755)
    monkeypatch.setattr(
        "reemote.modules.fluent_bit.fluent_bit._FALLBACK_BINARY", str(binary_path)
    )
    binary = str(tmp_path / "absent fluent-bit") if use_fallback else "fluent-bit"
    commands = [
        cmd
        async for cmd in operation(
            context(SimulatedHost(name="h")),
            io.StringIO(CONFIG),
            dest="/etc/fluent-bit/test.conf",
            binary=binary,
            validate=True,
        )
    ]
    validator = next(cmd for cmd in commands if isinstance(cmd, InstallValidateCommand))
    spool = str(tmp_path / "staged 'config'; echo UNEXPECTED.conf")
    validator = replace(validator, spool=spool)
    result = await asyncio.to_thread(
        subprocess.run,
        ["/bin/sh", "-c", command_shell(validator, sudo=True)],
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.defpath}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == exit_status, result.stderr
    assert result.stdout.splitlines() == ["--dry-run", "-c", spool]
    assert not result.stderr


async def test_configure_restarts_only_for_a_file_delta():
    host = SimulatedHost(
        name="h",
        services={"fluent-bit.service": "active"},
        remote_files={"/etc/fluent-bit/fluent-bit.conf": CONFIG.encode()},
    )
    ctx = context(host)
    commands = [c async for c in fluent_bit.configure(ctx, io.StringIO(CONFIG))]
    assert commands == []
    assert not ctx.changed


async def test_configure_preserves_reasons_for_unchanged_optional_files():
    host = SimulatedHost(
        name="h",
        services={"fluent-bit.service": "active"},
        remote_files={"/etc/fluent-bit/parsers.conf": b"[PARSER]\n"},
    )
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.configure(
            ctx, io.StringIO(CONFIG), parsers=io.StringIO("[PARSER]\n")
        )
    ]
    assert len(commands) == 4
    assert "/etc/fluent-bit/fluent-bit.conf is absent" in ctx.reason
    assert "/etc/fluent-bit/parsers.conf" in ctx.reason
    assert "already up to date" in ctx.reason
    assert "fluent-bit will restart" in ctx.reason


async def test_configure_starts_stopped_service_after_a_delta():
    host = SimulatedHost(name="h", services={"fluent-bit.service": "inactive"})
    ctx = context(host)
    commands = [c async for c in fluent_bit.configure(ctx, io.StringIO(CONFIG))]
    assert commands[-1] == SystemctlCommand(action="start", unit="fluent-bit.service")


async def test_invalid_config_never_replaces_destination():
    host = SimulatedHost(
        name="h",
        remote_files={"/etc/fluent-bit/fluent-bit.conf": b"working"},
        services={"fluent-bit.service": "active"},
    )

    src = io.StringIO(CONFIG)

    def deploy(host):
        yield op(
            fluent_bit.configure,
            name="Configure Fluent Bit",
            src=src,
            sudo=True,
        )

    runtimes, plans = await run_prepare([host], deploy)
    spool = plans["h"][0].commands[0].dest
    host.fail_validate.add(spool)
    with pytest.raises(CommandError):
        await run_apply(runtimes, plans=plans)
    assert host.remote_files["/etc/fluent-bit/fluent-bit.conf"] == b"working"


async def test_pipeline_include_install_remove_and_idempotence():
    host = SimulatedHost(name="h")
    dest = "/etc/fluent-bit/conf.d/inputs.conf"
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.pipeline_include(
            ctx, io.StringIO("[INPUT]\n"), dest, validate=True
        )
    ]
    assert commands[2].dest == "/etc/fluent-bit/conf.d/inputs.conf"
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[dest] == b"[INPUT]\n"
    noop = context(host)
    assert [
        c
        async for c in fluent_bit.pipeline_include(noop, io.StringIO("[INPUT]\n"), dest)
    ] == []
    assert not noop.changed
    removal = context(host)
    commands = [
        c
        async for c in fluent_bit.pipeline_include(
            removal, io.StringIO(""), dest, present=False
        )
    ]
    assert commands == [FileCommand(path=dest, present=False)]
    await send_command(host, commands[0])
    absent = context(host)
    assert [
        c
        async for c in fluent_bit.pipeline_include(
            absent, io.StringIO(""), dest, present=False
        )
    ] == []
    assert not absent.changed


async def test_pipeline_include_does_not_validate_fragments_by_default():
    host = SimulatedHost(name="h")
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.pipeline_include(
            ctx, io.StringIO("[INPUT]\n"), "/etc/fluent-bit/conf.d/inputs.conf"
        )
    ]
    assert command_types(commands) == [InstallSpoolCommand, InstallCommand]


# --- Services ----------------------------------------------------------------


async def test_systemd_service_changes_only_missing_state():
    host = SimulatedHost(name="h", services={"fluent-bit.service": "inactive"})
    ctx = context(host)
    commands = [c async for c in fluent_bit.service(ctx, enabled=True)]
    assert commands == [
        SystemctlCommand(action="start", unit="fluent-bit.service"),
        SystemctlCommand(action="enable", unit="fluent-bit.service"),
    ]
    for command in commands:
        await send_command(host, command)
    noop = context(host)
    assert [c async for c in fluent_bit.service(noop, enabled=True)] == []
    assert not noop.changed


async def test_systemd_service_stop_disable_and_restart():
    host = SimulatedHost(
        name="h",
        services={"fluent-bit.service": "active"},
        enabled_services={"fluent-bit.service"},
    )
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.service(
            ctx, running=False, restarted=True, enabled=False
        )
    ]
    assert commands == [
        SystemctlCommand(action="stop", unit="fluent-bit.service"),
        SystemctlCommand(action="disable", unit="fluent-bit.service"),
    ]


async def test_openrc_service_dispatch():
    host = SimulatedHost(
        name="h",
        init_system="openrc",
        openrc_service_states={"default": {"fluent-bit": "crashed"}},
        openrc_runlevels={"default": []},
    )
    ctx = context(host)
    commands = [c async for c in fluent_bit.service(ctx, enabled=True)]
    assert commands == [
        RcServiceCommand(service="fluent-bit", action="restart"),
        RcUpdateCommand(service="fluent-bit", runlevel="default", present=True),
    ]


async def test_service_rejects_unsupported_init():
    host = SimulatedHost(name="h", init_system="sysvinit")
    with pytest.raises(ValueError, match="unsupported init system"):
        _ = [c async for c in fluent_bit.service(context(host))]


# --- End to end --------------------------------------------------------------


async def test_configure_end_to_end_converges():
    src = io.StringIO(CONFIG)

    def deploy(host):
        yield op(
            fluent_bit.configure,
            name="Configure Fluent Bit",
            src=src,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    await run_apply(runtimes, plans=plans)
    assert host.remote_files["/etc/fluent-bit/fluent-bit.conf"] == CONFIG.encode()
    assert host.services["fluent-bit.service"] == "active"
    _runtimes, converged = await run_prepare([host], deploy)
    assert not converged["h"][0].changed


def test_public_exports():
    for name in (
        "FluentBitVersion",
        "FluentBitConfigCheck",
        "FluentBitPlugins",
        "FluentBitBufferStats",
        "FluentBitPackageCommand",
        "FluentBitConfigCheckResult",
        "install",
        "configure",
        "pipeline_include",
        "service",
    ):
        assert name in fluent_bit.__all__
