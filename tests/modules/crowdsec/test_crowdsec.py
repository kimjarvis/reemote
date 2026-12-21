# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""CrowdSec fact, operation, transport, simulation and export tests."""

import io
import json
import shlex
from pathlib import PurePosixPath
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
    CrowdSecCollections,
    CrowdSecDecisionCommand,
    CrowdSecDecisions,
    CrowdSecHubCommand,
    CrowdSecHubStatus,
    CrowdSecMachineCommand,
    CrowdSecMachines,
    CrowdSecVersion,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self.stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self.stdout


class CannedPrivilegedHost(CannedShellHost):
    def __init__(self, stdout: str, exit_status: int = 0):
        super().__init__(stdout)
        self.exit_status = exit_status
        self.privileged: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged.append((shell, sudo, su, doas))
        return SimpleNamespace(stdout=self.stdout, stderr="missing", exit_status=self.exit_status)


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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("version: 1.6.4\nbuild: test\n", "1.6.4"),
        ("Version: 1.7.0", "1.7.0"),
        ('{"version":"1.6.5"}', "1.6.5"),
        ("", None),
        ("not version output", None),
    ],
)
def test_version_parser(text, expected):
    assert CrowdSecVersion.parse([text]) == expected


def test_decision_parser_flattens_alerts_and_tolerates_bad_shapes():
    output = json.dumps(
        [
            {
                "id": 10,
                "decisions": [
                    {"id": 1, "value": "192.0.2.1", "scope": "Ip", "type": "ban"},
                    {"id": 2, "value": "2001:db8::1", "scope": "Ip", "type": "captcha"},
                ],
            },
            {"id": 11, "decisions": None},
        ],
        indent=2,
    ).splitlines()
    assert CrowdSecDecisions.parse(output) == [
        {
            "id": 1,
            "value": "192.0.2.1",
            "scope": "Ip",
            "type": "ban",
            "alert_id": 10,
        },
        {
            "id": 2,
            "value": "2001:db8::1",
            "scope": "Ip",
            "type": "captcha",
            "alert_id": 10,
        },
    ]
    for text in ("", "not json", "null", "{}", '{"alerts":[1,null]}'):
        assert CrowdSecDecisions.parse([text]) == []


@pytest.mark.parametrize(
    ("fact", "payload", "expected"),
    [
        (
            CrowdSecCollections,
            {"collections": [{"name": "crowdsecurity/sshd", "version": "1"}, None]},
            {"crowdsecurity/sshd": {"name": "crowdsecurity/sshd", "version": "1"}},
        ),
        (
            CrowdSecBouncers,
            {"bouncers": [{"name": "firewall", "revoked": False}]},
            {"firewall": {"name": "firewall", "revoked": False}},
        ),
        (
            CrowdSecMachines,
            {"machines": [{"machineId": "worker", "registered": True}]},
            {"worker": {"machineId": "worker", "registered": True}},
        ),
        (CrowdSecCollections, [{"name": "a"}, {"name": "a", "version": "2"}], {"a": {"name": "a", "version": "2"}}),
        (CrowdSecBouncers, [{"name": "firewall", "revoked": False}], {"firewall": {"name": "firewall", "revoked": False}}),
        (CrowdSecMachines, [{"machineId": "worker", "isValidated": True}], {"worker": {"machineId": "worker", "isValidated": True}}),
        (CrowdSecCollections, {"collections": [{"name": "crowdsecurity/sshd"}]}, {"crowdsecurity/sshd": {"name": "crowdsecurity/sshd"}}),
        (CrowdSecBouncers, {"wrong": []}, {}),
        (CrowdSecMachines, "not json", {}),
        (CrowdSecCollections, None, {}),
    ],
)
def test_named_fact_parsers(fact, payload, expected):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    assert fact.parse([text]) == expected


def test_hub_parser_groups_rows_and_drops_wrong_shapes():
    payload = {
        "parsers": [{"name": "sshd-logs", "status": "current"}],
        "scenarios": [None, {"name": "ssh-bf", "status": "outdated"}],
        "post_overflows": {"wrong": "shape"},
    }
    assert CrowdSecHubStatus.parse([json.dumps(payload)]) == {
        "parsers": [{"name": "sshd-logs", "status": "current"}],
        "scenarios": [{"name": "ssh-bf", "status": "outdated"}],
        "post_overflows": [],
    }
    for text in ("", "not json", "[]", "null"):
        assert CrowdSecHubStatus.parse([text]) == {}


@pytest.mark.parametrize(
    ("fact", "command", "stdout"),
    [
        (CrowdSecVersion, "cscli version", "version: 1.6.4\n"),
        (CrowdSecDecisions, "cscli decisions list -o json", "[]"),
        (CrowdSecCollections, "cscli collections list -o json", "{}"),
        (CrowdSecBouncers, "cscli bouncers list -o json", "{}"),
        (CrowdSecMachines, "cscli machines list -o json", "{}"),
        (CrowdSecHubStatus, "cscli hub list -o json", "{}"),
    ],
)
async def test_real_transport_commands(fact, command, stdout):
    host = CannedShellHost(stdout)
    await fact.process(host)
    assert host.shells == [command]


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_privileged_fact_transport(flag):
    host = CannedPrivilegedHost('{"collections": []}')
    await CrowdSecCollections.process(host, **{flag: True})
    assert host.privileged == [("cscli collections list -o json", flag == "sudo", flag == "su", flag == "doas")]
    assert host.shells == []
    missing = CannedPrivilegedHost("", exit_status=127)
    with pytest.raises(CommandNotFoundError):
        await CrowdSecCollections.process(missing, **{flag: True})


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
    decisions = await CrowdSecDecisions.process(host)
    collections = await CrowdSecCollections.process(host)
    decisions[0]["value"] = "changed"
    collections["a"]["name"] = "changed"
    assert host.crowdsec_decisions == [{"value": "192.0.2.1"}]
    assert host.crowdsec_collections == {"a": {"name": "a"}}
    assert await CrowdSecBouncers.process(host) == {"b": {"name": "b"}}
    assert await CrowdSecMachines.process(host) == {"m": {"machineId": "m"}}
    assert await CrowdSecHubStatus.process(host) == {
        "parsers": [{"name": "p", "status": "current"}]
    }
    empty = SimulatedHost(name="empty")
    assert await CrowdSecVersion.process(empty) is None
    assert await CrowdSecDecisions.process(empty) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("#reemote-crowdsec-acquis-config\n", ""),
        ("#reemote-crowdsec-acquis-config\nfilenames: []\n", "filenames: []\n"),
        ("", None),
        ("# other\ncontent", None),
    ],
)
def test_acquis_content_parser_distinguishes_absent_and_empty(text, expected):
    assert CrowdSecAcquisConfigFile.parse([text]) == expected


async def test_acquis_content_real_transport_and_seam():
    path = "/etc/crowdsec/acquis.yaml"
    host = CannedShellHost("#reemote-crowdsec-acquis-config\nfilenames: []\n")
    assert await CrowdSecAcquisConfigFile.process(host, path) == "filenames: []\n"
    inner = (
        "test -e /etc/crowdsec/acquis.yaml && { "
        "printf '#reemote-crowdsec-acquis-config\\n'; "
        "cat -- /etc/crowdsec/acquis.yaml; }"
    )
    assert host.shells == [f"sh -c {shlex.quote(inner)}"]
    assert shlex.split(host.shells[0]) == ["sh", "-c", inner]
    simulated = SimulatedHost(name="h", remote_files={path: b"source: journalctl\n"})
    assert await CrowdSecAcquisConfigFile.process(simulated, path) == "source: journalctl\n"
    simulated.remote_files[path] = None
    assert await CrowdSecAcquisConfigFile.process(simulated, path) is None
    simulated.remote_files[path] = ""
    assert await CrowdSecAcquisConfigFile.process(simulated, path) == ""
    privileged = CannedPrivilegedHost("#reemote-crowdsec-acquis-config\n")
    assert await CrowdSecAcquisConfigFile.process(privileged, path, sudo=True) == ""
    assert shlex.split(privileged.privileged[0][0])[:2] == ["sh", "-c"]


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_privileged_acquis_content_distinguishes_missing_file_and_command(flag):
    path = "/etc/crowdsec/acquis.yaml"
    absent = CannedPrivilegedHost("", exit_status=1)
    assert await CrowdSecAcquisConfigFile.process(absent, path, **{flag: True}) is None
    assert len(absent.privileged) == 1
    missing_command = CannedPrivilegedHost("", exit_status=127)
    with pytest.raises(CommandNotFoundError):
        await CrowdSecAcquisConfigFile.process(
            missing_command, path, **{flag: True}
        )


def test_command_rendering_quotes_values():
    assert CrowdSecDecisionCommand(
        "add", "ip", "192.0.2.1;touch /tmp/x", "24h", "my reason", "captcha"
    ).shell() == (
        "cscli decisions add --ip '192.0.2.1;touch /tmp/x' --duration 24h "
        "--reason 'my reason' --type captcha"
    )
    assert CrowdSecDecisionCommand("delete", "range", "2001:db8::/32").shell() == (
        "cscli decisions delete --range 2001:db8::/32 --type ban"
    )
    bouncer_add = CrowdSecBouncerCommand("add", "my bouncer", "/tmp/key spool/key")
    assert shlex.split(bouncer_add.shell())[:2] == ["sh", "-c"]
    bouncer_inner = shlex.split(bouncer_add.shell())[2]
    assert "--key" in bouncer_inner
    assert "rm -rf -- '/tmp/key spool'; exit $rc" in bouncer_inner
    assert CrowdSecBouncerCommand("delete", "my bouncer").shell() == (
        "cscli bouncers delete 'my bouncer'"
    )
    assert CrowdSecMachineCommand("my machine").shell() == (
        "cscli machines delete 'my machine'"
    )
    assert CrowdSecCollectionCommand("remove", "crowdsecurity/sshd").shell() == (
        "cscli collections remove crowdsecurity/sshd"
    )
    assert CrowdSecHubCommand("upgrade").shell() == "cscli hub upgrade"


async def test_spool_paths_are_deterministic_and_private():
    host = SimulatedHost(name="h")
    request = op(crowdsec.machine, machine_name="worker", password="top secret")
    _, commands = await materialize(host, request)
    _, repeated = await materialize(host, request)
    secret, command = commands
    spool = command.password_path
    assert spool == repeated[1].password_path
    _, other = await materialize(
        host,
        op(
            crowdsec.machine,
            machine_name="worker",
            password="top secret",
            credentials_path="/etc/other-credentials.yaml",
        ),
    )
    assert spool.startswith("/tmp/reemote-crowdsec-machine-password-")
    assert spool != other[1].password_path
    spool_dir = shlex.quote(str(PurePosixPath(spool).parent))
    assert f"rm -rf -- {spool_dir}; exit $rc" in shlex.split(command.shell())[2]
    assert "top secret" not in repr(secret)
    assert "top secret" not in command_shell(secret, sudo=True)
    assert "top secret" not in command.shell()
    assert f'$(cat {spool})' in command.shell()


def test_acquis_install_rendering_quotes_whole_shell_and_mode():
    path = "/etc/crowdsec/my config/acquis.yaml"
    spool = "/tmp/reemote-crowdsec-acquis-config-abc/acquis-config"
    command = CrowdSecAcquisInstallCommand(spool, path, "0600", reload=False)
    shell = command.shell()
    inner = shlex.split(shell)[2]
    assert "chmod 0600 '/etc/crowdsec/my config/acquis.yaml'" in inner
    assert "systemctl reload" not in shell
    assert command_shell(command, sudo=True).startswith("sudo sh -c ")
    reload_shell = CrowdSecAcquisInstallCommand(spool, path).shell()
    assert shlex.split(reload_shell)[2].endswith(" && systemctl reload crowdsec")
    elevated = command_shell(CrowdSecAcquisInstallCommand(spool, path), sudo=True)
    assert "systemctl reload crowdsec" in shlex.split(elevated)[3]


async def test_decision_idempotence_and_validation():
    host = SimulatedHost(name="h")
    request = op(crowdsec.decision, ip="192.0.2.1", reason="manual block")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and ctx.reason == "add decision for ip:192.0.2.1"
    assert len(commands) == 1
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, request)
    assert not ctx.changed and commands == []
    host.crowdsec_decisions.append(
        {"value": "192.0.2.1", "scope": "Ip", "type": "captcha"}
    )
    ctx, commands = await materialize(host, op(crowdsec.decision, ip="192.0.2.1", present=False))
    assert ctx.changed and len(commands) == 1
    assert "--type ban" in commands[0].shell()
    await send_command(host, commands[0])
    assert await CrowdSecDecisions.process(host) == [
        {"value": "192.0.2.1", "scope": "Ip", "type": "captcha"}
    ]
    for kwargs in ({}, {"ip": "192.0.2.1", "range": "192.0.2.0/24"}, {"ip": ""}):
        with pytest.raises(ValueError):
            await materialize(host, op(crowdsec.decision, **kwargs))


async def test_bouncer_requires_key_for_creation_and_keeps_it_private():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="api_key is required"):
        await materialize(host, op(crowdsec.bouncer, bouncer_name="firewall"))
    request = op(crowdsec.bouncer, bouncer_name="firewall", api_key="very secret")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    assert "very secret" not in repr(commands[0])
    assert "very secret" not in str(commands[0])
    assert "very secret" not in commands[1].shell()
    assert shlex.split(commands[1].shell())[:2] == ["sh", "-c"]
    assert "rm -rf" in shlex.split(commands[1].shell())[2]
    assert "rm -rf" in shlex.split(command_shell(commands[1], sudo=True))[3]
    for command in commands:
        await send_command(host, command)
    assert await CrowdSecBouncers.process(host) == {
        "firewall": {"name": "firewall", "revoked": False}
    }
    assert all("very secret" not in str(value) for value in host.remote_files.values())
    ctx, commands = await materialize(
        host, op(crowdsec.bouncer, bouncer_name="firewall")
    )
    assert not ctx.changed and commands == []
    await send_command(host, CrowdSecBouncerCommand("delete", "firewall"))
    assert "firewall" not in host.crowdsec_bouncers


async def test_machine_idempotence_secret_transfer_and_validation():
    host = SimulatedHost(name="h")
    request = op(crowdsec.machine, machine_name="worker", password="machine secret")
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 2
    assert "machine secret" not in repr(commands[0])
    assert "machine secret" not in str(commands[0])
    assert "machine secret" not in commands[1].shell()
    assert shlex.split(commands[1].shell())[:2] == ["sh", "-c"]
    assert "rm -rf" in shlex.split(commands[1].shell())[2]
    assert "rm -rf" in shlex.split(command_shell(commands[1], sudo=True))[3]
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
    with pytest.raises(ValueError):
        await materialize(host, op(crowdsec.machine, machine_name="new"))
    ctx, commands = await materialize(host, op(crowdsec.machine, machine_name="worker", present=False))
    assert ctx.changed and len(commands) == 1
    await send_command(host, commands[0])
    assert await CrowdSecMachines.process(host) == {}


async def test_collection_and_exact_set_reconciliation():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(crowdsec.collection, collection_name="crowdsecurity/sshd"))
    assert ctx.changed
    assert [type(command) for command in commands] == [CrowdSecHubCommand, CrowdSecCollectionCommand]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, op(crowdsec.collection, collection_name="crowdsecurity/sshd"))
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
    assert set(host.crowdsec_collections) == {"crowdsecurity/sshd", "crowdsecurity/nginx"}
    ctx, commands = await materialize(
        host, op(crowdsec.collections, names=("crowdsecurity/nginx", "crowdsecurity/sshd"))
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


async def test_acquis_config_end_to_end_content_and_rewind():
    content = io.BytesIO(b"filenames: []\n")
    host = SimulatedHost(name="h")
    request = op(crowdsec.acquis_config, content=content, sudo=True)
    first, first_commands = await materialize(host, request)
    _second, second_commands = await materialize(host, request)
    assert first_commands == second_commands
    assert content.tell() == 0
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
    with pytest.raises(TypeError):
        await materialize(host, op(crowdsec.acquis_config, content="not a stream"))
    with pytest.raises(ValueError):
        await materialize(host, op(crowdsec.acquis_config, content=io.StringIO("x"), mode="999"))


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_operations_use_the_matching_identity_store(flag):
    host = SimulatedHost(name="h", elevated_crowdsec_bouncers={"root-bouncer": {"name": "root-bouncer"}})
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
        yield op(crowdsec.machine, name="Machine", machine_name="worker", password="log secret", sudo=True)
        yield op(crowdsec.bouncer, name="Bouncer", bouncer_name="firewall", api_key="key secret", sudo=True)

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(inventory, deploy, host_factory=lambda _: host, dry=True)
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
