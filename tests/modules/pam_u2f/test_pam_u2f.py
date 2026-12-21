# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for pam-u2f facts, operations, descriptors and simulation."""

import shlex
import subprocess
from collections.abc import Generator

import pytest

from reemote import (
    FactCache,
    Host,
    OpContext,
    OperationError,
    OperationRequest,
    PamServiceU2fRule,
    PamU2fConfig,
    PamU2fFileInstallCommand,
    PamU2fFilePermissionsCommand,
    PamU2fFileUploadCommand,
    PamU2fInstallCommand,
    PamU2fInstalled,
    PamU2fMappings,
    PrivilegeUnavailableError,
    UnhashableArgumentError,
    format_log,
    format_plan,
    op,
    pam_u2f,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.drivers import command_shell
from reemote.modules.pam_u2f.pam_u2f import (
    _PamU2fFile,
    _PamU2fMetadata,
    _render_config,
    _render_mappings,
    _spool_path,
    _validate_config,
    _validate_mappings,
    _validate_rule,
)
from tests.simulated_host import SimulatedHost

CONFIG = "authfile = /etc/u2f_mappings\ncue = \nnouserok = \n"
CREDENTIAL = "key-handle,public-key,1,"
MAPPINGS = f"alice:{CREDENTIAL}\nbob:{CREDENTIAL}:{CREDENTIAL}\n"
RULE = "auth required pam_u2f.so authfile=/etc/u2f_mappings cue"
PAM_STACK = "@include common-auth\naccount required pam_unix.so\n"


class CannedShellHost(Host):
    """Answer fact shells without opening a connection."""

    def __init__(self, answers: dict[str, str]):
        super().__init__(name="canned")
        self.answers = answers
        self.shells: list[str] = []
        self.privileged_shells: list[tuple[str, dict[str, bool]]] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self.answers.get(shell, "")

    async def run_shell_privileged(
        self, shell: str, *, sudo=False, su=False, doas=False
    ) -> str:
        self.privileged_shells.append((shell, {"sudo": sudo, "su": su, "doas": doas}))
        return self.answers.get(shell, "")

    async def run_shell_privileged_auto(self, shell: str) -> str:
        return await self.run_shell_privileged(shell, sudo=True)


async def materialize(host: Host, request: OperationRequest):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


def seed_file(host: SimulatedHost, path: str, content: str, mode: int) -> None:
    host.remote_files[path] = content.encode()
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root", "group": "root", "mode": mode, "size": len(content.encode())
    }


# --- Facts -------------------------------------------------------------------


async def test_installed_reads_transport_and_simulation():
    command = PamU2fInstalled.COMMAND
    assert PamU2fInstalled.parse(["/usr/lib/security/pam_u2f.so\n"]) is True
    assert PamU2fInstalled.parse([]) is False
    assert await PamU2fInstalled.process(CannedShellHost({command: "/lib/pam_u2f.so\n"}))
    host = SimulatedHost(name="h")
    assert await PamU2fInstalled.process(host) is False
    await send_command(host, PamU2fInstallCommand())
    assert await PamU2fInstalled.process(host) is True


async def test_config_parses_active_settings_and_safe_defaults():
    assert PamU2fConfig.parse([
        "  # ignored", "bad line", "origin = pam://host ", "empty=", "origin=last"
    ]) == {"origin": "last", "empty": ""}
    assert PamU2fConfig.parse([]) == {}
    command = _PamU2fFile.command("/etc/security/pam_u2f.conf")
    content = f"{_PamU2fFile.MARKER}\n{CONFIG}"
    host = CannedShellHost({command: content})
    assert await PamU2fConfig.process(host) == {
        "authfile": "/etc/u2f_mappings", "cue": "", "nouserok": ""
    }
    assert await PamU2fConfig.process(CannedShellHost({})) == {}
    simulated = SimulatedHost(name="h")
    assert await PamU2fConfig.process(simulated) == {}
    seed_file(simulated, "/etc/security/pam_u2f.conf", CONFIG, 644)
    assert (await PamU2fConfig.process(simulated))["authfile"] == "/etc/u2f_mappings"


async def test_mappings_group_complete_lines_and_ignore_malformed_rows():
    assert PamU2fMappings.parse([
        "# comment", "", "broken", ":empty-user", "empty:", *MAPPINGS.splitlines()
    ]) == {
        "alice": [f"alice:{CREDENTIAL}"],
        "bob": [f"bob:{CREDENTIAL}:{CREDENTIAL}"],
    }
    assert PamU2fMappings.parse([]) == {}
    command = _PamU2fFile.command("/etc/u2f_mappings")
    host = CannedShellHost({command: f"{_PamU2fFile.MARKER}\n{MAPPINGS}"})
    assert await PamU2fMappings.process(host) == PamU2fMappings.parse(MAPPINGS.splitlines())
    simulated = SimulatedHost(name="h")
    assert await PamU2fMappings.process(simulated) == {}
    seed_file(simulated, "/etc/u2f_mappings", MAPPINGS, 600)
    result = await PamU2fMappings.process(simulated)
    result["alice"].append("mutation")
    assert (await PamU2fMappings.process(simulated))["alice"] == [f"alice:{CREDENTIAL}"]


async def test_service_rule_requires_active_auth_module():
    assert PamServiceU2fRule.parse([
        "# auth required pam_u2f.so", "account required pam_u2f.so",
        "auth required pam_unix.so", "auth optional /lib/pam_u2f.so cue",
    ]) is True
    assert PamServiceU2fRule.parse(["# auth required pam_u2f.so"]) is False
    command = _PamU2fFile.command("/etc/pam.d/sudo")
    host = CannedShellHost({command: f"{_PamU2fFile.MARKER}\n{PAM_STACK}"})
    assert await PamServiceU2fRule.process(host) is False
    with pytest.raises(ValueError):
        await PamServiceU2fRule.process(host, "../sudo")


async def test_protected_file_privilege_and_unreadable_fallback():
    path = "/etc/security/pam_u2f.conf"
    command = _PamU2fFile.command(path)
    content = f"{_PamU2fFile.MARKER}\n{CONFIG}"
    host = CannedShellHost({command: content})
    assert await _PamU2fFile.process(host, path, sudo=True, doas=True) == CONFIG
    assert host.privileged_shells == [(command, {"sudo": True, "su": False, "doas": True})]
    assert host.shells == []

    hidden = f"{_PamU2fFile.MARKER}\n{_PamU2fFile.UNREADABLE}\n"
    fallback = CannedShellHost({command: hidden})
    assert await _PamU2fFile.process(fallback, path) is None
    assert len(fallback.privileged_shells) == 1

    unavailable = CannedShellHost({command: hidden})
    unavailable.run_shell_privileged_auto = lambda shell: (_ for _ in ()).throw(
        PrivilegeUnavailableError("canned", "sudo")
    )
    assert await _PamU2fFile.process(unavailable, path) is None

    simulated = SimulatedHost(
        name="h", connection={"username": "alice"},
        remote_files={path: CONFIG.encode()},
        file_stats={path: {"user": "root", "group": "root", "mode": 600}},
    )
    assert await _PamU2fFile.process(simulated, path) == CONFIG
    assert await _PamU2fFile.process(simulated, path, sudo=True) == CONFIG


# --- Validation and descriptors ----------------------------------------------


def test_config_validation_and_rendering():
    settings = (("origin", "pam://host"), ("authfile", "/etc/u2f_mappings"))
    assert _render_config(settings) == (
        "authfile = /etc/u2f_mappings\norigin = pam://host\n"
    )
    for invalid in (
        (("bad-key", "x"),), (("conf", "/other"),), (("cue", "x"), ("cue", "y")),
        (("origin", "line\nbreak"),), (("x" * 4096, "y"),),
    ):
        with pytest.raises(ValueError):
            _validate_config(invalid)


def test_mapping_validation_accepts_empty_options_only():
    assert _render_mappings((("bob", (CREDENTIAL,)), ("alice", (CREDENTIAL,)))) == (
        f"alice:{CREDENTIAL}\nbob:{CREDENTIAL}\n"
    )
    for invalid in (
        (("alice", ()),), (("../alice", (CREDENTIAL,)),),
        (("alice", ("missing-fields",)),), (("alice", ("a,b,c",)),),
        (("alice", ("a,b,c,d", "a,b,c",)),),
        (("alice", ("a,b,,d",)),), (("alice", (f"alice:{CREDENTIAL}",)),),
    ):
        with pytest.raises(ValueError):
            _validate_mappings(invalid)


def test_rule_mode_and_package_descriptors():
    assert "apt-get install" in PamU2fInstallCommand().shell()
    assert "libpam-u2f pamu2fcfg" in PamU2fInstallCommand().shell()
    assert "dnf install -y pam-u2f" in PamU2fInstallCommand().shell()
    # Enterprise Linux ships pam-u2f only in EPEL, which a bare host does not
    # enable, so the dnf branch installs epel-release in a first run and the
    # package in a second that reads the repository the first laid down.
    assert "dnf install -y epel-release && dnf install -y pam-u2f" in (
        PamU2fInstallCommand().shell()
    )
    assert "apk add --no-cache pam-u2f" in PamU2fInstallCommand().shell()
    upload = PamU2fFileUploadCommand(MAPPINGS, "/tmp/spool", "mappings")
    assert upload.content not in str(upload)
    assert "mappings" in str(upload)
    install = PamU2fFileInstallCommand("/tmp/spool", "/etc/u2f_mappings", 0o600)
    assert "chown root:root" in install.shell() and "chmod 0600" in install.shell()
    permissions = PamU2fFilePermissionsCommand("/etc/u2f_mappings", 0o440)
    assert "chmod 0440" in permissions.shell()
    assert command_shell(permissions, sudo=True).startswith("sudo ")
    assert command_shell(permissions, su=True).startswith("su ")
    for invalid in ("auth required pam_u2f.so\n", "account required pam_u2f.so", "auth required other.so"):
        with pytest.raises(ValueError):
            _validate_rule(invalid)


def test_elevated_compound_descriptors_self_wrap_in_sh_c():
    # Regression: PamU2fInstallCommand and the _PamU2fMetadata fact read emitted
    # a bare ``if ...; then ...; fi``. sudo/doas exec their payload directly, so
    # the transport rendered ``sudo if [ -e ... ]; then ...; fi`` and bash died
    # with "syntax error near unexpected token `then" on every real host. Both
    # must now self-wrap in ``sh -c`` like their sibling descriptors, and the
    # wrapped payload must be a parseable shell script.
    install = PamU2fInstallCommand()
    assert install.shell().startswith("sh -c ")
    assert _PamU2fMetadata.command("/etc/security/pam_u2f.conf").startswith("sh -c ")
    # The install op rides command_shell for the wire/log form; the metadata
    # fact instead goes straight to run_shell_privileged(command(path)), so its
    # own ``sh -c`` prefix is what elevates whole.
    rendered = command_shell(install, sudo=True)
    assert rendered.startswith("sudo sh -c ")
    for script in (
        shlex.split(rendered)[-1],
        shlex.split(_PamU2fMetadata.command("/etc/security/pam_u2f.conf"))[-1],
    ):
        parsed = subprocess.run(
            ["sh", "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert parsed.returncode == 0, parsed.stderr


def test_metadata_command_reads_real_file_stats(tmp_path):
    import os

    target = tmp_path / "managed.conf"
    target.write_text("data\n", encoding="utf-8")
    os.chmod(target, 0o640)

    result = subprocess.run(
        ["sh", "-c", _PamU2fMetadata.command(str(target))],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    fields = result.stdout.split()
    assert len(fields) == 3 and int(fields[0], 8) == 0o640
    assert _PamU2fMetadata.parse(result.stdout.splitlines()) == (
        0o640,
        fields[1],
        fields[2],
    )

    missing = subprocess.run(
        ["sh", "-c", _PamU2fMetadata.command(str(tmp_path / "absent"))],
        capture_output=True,
        text=True,
        check=False,
    )

    assert missing.returncode == 0 and missing.stdout == ""
    assert _PamU2fMetadata.parse([]) is None


# --- Operations --------------------------------------------------------------


async def test_install_is_idempotent_and_kwargs_are_absorbed():
    host = SimulatedHost(name="h")
    request = op(pam_u2f.install_pam_u2f, unknown_option=True)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [PamU2fInstallCommand()]
    assert "not installed" in ctx.reason
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    assert "already installed" in ctx.reason


async def test_configure_installs_deterministic_content_then_converges():
    host = SimulatedHost(name="h")
    request = op(pam_u2f.configure_pam_u2f, settings=(
        ("origin", "pam://host"), ("authfile", "/etc/u2f_mappings")
    ))
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    assert commands[0].dest == _spool_path("/etc/security/pam_u2f.conf", "config")
    assert commands[1].mode == 0o644
    for command in commands:
        await send_command(host, command)
    assert host.remote_files["/etc/security/pam_u2f.conf"].decode() == (
        "authfile = /etc/u2f_mappings\norigin = pam://host\n"
    )
    assert not host.remote_files.get(commands[0].dest)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []


async def test_configure_repairs_permissions_without_rewriting_content():
    path = "/etc/security/pam_u2f.conf"
    content = "authfile = /etc/u2f_mappings\n"
    host = SimulatedHost(name="h")
    seed_file(host, path, content, 600)
    host.file_stats[path]["user"] = "alice"
    ctx, commands = await materialize(host, op(
        pam_u2f.configure_pam_u2f, settings=(("authfile", "/etc/u2f_mappings"),)
    ))
    assert ctx.changed and commands == [PamU2fFilePermissionsCommand(path, 0o644)]
    await send_command(host, commands[0])
    assert host.remote_files[path].decode() == content
    ctx, commands = await materialize(host, op(
        pam_u2f.configure_pam_u2f, settings=(("authfile", "/etc/u2f_mappings"),)
    ))
    assert not ctx.changed and commands == []


async def test_sync_mappings_replaces_removes_and_repairs_permissions():
    path = "/etc/u2f_mappings"
    host = SimulatedHost(name="h")
    request = op(pam_u2f.sync_u2f_mappings, user_mappings=(
        ("bob", (CREDENTIAL,)), ("alice", (CREDENTIAL, CREDENTIAL))
    ), mode="0440")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[path].decode() == f"alice:{CREDENTIAL}:{CREDENTIAL}\nbob:{CREDENTIAL}\n"
    assert host.file_stats[path]["mode"] == 440
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    host.file_stats[path]["mode"] = 644
    ctx, commands = await materialize(host, request)
    assert ctx.changed and commands == [PamU2fFilePermissionsCommand(path, 0o440)]
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, op(pam_u2f.sync_u2f_mappings, user_mappings=()))
    assert ctx.changed and len(commands) == 2
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[path] == b""


async def test_operation_arguments_must_be_hashable_and_modes_restrictive():
    with pytest.raises(UnhashableArgumentError):
        op(pam_u2f.configure_pam_u2f, settings={"cue": ""})
    with pytest.raises(UnhashableArgumentError):
        op(pam_u2f.sync_u2f_mappings, user_mappings={"alice": [CREDENTIAL]})
    host = SimulatedHost(name="h")
    for mode in ("0644", "0750", "0666", "invalid"):
        with pytest.raises(ValueError):
            await materialize(host, op(pam_u2f.sync_u2f_mappings, user_mappings=(), mode=mode))


async def test_enable_service_appends_once_and_preserves_existing_rule():
    path = "/etc/pam.d/sudo"
    host = SimulatedHost(name="h")
    with pytest.raises(OperationError, match="does not exist on h"):
        await materialize(host, op(pam_u2f.enable_pam_u2f_service))
    seed_file(host, path, PAM_STACK, 644)
    request = op(pam_u2f.enable_pam_u2f_service)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    for command in commands:
        await send_command(host, command)
    assert host.remote_files[path].decode() == PAM_STACK + RULE + "\n"
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    seed_file(host, path, "auth sufficient pam_u2f.so nouserok\n", 644)
    ctx, commands = await materialize(host, op(pam_u2f.enable_pam_u2f_service, rule=RULE))
    assert not ctx.changed and commands == []
    assert host.remote_files[path].decode() == "auth sufficient pam_u2f.so nouserok\n"


async def test_operations_forward_requested_privilege_to_protected_reads():
    path = "/etc/security/pam_u2f.conf"
    file_command = _PamU2fFile.command(path)
    metadata_command = _PamU2fMetadata.command(path)
    host = CannedShellHost({
        file_command: f"{_PamU2fFile.MARKER}\n{CONFIG}",
        metadata_command: "644 root root\n",
    })
    ctx, commands = await materialize(host, op(
        pam_u2f.configure_pam_u2f,
        settings=(("authfile", "/etc/u2f_mappings"), ("cue", ""), ("nouserok", "")),
        sudo=True, doas=True,
    ))
    assert not ctx.changed and commands == []
    assert {shell for shell, _flags in host.privileged_shells} == {file_command, metadata_command}
    assert all(flags == {"sudo": True, "su": False, "doas": True} for _shell, flags in host.privileged_shells)


# --- End-to-end and exports --------------------------------------------------


def deploy_node(host: Host) -> Generator[OperationRequest]:
    yield op(pam_u2f.install_pam_u2f, name="Install pam-u2f", sudo=True)
    yield op(pam_u2f.configure_pam_u2f, name="Configure pam-u2f", settings=(
        ("authfile", "/etc/u2f_mappings"), ("cue", ""),
    ), sudo=True)
    yield op(pam_u2f.sync_u2f_mappings, name="Sync credentials", user_mappings=(
        ("alice", (CREDENTIAL,)),
    ), sudo=True)
    yield op(pam_u2f.enable_pam_u2f_service, name="Protect sudo", sudo=True)


async def test_run_prepare_apply_dry_and_second_pass_convergence():
    host = SimulatedHost(name="web1")
    seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)
    runtimes, plans = await run_prepare([host], deploy_node)
    assert all("Protect sudo" in line for line in format_plan(plans).splitlines() if "Protect sudo" in line)
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "sudo sh -c" in log and "apt-get install" in log
    assert CREDENTIAL not in log and CREDENTIAL not in format_plan(plans)
    assert host.pam_u2f_installed
    assert host.file_stats["/etc/u2f_mappings"]["mode"] == 600

    inventory = [{"host": "web1", "family": "Ubuntu", "connection": {}}]
    _plans, dry_report, _hosts = await run(
        inventory, deploy_node, host_factory=lambda entry: host, dry=True
    )
    assert dry_report is None
    _plans, report, _hosts = await run(inventory, deploy_node, host_factory=lambda entry: host)
    assert report is not None and all(not entry.changed for entry in report.log)


def test_exports_keep_operations_namespace_only():
    import reemote

    assert reemote.PamU2fInstalled is pam_u2f.PamU2fInstalled
    assert reemote.PamU2fConfig is pam_u2f.PamU2fConfig
    assert reemote.PamU2fMappings is pam_u2f.PamU2fMappings
    assert reemote.PamServiceU2fRule is pam_u2f.PamServiceU2fRule
    assert reemote.PamU2fInstallCommand is pam_u2f.PamU2fInstallCommand
    assert reemote.pam_u2f is pam_u2f
    assert pam_u2f.install_pam_u2f is pam_u2f.pam_u2f.install_pam_u2f
    assert not hasattr(reemote, "install_pam_u2f")
    assert "pam_u2f" in reemote.__all__
