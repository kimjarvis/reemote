# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Docker Compose seam, simulation, wait/descriptor, export and end-to-end tests.

Fact shell parsing/rendering and operation command/reason/validation branches
are covered by the native YAML fixture leaves under
``tests/fixtures/modules/docker_compose_v2/``. This module keeps what the
fixture harness does not model: SimulatedHost seams and mutators, direct
``.parse`` iterables, descriptor/predicate contracts, ``WaitCommand.wait``
polling, ``**kwargs`` meta-parameter absorption, ``privileged``/``tty``
rejection, exit-127 fact errors and ``run`` integration.
"""

import json
from types import SimpleNamespace

import pytest

import reemote
from reemote import docker_compose_v2
from reemote.commands import WaitTimeoutError
from reemote.core import FactCache, OpContext, OperationError, op
from reemote.drivers import format_log, format_plan, run, send_command
from reemote.hosts import CommandNotFoundError, Host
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
    def __init__(self, stdout: str, exit_status: int = 0, stderr: str = ""):
        super().__init__(stdout)
        self.exit_status = exit_status
        self.stderr = stderr
        self.privileged: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged.append((shell, sudo, su, doas))
        return SimpleNamespace(
            stdout=self.stdout, stderr=self.stderr, exit_status=self.exit_status
        )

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


def test_json_parser_accepts_line_iterables_and_unicode_separators():
    assert ComposeProjects.parse(json.dumps(PROJECTS, indent=2).splitlines()) == PROJECTS
    payload = '[{"Name": "app\u2028blue"}]'
    assert ComposeProjects.parse([payload]) == [{"Name": "app\u2028blue"}]


async def test_version_and_config_simulated_seams():
    simulated = SimulatedHost(
        name="h",
        docker_compose_version="v1.29.2",
        docker_compose_rendered_configs={("/srv/app", (), None): "services: {}\n"},
    )
    assert await ComposeVersion.process(simulated) == "v1.29.2"
    assert await ComposeRenderedConfig.process(simulated, "/srv/app") == "services: {}\n"
    assert await ComposeRenderedConfig.process(simulated, "/missing") is None
    assert await ComposeVersion.process(SimulatedHost(name="empty")) is None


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


async def test_compose_down_converges_after_send_command():
    # Executing the yielded down clears the simulated state, so re-materializing
    # present=False converges to a no-op (multi-step SimulatedHost mutator flow).
    key = ("/srv/app", (), "app")
    host = SimulatedHost(
        name="h",
        docker_compose_services={key: [{"Service": "web", "State": "running"}]},
    )
    present_ctx, present_commands = await materialize(
        host,
        op(
            docker_compose_v2.compose,
            project_directory="/srv/app",
            project_name="app",
            present=False,
        ),
    )
    assert present_ctx.changed and [cmd.action for cmd in present_commands] == ["down"]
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


async def test_service_exec_send_command_leaves_project_state_unchanged():
    host = SimulatedHost(
        name="h",
        docker_compose_projects=PROJECTS,
        docker_compose_services={("/srv/app", (), "web"): SERVICES},
    )
    cmd = ComposeServiceExecCommand("/srv/app", "web", "true", project_name="app")
    await send_command(host, cmd)
    assert host.docker_compose_projects == PROJECTS
    assert host.docker_compose_services == {("/srv/app", (), "web"): SERVICES}


async def test_compose_absorbs_unknown_kwargs():
    # ``**kwargs`` absorbs op() globals/meta-flags; the fixture harness rejects
    # non-formal kwargs before the operation runs, so this stays a pytest.
    request = op(
        docker_compose_v2.compose, project_directory="/srv/app", future_option=True
    )
    ctx, commands = await materialize(SimulatedHost(name="h"), request)
    assert ctx.changed and len(commands) == 1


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
    # Must stay a pytest: allowed_dropped_kwargs would strip these keys before
    # the operation's ``**kwargs`` rejection branch could see them.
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


async def test_up_check_command_fields_and_wait():
    # The fixture harness normalizes WaitCommand to {"wait": <Class>} without
    # fields, and never calls .wait(); pin field propagation and polling here.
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
    wait_cmd = commands[0]
    assert isinstance(wait_cmd, ComposeUpCheckCommand)
    assert wait_cmd.sudo is True and wait_cmd.su is False and wait_cmd.doas is False
    assert wait_cmd.services == ("web",) and wait_cmd.require_healthy is True
    assert wait_cmd.timeout == 0 and wait_cmd.interval == 5.0
    assert await wait_cmd.wait(host) == "Compose services ready after 1 poll(s)"
    with pytest.raises(WaitTimeoutError):
        await ComposeUpCheckCommand("/srv/app", project_name="app", timeout=0).wait(
            SimulatedHost(name="empty")
        )


@pytest.mark.parametrize("flag", ["sudo", "su", "doas"])
async def test_privileged_fact_exit_127_raises_command_not_found(flag):
    # Fact fixtures cannot assert raised exceptions; keep the explicit
    # exit-127 -> CommandNotFoundError branch in pytest.
    host = CannedPrivilegedHost("", exit_status=127, stderr="docker: not found")
    with pytest.raises(CommandNotFoundError):
        await ComposeProjects.process(host, **{flag: True})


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
