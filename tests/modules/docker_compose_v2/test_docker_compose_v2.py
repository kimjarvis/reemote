# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Docker Compose fact, operation, transport, simulation and export tests."""

import json
from types import SimpleNamespace

import pytest

import reemote
from reemote import docker_compose_v2
from reemote.commands import WaitTimeoutError
from reemote.core import FactCache, OpContext, OperationError, op
from reemote.drivers import command_shell, format_log, format_plan, run, send_command
from reemote.hosts import Host
from reemote.modules.docker_compose_v2.docker_compose_v2 import (
    ComposeCommand,
    ComposeProjects,
    ComposeProjectServices,
    ComposeRenderedConfig,
    ComposeServiceExecCommand,
    ComposeServicesReady,
    ComposeUpCheckCommand,
    ComposeVersion,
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
    def __init__(self, stdout: str):
        super().__init__(stdout)
        self.privileged: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged.append((shell, sudo, su, doas))
        return SimpleNamespace(stdout=self.stdout, stderr="", exit_status=0)

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        result = await self.run_shell_privileged_result(
            shell, sudo=sudo, su=su, doas=doas
        )
        return result.stdout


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


PROJECTS = [
    {"Name": "app", "Status": "running(2)", "ConfigFiles": "/srv/app/compose.yaml"},
    {"Name": "old", "Status": "exited(1)", "ConfigFiles": "/srv/old/compose.yml"},
]
SERVICES = [
    {"Name": "app-web-1", "Service": "web", "State": "running", "Health": "healthy"},
    {"Name": "app-db-1", "Service": "db", "State": "running", "Health": "starting"},
]


@pytest.mark.parametrize(
    ("fact", "payload", "expected"),
    [
        (ComposeProjects, PROJECTS, PROJECTS),
        (ComposeProjectServices, SERVICES, SERVICES),
        (ComposeProjects, {"Name": "app"}, [{"Name": "app"}]),
        (ComposeProjectServices, None, []),
        (ComposeProjects, "not json", []),
        (ComposeProjectServices, "[1, null, {}]", [{}]),
    ],
)
async def test_json_fact_transport(fact, payload, expected):
    stdout = payload if isinstance(payload, str) else json.dumps(payload)
    host = CannedShellHost(stdout)
    args = ("/srv/app",) if fact is ComposeProjectServices else ()
    assert await fact.process(host, *args) == expected


def test_json_parser_accepts_line_iterables_and_unicode_separators():
    assert ComposeProjects.parse(json.dumps(PROJECTS, indent=2).splitlines()) == PROJECTS
    payload = json.dumps([{"Name": "app\u2028blue"}])
    assert ComposeProjects.parse([payload]) == [{"Name": "app\u2028blue"}]


def test_json_parser_accepts_ndjson_rows():
    # ``ps --format json`` has shipped both a JSON array and NDJSON rows --
    # one object per line (Compose 2.40), a single row being a single object
    # document. Both shapes must decode to rows (issue #135 row 107: an
    # array-only parse read NDJSON as [] and the readiness wait timed out
    # against healthy containers).
    rows = [
        {"Service": "web", "State": "running", "Health": "healthy"},
        {"Service": "worker", "State": "running", "Health": "healthy"},
    ]
    assert ComposeProjectServices.parse([json.dumps(rows[0])]) == rows[:1]
    assert ComposeProjectServices.parse([json.dumps(row) for row in rows]) == rows
    # The NDJSON split is on "\n" alone: a raw U+2028 separator inside a
    # row's value is legal JSON and must not split the row the way
    # str.splitlines() would.
    assert ComposeProjectServices.parse(
        ['{"Name": "app' + chr(0x2028) + 'blue"}', '{"Name": "x"}']
    ) == [{"Name": "app" + chr(0x2028) + "blue"}, {"Name": "x"}]
    # Malformed output reads as [], while a stray non-JSON line between rows
    # is dropped and the object rows still count.
    assert ComposeProjects.parse(["not json"]) == []
    assert ComposeProjects.parse(['{"Name": "app"}', "not json"]) == [{"Name": "app"}]
    assert ComposeProjects.parse([json.dumps({})]) == [{}]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Docker Compose version v2.39.1", "2.39.1"),
        ("docker-compose version 1.29.2, build unknown", "1.29.2"),
        ("", None),
        ("unrecognized", None),
    ],
)
def test_version_parser(text, expected):
    assert ComposeVersion.parse([text]) == expected


async def test_version_and_config_transport_and_seams():
    host = CannedShellHost("Docker Compose version v2.39.1\n")
    assert await ComposeVersion.process(host) == "2.39.1"
    assert host.shells == ["docker compose version"]

    config_host = CannedShellHost("services:\n  web:\n    image: nginx:alpine\n")
    assert await ComposeRenderedConfig.process(config_host, "/srv/app") == (
        "services:\n  web:\n    image: nginx:alpine"
    )
    assert config_host.shells == [
        "docker compose --project-directory /srv/app config"
    ]

    simulated = SimulatedHost(
        name="h",
        docker_compose_version="v1.29.2",
        docker_compose_rendered_configs={("/srv/app", (), None): "services: {}\n"},
    )
    assert await ComposeVersion.process(simulated) == "v1.29.2"
    assert await ComposeRenderedConfig.process(simulated, "/srv/app") == "services: {}\n"
    assert await ComposeRenderedConfig.process(simulated, "/missing") is None
    assert await ComposeVersion.process(SimulatedHost(name="empty")) is None


async def test_project_fact_commands_quote_and_forward_privilege():
    host = CannedPrivilegedHost("[]")
    options = {
        "project_directory": "/srv/my app",
        "files": ("base.yml", "prod override.yml"),
        "project_name": "my-app",
        "compose_command": "docker compose --ansi never",
    }
    assert await ComposeProjectServices.process(host, sudo=True, **options) == []
    assert host.privileged == [
        (
            (
                "docker compose --ansi never --project-directory '/srv/my app' "
                "--project-name my-app -f '/srv/my app/base.yml' "
                "-f '/srv/my app/prod override.yml' "
                "ps --all --format json"
            ),
            True,
            False,
            False,
        )
    ]
    assert host.shells == []
    await ComposeProjects.process(host, compose_command="docker compose")
    assert host.shells == ["docker compose ls --all --format json"]


async def test_simulated_seams_return_copies():
    host = SimulatedHost(
        name="h",
        docker_compose_projects=PROJECTS,
        docker_compose_services={("/srv/app", (), "app"): SERVICES},
    )
    projects = await ComposeProjects.process(host)
    services = await ComposeProjectServices.process(host, "/srv/app", project_name="app")
    projects[0]["Name"] = "changed"
    services[0]["State"] = "exited"
    assert host.docker_compose_projects == PROJECTS
    assert host.docker_compose_services[("/srv/app", (), "app")] == SERVICES


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_simulated_facts_separate_docker_identities(flag):
    key = ("/srv/app", (), "app")
    elevated_projects = [{"Name": "root-app", "Status": "running(1)"}]
    elevated_services = [{"Service": "web", "State": "running", "Health": "healthy"}]
    host = SimulatedHost(
        name="h",
        docker_compose_projects=PROJECTS,
        docker_compose_services={key: SERVICES},
        docker_compose_rendered_configs={key: "services: {}\n"},
        docker_compose_version="v2.39.1",
        elevated_docker_compose_projects=elevated_projects,
        elevated_docker_compose_services={key: elevated_services},
        elevated_docker_compose_rendered_configs={key: "services:\n  web: {}\n"},
        elevated_docker_compose_version="v2.40.0",
    )
    privileges = {flag: True}
    assert await ComposeProjects.process(host) == PROJECTS
    assert await ComposeProjects.process(host, **privileges) == elevated_projects
    assert await ComposeProjectServices.process(host, "/srv/app", project_name="app") == SERVICES
    assert await ComposeProjectServices.process(
        host, "/srv/app", project_name="app", **privileges
    ) == elevated_services
    assert await ComposeRenderedConfig.process(host, "/srv/app", project_name="app") == "services: {}\n"
    assert await ComposeRenderedConfig.process(
        host, "/srv/app", project_name="app", **privileges
    ) == "services:\n  web: {}\n"
    assert await ComposeVersion.process(host) == "v2.39.1"
    assert await ComposeVersion.process(host, **privileges) == "v2.40.0"


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_simulated_lifecycle_and_waits_use_request_identity(flag):
    key = ("/srv/app", (), "app")
    host = SimulatedHost(
        name="h",
        docker_compose_projects=PROJECTS,
        docker_compose_services={key: [{"Service": "web", "State": "exited"}]},
        elevated_docker_compose_projects=[{"Name": "app", "Status": "running(1)"}],
        elevated_docker_compose_services={key: []},
    )
    privileges = {flag: True}
    await send_command(
        host, ComposeCommand("down", "/srv/app", project_name="app"), **privileges
    )
    assert host.docker_compose_projects == PROJECTS
    assert host.docker_compose_services == {
        key: [{"Service": "web", "State": "exited"}]
    }
    assert host.elevated_docker_compose_projects == []
    assert host.elevated_docker_compose_services == {}

    await send_command(
        host, ComposeCommand("up", "/srv/app", project_name="app")
    )
    assert host.elevated_docker_compose_projects == []
    await send_command(
        host,
        ComposeCommand("up", "/srv/app", project_name="app"),
        **privileges,
    )
    assert host.elevated_docker_compose_projects[0]["Name"] == "app"
    host.elevated_docker_compose_services[key] = SERVICES
    with pytest.raises(WaitTimeoutError):
        await send_command(
            host, ComposeUpCheckCommand("/srv/app", project_name="app", timeout=0)
        )
    await send_command(
        host,
        ComposeUpCheckCommand(
            "/srv/app", project_name="app", timeout=0, **privileges
        ),
    )


def test_compose_command_rendering():
    cmd = ComposeCommand(
        action="up",
        project_directory="/srv/app",
        files=("base.yml", "prod.yml"),
        project_name="app",
        pull="missing",
        build=True,
        force_recreate=True,
    )
    assert cmd.shell() == (
        "docker compose --project-directory /srv/app --project-name app "
        "-f /srv/app/base.yml -f /srv/app/prod.yml up -d --pull missing --build "
        "--force-recreate --remove-orphans"
    )
    assert ComposeCommand("down", "/srv/app", remove_volumes=True).shell() == (
        "docker compose --project-directory /srv/app down -v --remove-orphans"
    )
    assert ComposeCommand("pull", "/srv/app").shell().endswith(" pull")
    assert ComposeCommand("build", "/srv/app").shell().endswith(" build")


def test_relative_compose_files_resolve_against_project_directory():
    # Compose reads ``-f`` relative to the invoking shell's directory, which on a
    # target is the SSH login home, so a relative name has to be rebased onto the
    # project the caller named (issue #121 cluster D). Absolute names are already
    # unambiguous and pass through untouched.
    cmd = ComposeCommand("up", "/srv/app", files=("compose.yaml", "/opt/other.yaml"))
    assert "-f /srv/app/compose.yaml -f /opt/other.yaml up -d" in cmd.shell()
    assert ComposeProjectServices.command("/srv/app", ("compose.yaml",)) == (
        "docker compose --project-directory /srv/app -f /srv/app/compose.yaml "
        "ps --all --format json"
    )
    assert ComposeServiceExecCommand(
        "/srv/app", "web", "true", files=("compose.yaml",)
    ).shell().startswith(
        "docker compose --project-directory /srv/app -f /srv/app/compose.yaml "
        "run --rm --no-deps"
    )
    # The rebasing join is not normalized: a dot segment keeps its own meaning,
    # resolved by the filesystem under the project directory.
    assert ComposeCommand("pull", "/srv/app/", files=("./a.yml",)).shell() == (
        "docker compose --project-directory /srv/app/ -f /srv/app/./a.yml pull"
    )


async def test_compose_operation_matches_upstream_options_and_env():
    request = op(
        docker_compose_v2.compose,
        project_directory="/srv/app",
        files=("base.yml", "prod.yml"),
        project_name="app",
        pull="always",
        build=True,
        force_recreate=True,
        env={"IMAGE_TAG": "v2"},
        sudo=True,
    )
    ctx, commands = await materialize(SimulatedHost(name="h"), request)
    assert ctx.changed
    assert ctx.reason == "deploy Compose project from /srv/app"
    assert len(commands) == 1
    assert command_shell(commands[0], sudo=True, env=(("IMAGE_TAG", "v2"),)) == (
        "sudo env IMAGE_TAG=v2 docker compose --project-directory /srv/app "
        "--project-name app -f /srv/app/base.yml -f /srv/app/prod.yml up -d "
        "--pull always "
        "--build --force-recreate --remove-orphans"
    )
    down = op(docker_compose_v2.compose, project_directory="/srv/app", present=False)
    down_ctx, down_commands = await materialize(
        SimulatedHost(name="h", docker_compose_projects=[{"Name": "app"}]), down
    )
    assert down_ctx.changed
    assert down_ctx.reason == "remove Compose project from /srv/app"
    assert down_commands[0].action == "down"


async def test_compose_down_idempotent_and_up_stateless():
    host = SimulatedHost(name="h")

    # present=True stays stateless: always changed, always yields, even fresh.
    up_ctx, up_commands = await materialize(
        host,
        op(docker_compose_v2.compose, project_directory="/srv/app", project_name="app"),
    )
    assert up_ctx.changed
    assert [cmd.action for cmd in up_commands] == ["up"]

    # present=False on an absent project is a no-op: not changed, no command.
    absent_ctx, absent_commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert not absent_ctx.changed
    assert absent_commands == []
    assert absent_ctx.reason == "Compose project already absent in /srv/app"

    # A live stack (service rows keyed by the exact project selector) makes
    # down report a real delta and yield the removal.
    host.docker_compose_services[("/srv/app", (), "app")] = [
        {"Service": "web", "State": "running"}
    ]
    present_ctx, present_commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert present_ctx.changed
    assert present_ctx.reason == "remove Compose project from /srv/app"
    assert [cmd.action for cmd in present_commands] == ["down"]

    # Executing the down clears the simulated state, so a repeat is a no-op.
    for cmd in present_commands:
        await send_command(host, cmd)
    assert (
        await ComposeProjectServices.process(host, "/srv/app", project_name="app") == []
    )
    repeat_ctx, repeat_commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert not repeat_ctx.changed
    assert repeat_commands == []


async def test_compose_down_matches_project_row_when_no_service_rows():
    # A ``compose ls`` row alone (a just-created or stopped project the
    # simulation gives no service rows for) still counts as present, so a
    # name-matching project tears down rather than being wrongly skipped.
    ctx, commands = await materialize(
        SimulatedHost(name="h", docker_compose_projects=[{"Name": "app"}]),
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert ctx.changed and [cmd.action for cmd in commands] == ["down"]

    # A differently-named project's row does not satisfy the gate.
    other_ctx, other_commands = await materialize(
        SimulatedHost(name="h", docker_compose_projects=[{"Name": "other"}]),
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert not other_ctx.changed and other_commands == []


async def test_compose_down_skips_project_list_when_services_present(monkeypatch):
    # The authoritative service read alone proves presence, so the down gate must
    # not issue the extra ``compose ls``. Regresses the lazy fetch: patch the
    # project fact to raise, and a live stack still yields the down only because
    # ComposeProjects is never consulted.
    def _boom(*args, **kwargs):
        raise AssertionError("ComposeProjects must not be read when services exist")

    monkeypatch.setattr(ComposeProjects, "process", staticmethod(_boom))
    host = SimulatedHost(
        name="h",
        docker_compose_services={("/srv/app", (), "app"): [{"Service": "web"}]},
    )
    ctx, commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert ctx.changed and [cmd.action for cmd in commands] == ["down"]


async def test_compose_down_dir_basename_used_without_project_name():
    # With no project_name the resolved name is the directory basename, so a
    # ``compose ls`` row named for the directory is torn down.
    ctx, commands = await materialize(
        SimulatedHost(name="h", docker_compose_projects=[{"Name": "app"}]),
        op(docker_compose_v2.compose, project_directory="/srv/app", present=False),
    )
    assert ctx.changed and [cmd.action for cmd in commands] == ["down"]


async def test_compose_down_reads_project_facts_at_request_identity():
    # A stack that exists only under the root identity is absent to the login
    # user, so an unprivileged down no-ops while the elevated one proceeds.
    host = SimulatedHost(
        name="h",
        docker_compose_projects=[],
        elevated_docker_compose_projects=[{"Name": "app"}],
    )
    login_ctx, login_commands = await materialize(
        host,
        op(docker_compose_v2.compose, project_directory="/srv/app", present=False),
    )
    assert not login_ctx.changed and login_commands == []

    elev_ctx, elev_commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            present=False,
            sudo=True,
        ),
    )
    assert elev_ctx.changed and [cmd.action for cmd in elev_commands] == ["down"]


@pytest.mark.parametrize("pull", ["sometimes", "", True])
async def test_compose_rejects_invalid_pull(pull):
    request = op(docker_compose_v2.compose, project_directory="/srv/app", pull=pull)
    with pytest.raises(OperationError):
        await materialize(SimulatedHost(name="h"), request)


async def test_compose_rejects_empty_project_and_unknown_kwargs_are_absorbed():
    with pytest.raises(OperationError):
        await materialize(
            SimulatedHost(name="h"),
            op(docker_compose_v2.compose, project_directory=""),
        )
    request = op(docker_compose_v2.compose, project_directory="/srv/app", future_option=True)
    ctx, commands = await materialize(SimulatedHost(name="h"), request)
    assert ctx.changed and len(commands) == 1


async def test_pull_or_build_order_and_validation():
    host = SimulatedHost(name="h")
    request = op(docker_compose_v2.pull_or_build, project_directory="/srv/app")
    ctx, commands = await materialize(host, request)
    assert [cmd.action for cmd in commands] == ["pull", "build"]
    assert ctx.reason == "pull and build Compose project in /srv/app"
    request = op(
        docker_compose_v2.pull_or_build, project_directory="/srv/app", pull=False
    )
    _, commands = await materialize(host, request)
    assert [cmd.action for cmd in commands] == ["build"]
    with pytest.raises(OperationError):
        await materialize(
            host,
            op(
                docker_compose_v2.pull_or_build,
                project_directory="/srv/app",
                pull=False,
                build=False,
            ),
        )


async def test_service_exec_shell_and_argv():
    request = op(
        docker_compose_v2.service_exec,
        project_directory="/srv/app",
        service="web",
        command="echo ready && touch /tmp/ready",
        user="app",
        workdir="/srv/app",
        env_vars=(("STAGE", "prod"),),
    )
    _, commands = await materialize(SimulatedHost(name="h"), request)
    assert commands[0].shell() == (
        "docker compose --project-directory /srv/app run --rm --no-deps "
        "--user app --workdir /srv/app --env STAGE=prod web "
        "sh -c 'echo ready && touch /tmp/ready'"
    )
    host = SimulatedHost(name="h")
    await send_command(host, commands[0])
    assert host.docker_compose_projects == []
    assert isinstance(commands[0], ComposeServiceExecCommand)
    request = op(
        docker_compose_v2.service_exec,
        project_directory="/srv/app",
        service="web",
        command=("touch", "/tmp/a file"),
        no_deps=False,
    )
    _, commands = await materialize(SimulatedHost(name="h"), request)
    assert commands[0].shell().endswith("run --rm web touch '/tmp/a file'")
    with pytest.raises(OperationError):
        await materialize(
            SimulatedHost(name="h"),
            op(docker_compose_v2.service_exec, project_directory="/srv/app", service="web", command=()),
        )


@pytest.mark.parametrize(
    "unsupported",
    [
        {"privileged": True},
        {"privileged": False},
        {"tty": True},
        {"tty": False},
        {"privileged": True, "tty": True},
    ],
)
async def test_service_exec_rejects_privileged_and_tty(unsupported):
    with pytest.raises(
        OperationError,
        match="does not support the privileged or tty options",
    ):
        await materialize(
            SimulatedHost(name="h"),
            op(
                docker_compose_v2.service_exec,
                project_directory="/srv/app",
                service="web",
                command="true",
                **unsupported,
            ),
        )


@pytest.mark.parametrize(
    ("rows", "services", "healthy", "expected"),
    [
        (SERVICES, (), False, True),
        (SERVICES, ("web",), True, True),
        (SERVICES, ("db",), True, False),
        (SERVICES, ("missing",), False, False),
        ([], (), False, False),
        ([{"Service": "web", "State": "exited"}], (), False, False),
    ],
)
def test_ready_predicate(rows, services, healthy, expected):
    assert ComposeServicesReady(services, healthy)(rows) is expected


async def test_up_check_wait_success_and_timeout():
    host = SimulatedHost(
        name="h",
        docker_compose_services={("/srv/app", (), "app"): SERVICES},
        elevated_docker_compose_services={("/srv/app", (), "app"): SERVICES},
    )
    request = op(
        docker_compose_v2.up_check,
        project_directory="/srv/app",
        project_name="app",
        services=("web",),
        require_healthy=True,
        timeout=0,
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed and len(commands) == 1
    assert commands[0].sudo is True
    assert await commands[0].wait(host) == "Compose services ready after 1 poll(s)"
    with pytest.raises(WaitTimeoutError):
        await ComposeUpCheckCommand("/srv/app", project_name="app", timeout=0).wait(
            SimulatedHost(name="empty")
        )
    for kwargs in ({"timeout": -1}, {"interval": 0}):
        with pytest.raises(OperationError):
            await materialize(
                host, op(docker_compose_v2.up_check, project_directory="/srv/app", **kwargs)
            )


async def test_up_check_reads_ndjson_rows_over_transport():
    # Issue #135 row 107: Compose 2.40.3 emits NDJSON from ``ps --format
    # json``; an array-only parse made this wait poll [] for 300s against
    # healthy containers.
    ndjson = "\n".join(
        json.dumps({"Service": name, "State": "running", "Health": "healthy"})
        for name in ("web", "worker")
    )
    host = CannedPrivilegedHost(ndjson)
    wait = ComposeUpCheckCommand(
        "/srv/app",
        project_name="app",
        services=("web", "worker"),
        require_healthy=True,
        timeout=0,
        sudo=True,
    )
    assert await wait.wait(host) == "Compose services ready after 1 poll(s)"
    assert host.privileged  # the poll ran under the request's sudo identity


async def test_end_to_end_lifecycle_and_waits():
    host = SimulatedHost(name="h")

    def deploy(name):
        yield op(
            docker_compose_v2.compose,
            name="Deploy",
            project_directory="/srv/app",
            project_name="app",
        )
        yield op(
            docker_compose_v2.up_check,
            name="Wait",
            project_directory="/srv/app",
            project_name="app",
            timeout=0,
        )

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(
        inventory, deploy, host_factory=lambda _: host, dry=True
    )
    assert "wait for Compose services in /srv/app" in format_plan(plans)
    assert report is None

    host.docker_compose_services[("/srv/app", (), "app")] = SERVICES
    _, report, _ = await run(inventory, deploy, host_factory=lambda _: host)
    log = format_log(report, show_commands=True)
    assert "docker compose --project-directory /srv/app --project-name app up -d" in log
    assert "condition met" not in log
    assert host.docker_compose_projects[0]["Name"] == "app"

    await send_command(host, ComposeCommand("down", "/srv/app", project_name="app"))
    assert host.docker_compose_projects == []
    assert await ComposeProjectServices.process(host, "/srv/app", project_name="app") == []


def test_public_exports():
    for name in docker_compose_v2.__all__:
        assert hasattr(docker_compose_v2, name)
    for name in (
        "ComposeCommand",
        "ComposeProjectServices",
        "ComposeProjects",
        "ComposeRenderedConfig",
        "ComposeServiceExecCommand",
        "ComposeUpCheckCommand",
        "ComposeVersion",
    ):
        assert getattr(reemote, name) is getattr(docker_compose_v2, name)
    assert not hasattr(reemote, "compose") or reemote.compose is not docker_compose_v2.compose
