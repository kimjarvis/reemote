# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline fact, operation, descriptor and simulated-transport tests for step_ca."""

import json
import shlex
from collections.abc import Generator
from types import SimpleNamespace

import pytest

import reemote
from reemote import (
    CommandError,
    FactCache,
    Host,
    OpContext,
    OperationError,
    OperationRequest,
    PrivilegeUnavailableError,
    format_log,
    format_plan,
    op,
    run,
    step_ca,
)
from reemote.drivers import command_shell, gather_fact, send_command
from reemote.modules.step_ca.step_ca import (
    StepCaCertInfo,
    StepCaCertMetadata,
    StepCaConfig,
    StepCaInitCommand,
    StepCaInitialized,
    StepCaVersion,
    StepCliVersion,
    StepDirectoryCommand,
    StepGroupAddCommand,
    StepInstallBinariesCommand,
    StepPasswordModeCommand,
    StepProvisionerAddCommand,
    StepServiceCommand,
    StepUnitInstallCommand,
    StepUserAddCommand,
    StepUserModifyCommand,
    _unit_content,
)
from tests.simulated_host import SimulatedHost

CLI_SHA256 = "a" * 64
CA_SHA256 = "b" * 64


class CannedShellHost(Host):
    """Answer exact shell fixtures without opening a transport."""

    def __init__(self, outputs=None, *, result=None):
        super().__init__(name="canned")
        self.outputs = outputs or {}
        self.result = result
        self.shells = []
        self.privileged_shells = []

    async def run_shell(self, shell):
        self.shells.append(shell)
        if shell not in self.outputs:
            raise AssertionError(f"unexpected shell: {shell}")
        return self.outputs[shell]

    async def run_shell_result(self, shell):
        self.shells.append(shell)
        if self.result is not None:
            return self.result
        return SimpleNamespace(exit_status=0, stdout=self.outputs[shell], stderr="")

    async def run_shell_privileged(self, shell, **kwargs):
        self.privileged_shells.append((shell, kwargs))
        return self.outputs[shell]

    async def run_shell_privileged_auto(self, shell):
        self.privileged_shells.append((shell, {}))
        return self.outputs[shell]


def elevated(shell: str) -> str:
    """How a protected read is handed to the escalation tool.

    ``sudo``/``doas``/``su`` exec their argument directly, so the fact's
    ``if``/``case`` compound only survives elevation as one ``sh -c`` simple
    command (issue #125, finding 13): unwrapped, the tool itself is parsed as the
    shell keyword's prefix and the read dies with a syntax error.
    """
    return f"sh -c {shlex.quote(shell)}"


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


def install_kwargs():
    return {
        "version": "0.28.2",
        "cli_source_url": "https://example.test/step_{version}.tar.gz",
        "cli_sha256": CLI_SHA256,
        "ca_source_url": "https://example.test/ca_{version}.tar.gz",
        "ca_sha256": CA_SHA256,
    }


# --- Facts -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fact", "output", "expected"),
    [
        (StepCaVersion, "Smallstep CA/0.28.2 (linux/amd64)\n", "0.28.2"),
        (StepCliVersion, "Smallstep CLI/0.28.2 (linux/amd64)\n", "0.28.2"),
        (StepCliVersion, "step version 0.28.2\n", "0.28.2"),
        (StepCaVersion, "", None),
        (StepCliVersion, "unrelated output", None),
    ],
)
def test_version_parsers(fact, output, expected):
    assert fact.parse(output.splitlines()) == expected


async def test_version_real_transport_and_simulated_seams():
    host = CannedShellHost({StepCaVersion.COMMAND: "Smallstep CA/0.28.2\n"})
    assert await StepCaVersion.process(host) == "0.28.2"
    simulated = SimulatedHost(
        name="node", step_versions={"step": "0.28.2", "step-ca": None}
    )
    assert await StepCliVersion.process(simulated) == "0.28.2"
    assert await StepCaVersion.process(simulated) is None


def test_initialized_and_config_parsers():
    assert StepCaInitialized.parse(["yes"]) is True
    assert StepCaInitialized.parse(["no"]) is False
    assert StepCaInitialized.parse([]) is False
    assert StepCaConfig.parse(
        ['{"address": ":443", "dnsNames": ["ca.example.com"]}']
    ) == {"address": ":443", "dnsNames": ["ca.example.com"]}
    assert StepCaConfig.parse([]) is None
    with pytest.raises(TypeError, match="JSON object"):
        StepCaConfig.parse(["[]"])


async def test_config_real_transport_quotes_path_and_retries_permission_denial():
    path = "/etc/step ca/ca.json"
    shell = StepCaConfig.command(path)
    host = CannedShellHost(
        {shell: '{"address": ":443"}', elevated(shell): '{"address": ":443"}'},
        result=SimpleNamespace(exit_status=1, stdout="", stderr="Permission denied"),
    )
    # The denied first read is answered by the canned result; elevation succeeds,
    # and the compound arrives wrapped so the escalation tool runs all of it.
    assert await StepCaConfig.process(host, path) == {"address": ":443"}
    assert host.shells == [shell]
    assert host.privileged_shells == [(elevated(shell), {})]
    assert shlex.split(elevated(shell))[:2] == ["sh", "-c"]


async def test_config_unreadable_without_elevation_is_command_error():
    class NoElevationHost(CannedShellHost):
        async def run_shell_privileged_auto(self, shell):
            raise PrivilegeUnavailableError("unavailable", tried=("sudo",))

    host = NoElevationHost()
    host.result = SimpleNamespace(exit_status=1, stdout="", stderr="Permission denied")
    with pytest.raises(CommandError):
        await StepCaConfig.process(host)


async def test_initialized_only_checks_existence_and_config_seam_copies():
    simulated = SimulatedHost(name="node")
    path = "/etc/step-ca/config/ca.json"
    assert await StepCaInitialized.process(simulated) is False
    simulated.remote_files[path] = b'{"address": ":443"}'
    assert await StepCaInitialized.process(simulated) is True
    config = await StepCaConfig.process(simulated)
    config["address"] = ":9000"
    assert (await StepCaConfig.process(simulated))["address"] == ":443"
    canned = CannedShellHost({StepCaInitialized.command(): "yes"})
    assert await StepCaInitialized.process(canned) is True


async def test_initialized_retries_protected_existence_probe():
    shell = StepCaInitialized.command()
    host = CannedShellHost(
        {shell: "yes", elevated(shell): "yes"},
        result=SimpleNamespace(exit_status=1, stdout="", stderr="Permission denied"),
    )
    assert await StepCaInitialized.process(host) is True
    assert host.privileged_shells == [(elevated(shell), {})]
    assert host.shells == [shell]


async def test_initialized_absence_is_not_permission_denial():
    host = CannedShellHost({StepCaInitialized.command(): "no"})
    assert await StepCaInitialized.process(host) is False


def test_certificate_parser_uses_smallstep_json_and_fallbacks():
    payload = {
        "subject_dn": "CN=Example Root CA",
        "issuer_dn": "CN=Example Root CA",
        "validity": {"start": "2026-01-01T00:00:00Z", "end": "2036-01-01T00:00:00Z"},
    }
    expected = {
        "subject": "CN=Example Root CA",
        "issuer": "CN=Example Root CA",
        "not_after": "2036-01-01T00:00:00Z",
    }
    assert StepCaCertInfo.parse([json.dumps(payload)]) == expected
    assert StepCaCertInfo.parse(
        [json.dumps({"subject": {"commonName": "Root"}, "notAfter": "later"})]
    ) == {"subject": '{"commonName": "Root"}', "issuer": "", "not_after": "later"}
    assert StepCaCertInfo.parse([]) is None
    with pytest.raises(TypeError, match="JSON object"):
        StepCaCertInfo.parse(["[]"])


async def test_certificate_simulated_seam_returns_copy():
    record: StepCaCertMetadata = {
        "subject": "Root",
        "issuer": "Root",
        "not_after": "2036",
    }
    host = SimulatedHost(name="node", step_certs={"/root.crt": record})
    result = await StepCaCertInfo.process(host, "/root.crt")
    result["subject"] = "Changed"
    assert host.step_certs["/root.crt"]["subject"] == "Root"
    assert await StepCaCertInfo.process(host, "/missing.crt") is None


# --- Descriptors -------------------------------------------------------------


def test_account_and_directory_descriptor_rendering_and_elevation():
    assert StepGroupAddCommand("step").shell() == "groupadd --system step"
    assert StepUserAddCommand().shell() == (
        "useradd --system --gid step --shell /usr/sbin/nologin --no-create-home step"
    )
    assert (
        StepUserModifyCommand("step", "/bin/sh").shell()
        == "usermod --shell /bin/sh step"
    )
    directory = StepDirectoryCommand("/etc/step ca", "step", "step", "750")
    assert shlex.split(directory.shell())[:2] == ["sh", "-c"]
    assert command_shell(directory, sudo=True) == f"sudo {directory.shell()}"


def test_password_and_service_descriptors_are_compound_elevated_shells():
    password = StepPasswordModeCommand("/etc/step ca/password")
    assert "chown step:step" in shlex.split(password.shell())[2]
    assert "chmod 0400" in shlex.split(password.shell())[2]
    service = StepServiceCommand("step-ca.service", True, True, True, True)
    inner = shlex.split(service.shell())[2]
    assert "systemctl daemon-reload" in inner
    assert "systemctl restart step-ca.service" in inner
    assert "systemctl start" not in inner
    stopped = StepServiceCommand("step-ca.service", False, False)
    assert "systemctl stop step-ca.service" in shlex.split(stopped.shell())[2]
    assert "systemctl disable step-ca.service" in shlex.split(stopped.shell())[2]


def test_binary_installer_verifies_two_archives_and_quotes_urls():
    kwargs = install_kwargs()
    kwargs["cli_source_url"] = "https://example.test/a b.tar.gz"
    command = StepInstallBinariesCommand(**kwargs)
    inner = shlex.split(command.shell())[2]
    assert CLI_SHA256 in inner and CA_SHA256 in inner
    assert "https://example.test/a b.tar.gz" in inner
    # The CLI binary is resolved through the ``step_<version>/bin`` wrapper the
    # release archive nests it under (with a flat-path fallback); the CA archive
    # keeps ``step-ca`` at its root.
    assert '"$tmp"/cli/*/bin/step' in inner and "${cli_step:-$tmp/cli/step}" in inner
    assert '"$tmp/ca/step-ca"' in inner


def test_initialization_and_provisioner_descriptors_quote_every_argument():
    command = StepCaInitCommand(
        "Example CA",
        ("ca.example.com", "localhost"),
        ":443",
        "admin",
        "/secret",
        "/etc/step ca/config/ca.json",
    )
    parts = shlex.split(command.shell())
    assert parts[:2] == ["sh", "-c"]
    inner = parts[2]
    args = shlex.split(inner)
    assert "--name=Example CA" in args and "--dns=ca.example.com" in args
    assert not any(arg.startswith("--ca-config") for arg in args)
    assert "export STEPPATH='/etc/step ca'" in inner
    assert "if test -e '/etc/step ca/config/ca.json'; then exit 0; fi" in inner
    assert "chown -R step:step '/etc/step ca'" in inner
    # The elevated shell names the CLI by path rather than hunting for it: sudo's
    # ``secure_path`` on Enterprise Linux carries no ``/usr/local/bin``, the
    # directory ``install_binaries`` installs into (issue #125, finding 13).
    assert "/usr/local/bin/step ca init" in inner
    custom = StepCaInitCommand(
        "CA",
        ("localhost",),
        ":443",
        "admin",
        "/secret",
        "/etc/step-ca/config/ca.json",
        step_bin="/usr/bin/step",
    )
    assert "/usr/bin/step ca init" in shlex.split(custom.shell())[2]
    provisioner = StepProvisionerAddCommand(
        "acme",
        "ACME",
        "/config",
        "https://ca.example.com",
        domains=("example.com",),
        challenge="http-01",
        admins=("alice@example.com",),
    )
    args = shlex.split(provisioner.shell())
    assert args[0] == "/usr/local/bin/step"
    assert "--challenge=http-01" in args
    assert "--domain=example.com" in args
    assert "--admin=alice@example.com" in args
    assert not any("client-secret" in arg for arg in args)


def test_unit_content_escapes_systemd_arguments_and_custom_paths():
    content = _unit_content(
        "step",
        "/opt/step-ca",
        "/etc/ca config/ca.json",
        "/secret/password",
        "/var/lib/custom",
        "/etc/custom certs",
        True,
    )
    assert (
        'ExecStart="/opt/step-ca" "/etc/ca config/ca.json" "--password-file" "/secret/password"'
        in content
    )
    assert 'ReadWritePaths="/var/lib/custom" "/etc/custom certs"' in content
    assert 'Environment="STEPPATH=/etc/ca config"' in content
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in content
    assert "ProtectSystem=strict" in content
    escaped = _unit_content(
        "step", "/opt/step", "/a%$b", "/pw", "/data", "/certs", False
    )
    assert "/a%%$$b" in escaped
    assert "AmbientCapabilities" not in escaped


# --- Operations --------------------------------------------------------------


async def test_ensure_user_creates_then_reconciles_shell_and_noops():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(host, op(step_ca.ensure_user, sudo=True))
    assert ctx.changed
    assert [type(command) for command in commands] == [
        StepGroupAddCommand,
        StepUserAddCommand,
    ]
    await send_command(host, commands[0], sudo=True)
    await send_command(host, commands[1], sudo=True)
    ctx, commands = await materialize(host, op(step_ca.ensure_user, sudo=True))
    assert not ctx.changed and commands == []
    host.os_users["step"]["shell"] = "/bin/bash"
    ctx, commands = await materialize(host, op(step_ca.ensure_user, sudo=True))
    assert ctx.changed and commands == [
        StepUserModifyCommand(login_shell="/usr/sbin/nologin")
    ]


async def test_install_binaries_requires_both_versions_and_validates_inputs():
    host = SimulatedHost(
        name="node", step_versions={"step": "0.28.2", "step-ca": "0.27.0"}
    )
    ctx, commands = await materialize(
        host, op(step_ca.install_binaries, **install_kwargs())
    )
    assert ctx.changed and len(commands) == 1
    assert "0.28.2" in commands[0].cli_source_url
    host.step_versions = {"step": "0.28.2", "step-ca": "0.28.2"}
    ctx, commands = await materialize(
        host, op(step_ca.install_binaries, **install_kwargs())
    )
    assert not ctx.changed and commands == []
    for change in ({"version": "latest"}, {"cli_sha256": "bad"}, {"ca_sha256": "bad"}):
        kwargs = install_kwargs() | change
        with pytest.raises(ValueError):
            await materialize(host, op(step_ca.install_binaries, **kwargs))


async def test_ensure_directories_reconciles_owner_mode_without_creating_password():
    host = SimulatedHost(name="node")
    host.directory_stats["/etc/step-ca/db"] = {
        "user": "root",
        "group": "root",
        "mode": "755",
    }
    host.file_stats["/etc/step-ca/secrets/password.txt"] = {
        "user": "root",
        "group": "root",
        "mode": "644",
    }
    ctx, commands = await materialize(host, op(step_ca.ensure_directories, sudo=True))
    assert ctx.changed and len(commands) == 4
    assert commands[-1] == StepPasswordModeCommand("/etc/step-ca/secrets/password.txt")
    for command in commands:
        await send_command(host, command, sudo=True)
    ctx, commands = await materialize(host, op(step_ca.ensure_directories, sudo=True))
    assert not ctx.changed and commands == []
    assert "/not/created" not in host.remote_files


async def test_initialize_ca_never_overwrites_and_validates():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host, op(step_ca.initialize_ca, ca_name="Example CA", sudo=True)
    )
    assert ctx.changed and isinstance(commands[0], StepCaInitCommand)
    await send_command(host, commands[0], sudo=True)
    ctx, commands = await materialize(
        host, op(step_ca.initialize_ca, ca_name="Replacement", sudo=True)
    )
    assert not ctx.changed and commands == []
    assert (
        json.loads(host.remote_files["/etc/step-ca/config/ca.json"])["db"]["dataSource"]
        == "/etc/step-ca/db"
    )
    assert host.file_stats["/etc/step-ca/config/ca.json"]["user"] == "step"
    for kwargs in (
        {"ca_name": ""},
        {"ca_name": "CA", "dns_names": ()},
        {"ca_name": "CA", "deployment_type": "bad"},
        {"ca_name": "CA", "config_path": "relative/config/ca.json"},
        {"ca_name": "CA", "config_path": "/etc/step-ca/other.json"},
    ):
        with pytest.raises(ValueError):
            await materialize(host, op(step_ca.initialize_ca, **kwargs))


async def test_configure_service_installs_restarts_then_noops_and_can_disable():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host, op(step_ca.configure_service, bind_capability=True, sudo=True)
    )
    assert ctx.changed
    assert [type(command) for command in commands] == [
        StepUnitInstallCommand,
        StepServiceCommand,
    ]
    assert commands[1].daemon_reload and commands[1].restarted
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.services["step-ca.service"] == "active"
    assert "step-ca.service" in host.enabled_services
    ctx, commands = await materialize(
        host, op(step_ca.configure_service, bind_capability=True, sudo=True)
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host,
        op(
            step_ca.configure_service,
            bind_capability=True,
            running=False,
            enabled=False,
            sudo=True,
        ),
    )
    assert ctx.changed and commands == [
        StepServiceCommand("step-ca.service", False, False)
    ]


async def test_ensure_provisioner_adds_only_missing_and_rejects_type_collision():
    host = SimulatedHost(
        name="node",
        remote_files={
            "/etc/step-ca/config/ca.json": json.dumps(
                {"authority": {"provisioners": [{"type": "JWK", "name": "admin"}]}}
            ).encode()
        },
    )
    ctx, commands = await materialize(
        host, op(step_ca.ensure_provisioner, provisioner_name="acme", sudo=True)
    )
    assert ctx.changed and isinstance(commands[0], StepProvisionerAddCommand)
    await send_command(host, commands[0], sudo=True)
    ctx, commands = await materialize(
        host, op(step_ca.ensure_provisioner, provisioner_name="acme", sudo=True)
    )
    assert not ctx.changed and commands == []
    with pytest.raises(OperationError, match="different type"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="admin",
                provisioner_type="ACME",
            ),
        )
    with pytest.raises(ValueError, match="JWK"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="jwk",
                provisioner_type="JWK",
            ),
        )
    with pytest.raises(ValueError, match="password_file"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="jwk",
                provisioner_type="JWK",
                create=True,
            ),
        )
    with pytest.raises(ValueError, match="SCEP"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="scep",
                provisioner_type="SCEP",
                challenge="do-not-log",
            ),
        )
    with pytest.raises(ValueError, match="OIDC"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="oidc",
                provisioner_type="OIDC",
            ),
        )
    with pytest.raises(ValueError, match="X5C"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="x5c",
                provisioner_type="X5C",
            ),
        )
    with pytest.raises(ValueError, match="ACME"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="acme2",
                provisioner_type="ACME",
                challenge="secret",
            ),
        )
    with pytest.raises(OperationError, match="initialized"):
        await materialize(
            host,
            op(
                step_ca.ensure_provisioner,
                provisioner_name="acme",
                ca_config="/missing",
            ),
        )
    # A host-state precondition is never a ValueError: argument validation and
    # an uninitialized CA must stay distinguishable to callers.
    assert not issubclass(OperationError, ValueError)


async def test_provisioner_flags_and_unknown_kwargs():
    host = SimulatedHost(
        name="node",
        remote_files={"/etc/step-ca/config/ca.json": b'{"provisioners": []}'},
    )
    ctx, commands = await materialize(
        host,
        op(
            step_ca.ensure_provisioner,
            provisioner_name="oidc",
            provisioner_type="oidc",
            client_id="client",
            configuration_endpoint="https://id.example.com",
            admins=("alice@example.com",),
            ignored=True,
        ),
    )
    assert ctx.changed
    args = shlex.split(commands[0].shell())
    assert "--type=OIDC" in args
    assert "--client-id=client" in args
    assert "--admin=alice@example.com" in args

    ctx, commands = await materialize(
        host,
        op(
            step_ca.ensure_provisioner,
            provisioner_name="jwk",
            provisioner_type="JWK",
            create=True,
            password_file="/secret/jwk-password",
        ),
    )
    assert "--password-file=/secret/jwk-password" in shlex.split(commands[0].shell())
    assert "--root=/etc/step-ca/certs/root_ca.crt" in shlex.split(commands[0].shell())


# --- Simulation and end-to-end -------------------------------------------------


async def test_simulated_mutators_converge():
    host = SimulatedHost(name="node")
    commands = [
        StepGroupAddCommand(),
        StepUserAddCommand(),
        StepDirectoryCommand("/etc/step-ca/config", "step", "step", "750"),
        StepInstallBinariesCommand(**install_kwargs()),
        StepCaInitCommand(
            "CA", ("localhost",), ":443", "admin", "/pw", "/etc/step-ca/config/ca.json"
        ),
    ]
    for command in commands:
        await send_command(host, command, sudo=True)
    assert await gather_fact([host], StepCaInitialized) == {"node": True}
    assert await gather_fact([host], StepCaVersion) == {"node": "0.28.2"}
    assert (
        host.os_groups == ["step"]
        and host.os_users["step"]["shell"] == "/usr/sbin/nologin"
    )


async def test_end_to_end_dry_run_apply_and_repeat_noop():
    host = SimulatedHost(name="node")

    def deploy(_host: Host) -> Generator[OperationRequest]:
        yield op(step_ca.ensure_user, name="Account", sudo=True)
        yield op(step_ca.ensure_directories, name="Directories", sudo=True)
        yield op(
            step_ca.initialize_ca, ca_name="Example CA", name="Initialize", sudo=True
        )

    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(
        inventory, deploy, host_factory=lambda entry: host, dry=True
    )
    assert all(item.changed for item in plans["node"])
    assert report is None
    assert host.remote_files == {}
    assert "CA will be initialized" in format_plan(plans)
    _, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert await StepCaInitialized.process(host)
    assert "$ sudo " in format_log(report, show_commands=True)

    def configure(_host: Host) -> Generator[OperationRequest]:
        yield op(step_ca.configure_service, name="Service", sudo=True)
        yield op(
            step_ca.ensure_provisioner, provisioner_name="acme", name="ACME", sudo=True
        )

    _, report, _ = await run(inventory, configure, host_factory=lambda entry: host)
    assert report is not None
    assert host.services["step-ca.service"] == "active"
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert all(not item.changed for item in plans["node"])
    assert len(host.remote_files) == 2


async def test_public_exports_are_complete():
    for name in step_ca.step_ca.__all__:
        assert hasattr(step_ca, name)
    for name in (
        "StepCaCertInfo",
        "StepCaCertMetadata",
        "StepCaConfig",
        "StepCaInitialized",
        "StepCaVersion",
        "StepCliVersion",
        "StepCaInitCommand",
        "StepDirectoryCommand",
        "StepGroupAddCommand",
        "StepInstallBinariesCommand",
        "StepPasswordModeCommand",
        "StepProvisionerAddCommand",
        "StepServiceCommand",
        "StepUnitInstallCommand",
        "StepUserAddCommand",
        "StepUserModifyCommand",
        "step_ca",
    ):
        assert name in reemote.__all__ and hasattr(reemote, name)
    assert "ensure_user" not in reemote.__all__
