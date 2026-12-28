# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Fluent Bit unit tests beyond the offline fixture corpus.

Fact parsing/command shells and single-step operation command, no-op, reason,
elevation and ValueError coverage live in tests/fixtures/modules/fluent_bit/
(native fact and operation leaves). Kept here: SimulatedHost seams and their
copy semantics, send_command seam mutators, gather_fact fan-out, real shell
validator subprocess runs, run_prepare/run_apply convergence, port ValueError,
unknown **kwargs absorption and public exports.
"""

import asyncio
import io
import os
import subprocess
from dataclasses import replace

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
from reemote.hosts import CommandError
from reemote.modules.files.files import InstallValidateCommand
from reemote.modules.fluent_bit.fluent_bit import (
    FluentBitBufferStats,
    FluentBitConfigCheck,
    FluentBitPlugins,
    FluentBitVersion,
)
from tests.simulated_host import SimulatedHost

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


# --- Fact seams and validation ----------------------------------------------


async def test_version_simulated_seam():
    simulated = SimulatedHost(name="h", fluent_bit_version="3.2.9")
    assert await FluentBitVersion.process(simulated) == "3.2.9"
    assert await FluentBitVersion.process(SimulatedHost(name="h")) is None
    assert (
        await FluentBitVersion.process(SimulatedHost(name="h", fluent_bit_version=""))
        is None
    )


async def test_plugins_simulated_seam_copies_list():
    simulated = SimulatedHost(name="h", fluent_bit_plugins=["input:tail"])
    result = await FluentBitPlugins.process(simulated)
    result.append("output:stdout")
    assert simulated.fluent_bit_plugins == ["input:tail"]
    assert await FluentBitPlugins.process(SimulatedHost(name="h")) == []


async def test_config_check_simulated_seam():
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
    assert await FluentBitConfigCheck.process(
        simulated, "/etc/fluent-bit/absent.conf"
    ) == {"valid": False, "errors": ["configuration is absent"]}
    assert (await FluentBitConfigCheck.process(SimulatedHost(name="h")))["valid"] is False


@pytest.mark.parametrize("port", [0, 65536, True, "2020"])
def test_buffer_stats_command_rejects_invalid_port(port):
    with pytest.raises(ValueError, match="port must be an integer between 1 and 65535"):
        FluentBitBufferStats.command(port=port)


async def test_buffer_stats_simulated_seam_copies_dict():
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


# --- SimulatedHost package mutators ------------------------------------------


async def test_install_simulated_package_seam_mutations():
    for family, manager in (("Debian", "apt"), ("RedHat", "dnf"), ("Alpine", "apk")):
        host = SimulatedHost(name=family, linux_distribution=distro(family))
        ctx = context(host)
        commands = [command async for command in fluent_bit.install(ctx)]
        assert len(commands) == 1
        assert commands[0].manager == manager
        await send_command(host, commands[0])
        assert await FluentBitVersion.process(host) is not None
        next_ctx = context(host)
        assert [c async for c in fluent_bit.install(next_ctx)] == []
        assert not next_ctx.changed


async def test_install_simulated_pin_and_removal_converge():
    host = SimulatedHost(name="h", linux_distribution=distro("Debian"))
    ctx = context(host)
    commands = [c async for c in fluent_bit.install(ctx, version="4.2.0")]
    for command in commands:
        await send_command(host, command)
    assert await FluentBitVersion.process(host) is not None
    remove_ctx = context(host)
    remove = [c async for c in fluent_bit.install(remove_ctx, present=False)]
    for command in remove:
        await send_command(host, command)
    assert await FluentBitVersion.process(host) is None
    noop = context(host)
    assert [c async for c in fluent_bit.install(noop, present=False)] == []
    assert not noop.changed


# --- Validator shell and apply-time atomicity --------------------------------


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


# --- SimulatedHost file/service mutators -------------------------------------


async def test_pipeline_include_simulated_send_command_mutates_files():
    host = SimulatedHost(name="h")
    dest = "/etc/fluent-bit/conf.d/inputs.conf"
    ctx = context(host)
    commands = [
        c
        async for c in fluent_bit.pipeline_include(
            ctx, io.StringIO("[INPUT]\n"), dest, validate=True
        )
    ]
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[dest] == b"[INPUT]\n"
    removal = context(host)
    remove_commands = [
        c
        async for c in fluent_bit.pipeline_include(
            removal, io.StringIO(""), dest, present=False
        )
    ]
    for command in remove_commands:
        await send_command(host, command)
    assert dest not in host.remote_files


async def test_service_simulated_send_command_converges():
    host = SimulatedHost(name="h", services={"fluent-bit.service": "inactive"})
    ctx = context(host)
    commands = [c async for c in fluent_bit.service(ctx, enabled=True)]
    for command in commands:
        await send_command(host, command)
    assert host.services["fluent-bit.service"] == "active"
    assert "fluent-bit.service" in host.enabled_services
    noop = context(host)
    assert [c async for c in fluent_bit.service(noop, enabled=True)] == []
    assert not noop.changed


# --- End to end and module surface -------------------------------------------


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


async def test_operations_absorb_unknown_kwargs():
    host = SimulatedHost(
        name="h",
        linux_distribution=distro("Debian"),
        services={"fluent-bit.service": "active"},
        remote_files={"/etc/fluent-bit/conf.d/in.conf": b"[INPUT]\n"},
    )
    calls = [
        (fluent_bit.install, {"present": False}),
        (
            fluent_bit.configure,
            {"src": io.StringIO(CONFIG), "restart_on_change": False},
        ),
        (
            fluent_bit.pipeline_include,
            {
                "src": io.StringIO(""),
                "dest": "/etc/fluent-bit/conf.d/in.conf",
                "present": False,
            },
        ),
        (fluent_bit.service, {}),
    ]
    for operation, kwargs in calls:
        ctx = context(host)
        _ = [c async for c in operation(ctx, future_flag=True, **kwargs)]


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
