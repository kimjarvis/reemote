# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""CrowdSec transport-edge, descriptor, simulation and export tests.

Fact parsing, command shells, operation planning/no-op/reason contracts and
op-body validation live in the native YAML fixture leaves under
``tests/fixtures/modules/crowdsec/`` (all 7 public facts and 7 public ops).
"""

import io
import shlex
from types import SimpleNamespace

import pytest

import reemote
from reemote import crowdsec
from reemote.core import FactCache, OpContext, op
from reemote.drivers import command_shell, format_log, format_plan, run, send_command
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules.crowdsec.crowdsec import (
    CrowdSecAcquisConfigFile,
    CrowdSecAcquisInstallCommand,
    CrowdSecAcquisUploadCommand,
    CrowdSecBouncerCommand,
    CrowdSecBouncers,
    CrowdSecCollectionCommand,
    CrowdSecHubCommand,
    CrowdSecMachineAddCommand,
    CrowdSecMachinePasswordCommand,
    CrowdSecMachines,
    CrowdSecVersion,
    _content,
    _KeyUploadCommand,
)
from tests.simulated_host import SimulatedHost


class FakeShellHost(Host):
    """Host returning a fixed transport result for both plain and sudo shells."""

    def __init__(self, stdout: str = "", exit_status: int = 0, stderr: str = ""):
        super().__init__(name="fake-shell")
        self.stdout = stdout
        self.exit_status = exit_status
        self.stderr = stderr
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.shells.append(shell)
        return SimpleNamespace(
            stdout=self.stdout, stderr=self.stderr, exit_status=self.exit_status
        )


class RecordingUploadHost(Host):
    """Host recording real TransferCommand.transfer() shell and scp calls."""

    def __init__(self):
        super().__init__(name="recording-upload")
        self.shells: list[str] = []
        self.uploads: list[tuple[bytes, str]] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return ""

    async def upload_file(self, src, remote: str) -> None:
        self.uploads.append((src.read(), remote))


async def materialize(host, request):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="prepare"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, *request.args, **request.kwargs)]
    return ctx, commands


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
@pytest.mark.parametrize("fact_cls", [CrowdSecBouncers, CrowdSecAcquisConfigFile])
async def test_privileged_facts_exit_127_raises_command_not_found(fact_cls, flag):
    host = FakeShellHost("", exit_status=127, stderr="sh: cscli: not found")
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host, **{flag: True})
    assert len(host.shells) == 1
    if flag == "sudo":
        assert host.shells[0].startswith("sudo ")
    elif flag == "su":
        assert host.shells[0].startswith("su -c ")
    else:
        assert host.shells[0].startswith("doas -n ")


@pytest.mark.parametrize("fact_cls", [CrowdSecBouncers, CrowdSecAcquisConfigFile])
async def test_unprivileged_fact_exit_127_raises_command_not_found(fact_cls):
    host = FakeShellHost("", exit_status=127, stderr="sh: cscli: not found")
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host)
    assert len(host.shells) == 1


async def test_simulated_facts_are_copied_and_identity_aware():
    host = SimulatedHost(
        name="h",
        crowdsec_version="1.6.4",
        crowdsec_decisions=[{"value": "192.0.2.1"}],
        crowdsec_collections={"a": {"name": "a"}},
        crowdsec_bouncers={"b": {"name": "b"}},
        crowdsec_machines={"m": {"machineId": "m"}},
        crowdsec_hub_status={"parsers": [{"name": "p", "status": "current"}]},
        elevated_crowdsec_version="1.7.0",
    )
    assert await CrowdSecVersion.process(host) == "1.6.4"
    assert await CrowdSecVersion.process(host, sudo=True) == "1.7.0"
    decisions = await crowdsec.CrowdSecDecisions.process(host)
    collections = await crowdsec.CrowdSecCollections.process(host)
    decisions[0]["value"] = "changed"
    collections["a"]["name"] = "changed"
    assert host.crowdsec_decisions == [{"value": "192.0.2.1"}]
    assert host.crowdsec_collections == {"a": {"name": "a"}}
    assert await crowdsec.CrowdSecBouncers.process(host) == {"b": {"name": "b"}}
    assert await CrowdSecMachines.process(host) == {"m": {"machineId": "m"}}
    assert await crowdsec.CrowdSecHubStatus.process(host) == {
        "parsers": [{"name": "p", "status": "current"}]
    }
    empty = SimulatedHost(name="empty")
    assert await CrowdSecVersion.process(empty) is None
    assert await crowdsec.CrowdSecDecisions.process(empty) == []


async def test_acquis_config_seam_distinguishes_absent_empty_and_bytes():
    path = "/etc/crowdsec/acquis.yaml"
    simulated = SimulatedHost(name="h", remote_files={path: b"source: journalctl\n"})
    assert (
        await CrowdSecAcquisConfigFile.process(simulated, path)
        == "source: journalctl\n"
    )
    simulated.remote_files[path] = "text: body\n"
    assert await CrowdSecAcquisConfigFile.process(simulated, path) == "text: body\n"
    simulated.remote_files[path] = None
    assert await CrowdSecAcquisConfigFile.process(simulated, path) is None
    simulated.remote_files[path] = ""
    assert await CrowdSecAcquisConfigFile.process(simulated, path) == ""
    assert await CrowdSecAcquisConfigFile.process(simulated, "/other/path") is None


def test_bouncer_command_shell_requires_key_path():
    with pytest.raises(
        ValueError, match="api_key_path is required when adding a bouncer"
    ):
        CrowdSecBouncerCommand("add", "firewall").shell()


def test_secret_descriptors_hide_secrets_in_repr_and_logs():
    machine_upload = CrowdSecMachinePasswordCommand(
        "top secret", "/tmp/pw spool/password"
    )
    assert "top secret" not in repr(machine_upload)
    assert "top secret" not in str(machine_upload)
    assert "top secret" not in command_shell(machine_upload, sudo=True)

    key_upload = _KeyUploadCommand("very secret", "/tmp/key spool/bouncer-key")
    assert "very secret" not in repr(key_upload)
    assert "very secret" not in str(key_upload)
    assert "very secret" not in command_shell(key_upload, sudo=True)

    bouncer_add = CrowdSecBouncerCommand(
        "add", "my bouncer", "/tmp/key spool/bouncer-key"
    )
    bouncer_inner = shlex.split(bouncer_add.shell())[2]
    assert "very secret" not in bouncer_inner
    assert '--key "$(cat' in bouncer_inner
    assert "rm -rf -- '/tmp/key spool'; exit $rc" in bouncer_inner

    machine_add = CrowdSecMachineAddCommand(
        "worker", "/tmp/pw spool/password", "/etc/crowdsec/local_api_credentials.yaml"
    )
    machine_inner = shlex.split(machine_add.shell())[2]
    assert "top secret" not in machine_inner
    assert "rm -rf -- '/tmp/pw spool'; exit $rc" in machine_inner


async def test_transfer_methods_prepare_private_spools_and_upload_bytes():
    host = RecordingUploadHost()
    await CrowdSecMachinePasswordCommand("pw", "/tmp/pw spool/password").transfer(host)
    await _KeyUploadCommand("api-key", "/tmp/keys/bouncer-key").transfer(host)
    await CrowdSecAcquisUploadCommand(
        "body\n", "/tmp/acq spool/acquis-config"
    ).transfer(host)

    assert host.uploads == [
        (b"pw", "/tmp/pw spool/password"),
        (b"api-key", "/tmp/keys/bouncer-key"),
        (b"body\n", "/tmp/acq spool/acquis-config"),
    ]
    assert host.shells == [
        (
            "mkdir -p '/tmp/pw spool' && chmod 0700 '/tmp/pw spool' && "
            "touch '/tmp/pw spool/password' && chmod 0600 '/tmp/pw spool/password'"
        ),
        "chmod 0600 '/tmp/pw spool/password'",
        (
            "mkdir -p /tmp/keys && chmod 0700 /tmp/keys && "
            "touch /tmp/keys/bouncer-key && chmod 0600 /tmp/keys/bouncer-key"
        ),
        "chmod 0600 /tmp/keys/bouncer-key",
        "mkdir -p '/tmp/acq spool'",
    ]


def test_content_stream_validation_edges():
    class ReadOnlyStream:
        def read(self):
            return "x"

    class BadReadStream:
        def __init__(self):
            self.seeks: list[int] = []

        def seek(self, pos: int):
            self.seeks.append(pos)

        def read(self):
            return 123

    with pytest.raises(TypeError, match="content must be a seekable IO-like object"):
        _content(ReadOnlyStream())
    bad = BadReadStream()
    with pytest.raises(TypeError, match="content must decode to text"):
        _content(bad)
    assert bad.seeks == [0, 0]
    with pytest.raises(UnicodeDecodeError):
        _content(io.BytesIO(b"\xff"))

    text_stream = io.StringIO("hello")
    text_stream.read(2)
    assert _content(text_stream) == "hello"
    assert text_stream.tell() == 0
    bytes_stream = io.BytesIO(b"hello")
    bytes_stream.read(3)
    assert _content(bytes_stream) == "hello"
    assert bytes_stream.tell() == 0


async def test_simulated_decision_apply_and_typed_delete():
    host = SimulatedHost(name="h")
    request = op(crowdsec.decision, ip="192.0.2.1", reason="manual block")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []

    host.crowdsec_decisions.append(
        {"value": "192.0.2.1", "scope": "Ip", "type": "captcha"}
    )
    ctx, commands = await materialize(
        host, op(crowdsec.decision, ip="192.0.2.1", present=False)
    )
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    assert await crowdsec.CrowdSecDecisions.process(host) == [
        {"value": "192.0.2.1", "scope": "Ip", "type": "captcha"}
    ]


async def test_simulated_bouncer_apply_and_key_cleanup():
    host = SimulatedHost(name="h")
    request = op(crowdsec.bouncer, bouncer_name="firewall", api_key="very secret")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    for command in commands:
        await send_command(host, command)
    assert commands[0].dest not in host.remote_files
    assert all("very secret" not in str(value) for value in host.remote_files.values())
    assert await CrowdSecBouncers.process(host) == {
        "firewall": {"name": "firewall", "revoked": False}
    }

    ctx, commands = await materialize(
        host, op(crowdsec.bouncer, bouncer_name="firewall")
    )
    assert not ctx.changed and commands == []
    await send_command(host, CrowdSecBouncerCommand("delete", "firewall"))
    assert "firewall" not in host.crowdsec_bouncers


async def test_simulated_machine_apply_spool_cleanup_and_removal():
    host = SimulatedHost(name="h")
    request = op(crowdsec.machine, machine_name="worker", password="machine secret")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    await send_command(host, commands[0])
    spool = commands[0].dest
    assert host.remote_files[spool] == b"machine secret"
    await send_command(host, commands[1])
    assert spool not in host.remote_files
    assert await CrowdSecMachines.process(host) == {
        "worker": {"machineId": "worker", "registered": True}
    }

    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(crowdsec.machine, machine_name="worker", present=False)
    )
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    assert await CrowdSecMachines.process(host) == {}


async def test_collection_and_exact_set_reconciliation():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(crowdsec.collection, collection_name="crowdsecurity/sshd")
    )
    assert ctx.changed
    assert [type(command) for command in commands] == [
        CrowdSecHubCommand,
        CrowdSecCollectionCommand,
    ]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(
        host, op(crowdsec.collection, collection_name="crowdsecurity/sshd")
    )
    assert not ctx.changed and commands == []
    host.crowdsec_collections["old"] = {"name": "old"}
    ctx, commands = await materialize(
        host,
        op(crowdsec.collections, names=("crowdsecurity/sshd", "crowdsecurity/nginx")),
    )
    assert ctx.changed and ctx.reason == "install crowdsecurity/nginx; remove old"
    assert [command.action for command in commands] == ["update", "install", "remove"]
    for command in commands:
        await send_command(host, command)
    assert set(host.crowdsec_collections) == {
        "crowdsecurity/sshd",
        "crowdsecurity/nginx",
    }
    ctx, commands = await materialize(
        host,
        op(crowdsec.collections, names=("crowdsecurity/nginx", "crowdsecurity/sshd")),
    )
    assert not ctx.changed and commands == []


async def test_hub_upgrade_refreshes_and_only_upgrades_outdated_items():
    host = SimulatedHost(
        name="h",
        crowdsec_hub_status={"scenarios": [{"name": "ssh-bf", "status": "outdated"}]},
    )
    request = op(crowdsec.hub_upgrade)
    ctx, commands = await materialize(host, request)
    assert ctx.changed and [cmd.action for cmd in commands] == ["update", "upgrade"]
    for command in commands:
        await send_command(host, command)
    assert host.crowdsec_hub_status["scenarios"][0]["status"] == "current"
    ctx, commands = await materialize(host, request)
    assert ctx.changed and [cmd.action for cmd in commands] == ["update"]
    assert "all installed Hub items are current" in ctx.reason


async def test_acquis_config_install_and_convergence_on_simulated_host():
    host = SimulatedHost(name="h")
    request = op(
        crowdsec.acquis_config, content=io.BytesIO(b"filenames: []\n"), sudo=True
    )
    first, first_commands = await materialize(host, request)
    _second, second_commands = await materialize(host, request)
    assert first_commands == second_commands
    assert first.changed and len(first_commands) == 2
    upload, install = first_commands
    assert isinstance(upload, CrowdSecAcquisUploadCommand)
    assert isinstance(install, CrowdSecAcquisInstallCommand)
    assert upload.dest == install.spool
    assert command_shell(upload, sudo=True) == str(upload)
    await send_command(host, upload, sudo=True)
    assert host.remote_files[upload.dest] == b"filenames: []\n"
    await send_command(host, install, sudo=True)
    assert host.remote_files["/etc/crowdsec/acquis.yaml"] == b"filenames: []\n"
    assert upload.dest not in host.remote_files
    assert host.file_stats["/etc/crowdsec/acquis.yaml"]["mode"] == 0o644
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []


@pytest.mark.parametrize(
    ("func", "kwargs", "expected_count"),
    [
        (crowdsec.decision, {"ip": "192.0.2.1"}, 1),
        (crowdsec.bouncer, {"bouncer_name": "fw", "api_key": "k"}, 2),
        (crowdsec.machine, {"machine_name": "m", "password": "p"}, 2),
        (crowdsec.collections, {"names": "c"}, 2),
        (crowdsec.collection, {"collection_name": "c"}, 2),
        (crowdsec.hub_upgrade, {}, 1),
        (crowdsec.acquis_config, {"content": io.StringIO("x")}, 2),
    ],
)
async def test_operations_absorb_extra_kwargs(func, kwargs, expected_count):
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(func, **kwargs, future_flag=True))
    assert ctx.changed and len(commands) == expected_count


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_operations_use_the_matching_identity_store(flag):
    host = SimulatedHost(
        name="h", elevated_crowdsec_bouncers={"root-bouncer": {"name": "root-bouncer"}}
    )
    ctx, commands = await materialize(
        host,
        op(crowdsec.bouncer, bouncer_name="root-bouncer", **{flag: True}),
    )
    assert not ctx.changed and commands == []
    assert "root-bouncer" not in host.crowdsec_bouncers


async def test_run_dry_apply_and_second_step_noop_logs():
    host = SimulatedHost(name="h")

    def deploy(_host):
        yield op(crowdsec.decision, name="Ban", ip="192.0.2.10", sudo=True)
        yield op(crowdsec.decision, name="Ban again", ip="192.0.2.10", sudo=True)
        yield op(
            crowdsec.machine,
            name="Machine",
            machine_name="worker",
            password="log secret",
            sudo=True,
        )
        yield op(
            crowdsec.bouncer,
            name="Bouncer",
            bouncer_name="firewall",
            api_key="key secret",
            sudo=True,
        )

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(
        inventory, deploy, host_factory=lambda _: host, dry=True
    )
    assert report is None
    assert "add decision for ip:192.0.2.10" in format_plan(plans)
    assert host.crowdsec_decisions == []
    _, report, _ = await run(inventory, deploy, host_factory=lambda _: host)
    log = format_log(report, show_commands=True)
    assert "sudo cscli decisions add --ip 192.0.2.10" in log
    assert "already present" in log
    assert "scp machine password" in log
    assert "scp bouncer API key" in log
    assert "log secret" not in log and "key secret" not in log
    assert len(host.elevated_crowdsec_decisions) == 1
    assert "worker" in host.elevated_crowdsec_machines
    assert "firewall" in host.elevated_crowdsec_bouncers


def test_public_exports():
    for name in crowdsec.__all__:
        assert hasattr(crowdsec, name)
    for name in (
        "CrowdSecAcquisConfigFile",
        "CrowdSecVersion",
        "CrowdSecDecisions",
        "CrowdSecCollections",
        "CrowdSecBouncers",
        "CrowdSecMachines",
        "CrowdSecHubStatus",
        "CrowdSecDecisionCommand",
        "CrowdSecMachinePasswordCommand",
        "CrowdSecAcquisUploadCommand",
    ):
        assert getattr(reemote, name) is getattr(crowdsec, name)
    assert reemote.crowdsec is crowdsec
    assert not hasattr(reemote, "decision") or reemote.decision is not crowdsec.decision
