# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""SimulatedHost seam, ``send_command`` and real-shell tests for Caddy.

Fact command/output parsing and operation command/reason/exception branches live
in the YAML fixture corpus under ``tests/fixtures/modules/caddy/``. Kept here are
the behaviours the fixture harness does not model: SimulatedHost seams and
copy-on-read, ``send_command`` state mutators, missing-executable exit 127 and
unknown ``**kwargs`` absorption, subprocess-executed validate/install shell
safety and atomicity, ``run_prepare``/``run_apply`` convergence and request
hashability.
"""

import shlex
import subprocess
from types import SimpleNamespace

import pytest

from reemote import (
    CaddyConfig,
    CaddyConfigValidation,
    CaddyServiceEnabled,
    CaddyServiceState,
    CaddyVersion,
    caddy,
)
from reemote.core import FactCache, OpContext, OperationRequest, op
from reemote.drivers import command_shell, run_apply, run_prepare, send_command
from reemote.hosts import CommandError, CommandNotFoundError, Host
from reemote.modules.apt.apt import AptPackageUpgrade
from reemote.modules.caddy.caddy import (
    CaddyConfigInstallCommand,
    CaddyConfigValidateCommand,
    CaddyPackageCommand,
    CaddyUpdateCommand,
    _spool_path,
)
from reemote.modules.dnf.dnf import DnfPackageUpgrade
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    def __init__(self, stdout="", stderr="", exit_status=0):
        super().__init__(name="canned")
        self.result = SimpleNamespace(
            stdout=stdout, stderr=stderr, exit_status=exit_status
        )
        self.shells = []

    async def run_shell(self, shell):
        self.shells.append(shell)
        return self.result.stdout

    async def run_shell_result(self, shell):
        self.shells.append(shell)
        return self.result


async def materialize(host, operation, **options):
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in operation(ctx, **options)]
    return ctx, commands


def distro(family: str, name: str | None = None) -> dict:
    """A ``LinuxDistribution`` seam dict; caddy.packages dispatches on family."""
    return {
        "name": name or family,
        "family": family,
        "major": 1,
        "minor": 0,
        "release_meta": {},
    }


def deploy_caddy(host):
    yield op(caddy.packages, update=True)
    yield op(caddy.config, content=":80 {\n\trespond \"ok\"\n}\n", reload=True)
    yield op(caddy.service)


async def test_fact_seams_and_validation_copy():
    host = SimulatedHost(name="h", caddy_version="v2.9.1 custom")
    assert await CaddyVersion.process(host) == "v2.9.1"
    assert await CaddyVersion.process(SimulatedHost(name="missing")) is None
    assert await CaddyConfig.process(host) is None
    host.remote_files["/etc/caddy/Caddyfile"] = b":80\n"
    assert await CaddyConfig.process(host) == ":80\n"
    host.caddy_config_validations["/etc/caddy/Caddyfile"] = {
        "valid": False,
        "warnings": ["warning: deprecated"],
        "errors": ["bad config"],
    }
    result = await CaddyConfigValidation.process(host)
    result["warnings"].append("mutated")
    assert host.caddy_config_validations["/etc/caddy/Caddyfile"]["warnings"] == [
        "warning: deprecated"
    ]


async def test_validation_missing_executable_raises():
    host = CannedShellHost(exit_status=127)
    with pytest.raises(CommandNotFoundError):
        await CaddyConfigValidation.process(host, "/etc/caddy/Caddyfile")
    assert host.shells == [
        "caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile"
    ]


async def test_service_facts_share_systemd_seams():
    host = SimulatedHost(
        name="h", services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )
    assert await CaddyServiceState.process(host) == "active"
    assert await CaddyServiceEnabled.process(host) is True
    assert await CaddyServiceState.process(host, "caddy") == "active"


async def test_packages_install_upgrade_and_remove():
    host = SimulatedHost(name="h", linux_distribution=distro("Debian"))
    ctx, commands = await materialize(host, caddy.packages, update=True)
    assert ctx.changed
    assert [type(cmd).__name__ for cmd in commands] == [
        "CaddyUpdateCommand", "CaddyPackageCommand"
    ]
    for command in commands:
        await send_command(host, command)
    assert "caddy" in host.apt_packages
    ctx, commands = await materialize(host, caddy.packages)
    assert not ctx.changed and commands == []
    host.apt_upgradable.append(
        AptPackageUpgrade(name="caddy", installed="2.9", candidate="2.10")
    )
    ctx, commands = await materialize(host, caddy.packages, latest=True)
    assert ctx.changed and commands == [CaddyPackageCommand()]
    await send_command(host, commands[0])
    assert host.apt_upgradable == []
    ctx, commands = await materialize(host, caddy.packages, present=False)
    assert commands == [CaddyPackageCommand(present=False)]
    await send_command(host, commands[0])
    assert "caddy" not in host.apt_packages


async def test_packages_quoting_and_command_shell():
    command = CaddyPackageCommand()
    assert command.shell() == "DEBIAN_FRONTEND=noninteractive apt-get -y install caddy"
    assert command_shell(command, sudo=True) == "sudo " + command.shell()
    assert CaddyPackageCommand(manager="dnf").shell() == "dnf -y install caddy"
    assert (
        CaddyPackageCommand(manager="dnf", present=False).shell()
        == "dnf -y remove caddy"
    )
    assert CaddyUpdateCommand(manager="dnf").shell() == "dnf -y makecache"
    assert CaddyUpdateCommand().shell() == "apt-get update"


async def test_packages_dispatches_to_dnf_on_redhat():
    host = SimulatedHost(name="h", linux_distribution=distro("RedHat"))
    ctx, commands = await materialize(host, caddy.packages, update=True)
    assert ctx.changed and "dnf indexes will be refreshed" in ctx.reason
    assert [type(cmd).__name__ for cmd in commands] == [
        "CaddyUpdateCommand", "CaddyPackageCommand"
    ]
    assert commands[0] == CaddyUpdateCommand(manager="dnf")
    assert commands[1] == CaddyPackageCommand(manager="dnf")
    for command in commands:
        await send_command(host, command)
    assert "caddy" in host.packages
    assert host.apt_packages == {}  # the dnf path never touches apt state
    ctx, commands = await materialize(host, caddy.packages)
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, caddy.packages, present=False)
    assert commands == [CaddyPackageCommand(manager="dnf", present=False)]
    await send_command(host, commands[0])
    assert "caddy" not in host.packages


async def test_packages_latest_uses_dnf_upgradable():
    host = SimulatedHost(
        name="h",
        linux_distribution=distro("RedHat"),
        packages={"caddy": ["2.9"]},
        dnf_upgradable=[
            DnfPackageUpgrade(name="caddy", installed="2.9", candidate="2.10")
        ],
    )
    ctx, commands = await materialize(host, caddy.packages, latest=True)
    assert ctx.changed and commands == [CaddyPackageCommand(manager="dnf")]
    await send_command(host, commands[0])
    assert host.dnf_upgradable == []
    assert host.packages["caddy"] == ["2.10"]
    ctx, commands = await materialize(host, caddy.packages, latest=True)
    assert not ctx.changed and commands == []


async def test_config_stages_validates_installs_and_reloads():
    host = SimulatedHost(name="h")
    content = "example.com {\n\treverse_proxy localhost:8080\n}\n"
    ctx, commands = await materialize(host, caddy.config, content=content, reload=True)
    assert ctx.changed and "content differs" in ctx.reason
    assert [type(cmd).__name__ for cmd in commands] == [
        "CaddyConfigUploadCommand",
        "CaddyConfigValidateCommand",
        "CaddyConfigInstallCommand",
        "CaddyServiceCommand",
    ]
    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/etc/caddy/Caddyfile"] == content.encode()
    stats = host.file_stats["/etc/caddy/Caddyfile"]
    assert stats["user"] == "root" and stats["group"] == "caddy"
    assert stats["mode"] == 644
    assert host.services["caddy.service"] == "active"
    assert _spool_path("/etc/caddy/Caddyfile") not in host.remote_files
    ctx, commands = await materialize(host, caddy.config, content=content)
    assert not ctx.changed and commands == []


async def test_config_validates_spooled_bytes_before_install():
    host = SimulatedHost(name="h")
    host.remote_files["/etc/caddy/Caddyfile"] = b"old\n"
    host.fail_validate.add(_spool_path("/etc/caddy/Caddyfile"))
    _ctx, commands = await materialize(host, caddy.config, content="new\n")
    assert commands[1] == CaddyConfigValidateCommand(
        spool=_spool_path("/etc/caddy/Caddyfile"), dest="/etc/caddy/Caddyfile"
    )
    await send_command(host, commands[0])
    with pytest.raises(CommandError):
        await send_command(host, commands[1])
    assert host.remote_files["/etc/caddy/Caddyfile"] == b"old\n"
    assert _spool_path("/etc/caddy/Caddyfile") not in host.remote_files


def test_staged_validation_failure_cleans_spool_and_preserves_status(
    tmp_path, monkeypatch
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    caddy = bin_dir / "caddy"
    caddy.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    caddy.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "content"
    spool.write_text("invalid\n", encoding="utf-8")
    command = CaddyConfigValidateCommand(spool=str(spool), dest="/etc/caddy/Caddyfile")

    result = subprocess.run(
        ["sh", "-c", command.shell()], capture_output=True, text=True, check=False
    )

    assert result.returncode == 7
    assert not spool_dir.exists()


def test_staged_validation_success_preserves_spool_for_install(tmp_path, monkeypatch):
    # Regression: a *passing* validation used to ``rm -rf`` the spool too, so the
    # install command run next in the same deploy found no staged content and
    # died with "cp: cannot stat ... No such file or directory" on real hosts
    # (invisible to the SimulatedHost seam, which never executes the shell).
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    caddy = bin_dir / "caddy"
    caddy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    caddy.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "content"
    spool.write_text("new\n", encoding="utf-8")
    dest_dir = tmp_path / "etc"
    dest_dir.mkdir()
    dest = dest_dir / "Caddyfile"
    dest.write_text("old\n", encoding="utf-8")

    validate = subprocess.run(
        ["sh", "-c", CaddyConfigValidateCommand(spool=str(spool), dest=str(dest)).shell()],
        capture_output=True,
        text=True,
        check=False,
    )

    assert validate.returncode == 0, validate.stderr
    assert spool_dir.exists() and spool.read_text(encoding="utf-8") == "new\n"

    # Chaining straight into the install command (the real deploy order) now
    # succeeds: the spool survives validation and lands at the destination.
    install = subprocess.run(
        ["sh", "-c", CaddyConfigInstallCommand(spool=str(spool), dest=str(dest), mode=644).shell()],
        capture_output=True,
        text=True,
        check=False,
    )

    assert install.returncode == 0, install.stderr
    assert dest.read_text(encoding="utf-8") == "new\n"
    assert not spool_dir.exists()


def test_staged_validation_shell_only_removes_spool_on_failure():
    # Structural guard for the same fix: the rendered shell must gate the
    # ``rm -rf`` behind a non-zero status test rather than remove unconditionally.
    shell = CaddyConfigValidateCommand(
        spool="/tmp/reemote-caddy-x/content", dest="/etc/caddy/Caddyfile"
    ).shell()
    inner = shlex.split(shell)[2]
    assert inner.endswith('exit "$status"')
    assert '[ "$status" -eq 0 ] || rm -rf' in inner
    parsed = subprocess.run(
        ["sh", "-n", "-c", inner], capture_output=True, text=True, check=False
    )
    assert parsed.returncode == 0, parsed.stderr


async def test_staged_commands_reject_missing_spool():
    host = SimulatedHost(name="h")
    spool = _spool_path("/etc/caddy/Caddyfile")
    commands = [
        CaddyConfigValidateCommand(spool=spool, dest="/etc/caddy/Caddyfile"),
        CaddyConfigInstallCommand(
            spool=spool, dest="/etc/caddy/Caddyfile", mode=644
        ),
    ]
    for command in commands:
        with pytest.raises(CommandError, match="staged configuration missing"):
            await send_command(host, command)


def test_config_install_is_atomic_and_cleans_spool_on_failure(tmp_path):
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "content"
    spool.write_text("new\n", encoding="utf-8")
    dest_dir = tmp_path / "etc"
    dest_dir.mkdir()
    dest = dest_dir / "Caddyfile"
    dest.write_text("old\n", encoding="utf-8")
    command = CaddyConfigInstallCommand(spool=str(spool), dest=str(dest), mode=644)

    result = subprocess.run(
        ["sh", "-c", command.shell()], capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert dest.read_text(encoding="utf-8") == "new\n"
    assert dest.stat().st_mode & 0o777 == 0o644
    assert not spool_dir.exists()
    assert list(dest_dir.iterdir()) == [dest]

    result = subprocess.run(
        ["sh", "-c", command.shell()], capture_output=True, text=True, check=False
    )

    assert result.returncode != 0
    assert dest.read_text(encoding="utf-8") == "new\n"
    assert list(dest_dir.iterdir()) == [dest]


async def test_config_metadata_change_and_remove():
    path = "/etc/caddy/Caddyfile"
    host = SimulatedHost(
        name="h", remote_files={path: b"same\n"},
        file_stats={path: {"user": "root", "group": "root", "mode": 600}},
    )
    ctx, commands = await materialize(host, caddy.config, content="same\n", validate=False)
    assert ctx.changed and len(commands) == 2
    for command in commands:
        await send_command(host, command)
    assert host.file_stats[path]["mode"] == 644
    assert host.file_stats[path]["group"] == "caddy"
    ctx, commands = await materialize(host, caddy.config, present=False)
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    assert await CaddyConfig.process(host) is None


async def test_service_send_command_converges_running_and_enabled():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, caddy.service)
    assert ctx.changed
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, caddy.service)
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, caddy.service, running=False, enabled=False)
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, caddy.service, running=False, enabled=False)
    assert not ctx.changed and commands == []


async def test_operations_absorb_unknown_kwargs():
    host = SimulatedHost(
        name="h",
        linux_distribution=distro("Debian"),
        services={"caddy.service": "active"},
        enabled_services={"caddy.service"},
    )
    for operation in (caddy.packages, caddy.config, caddy.validate, caddy.service):
        ctx, _commands = await materialize(host, operation, future_flag=True)
        assert isinstance(ctx, OpContext)


async def test_run_prepare_and_apply_converges():
    host = SimulatedHost(name="h", linux_distribution=distro("Debian"))
    runtimes, plans = await run_prepare([host], deploy_caddy)
    assert len(plans["h"]) == 3
    report = await run_apply(runtimes, plans=plans)
    assert all(entry.changed for entry in report.log)
    runtimes, plans = await run_prepare([host], deploy_caddy)
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed  # update is intentionally non-idempotent
    assert not report.log[1].changed
    assert not report.log[2].changed
    assert host.services["caddy.service"] == "active"


def test_deploy_requests_are_hashable():
    requests = list(deploy_caddy(SimulatedHost(name="h")))
    assert len(requests) == 3
    assert all(isinstance(request, OperationRequest) for request in requests)
