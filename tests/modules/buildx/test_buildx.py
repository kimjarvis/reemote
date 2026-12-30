# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Non-fixture tests for the buildx module's facts and operations.

Fixture-expressible behavior lives in ``tests/fixtures/modules/buildx/``
(native leaves ``BuildxAvailable``, ``BuildxBuilders``, ``BuildxActiveBuilder``,
``BuildxDiskUsage``, ``_DockerImageTags``, ``builder``, ``use``, ``prune`` and
``build``): fact shell parsing and summary aggregation, descriptor shell
rendering and quoting, single-pass operation reconciliation branches,
idempotent tag/reason gates, input-validation ``OperationError`` messages and
``sudo``/``su``/``doas`` command elevation.

Kept here are the contracts the fixture harness does not model:
``BuildxAvailable`` missing-docker ``CommandNotFoundError`` raises (fact
fixtures have no ``exception`` support), ``SimulatedHost`` seams, default and
elevated seam stores and deep-copy semantics, privilege-flag forwarding to
``run_shell_privileged``, unknown ``**kwargs`` absorption, ``send_command``
seam mutators and convergence, elevated-vs-rootless store separation,
multi-step ``run``/``run_prepare``+``run_apply``/dry-run behavior and public
descriptor/fact exports and hashability.
"""

from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import buildx
from reemote.modules.buildx.buildx import (
    BuildxActiveBuilder,
    BuildxAvailable,
    BuildxBuildCommand,
    BuildxBuilderCommand,
    BuildxBuilders,
    BuildxDiskUsage,
    BuildxPruneCommand,
    _DockerImageTags,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Return fixed stdout and record fact shells instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self._stdout


class CannedPrivilegedHost(CannedShellHost):
    """Return a fixed raw elevated result and record the identity flags."""

    def __init__(self, stdout: str, *, exit_status: int = 0, stderr: str = ""):
        super().__init__(stdout)
        self.exit_status = exit_status
        self.stderr = stderr
        self.privileged_shells: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged_shells.append((shell, sudo, su, doas))
        return SimpleNamespace(
            stdout=self._stdout, stderr=self.stderr, exit_status=self.exit_status
        )

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        result = await self.run_shell_privileged_result(
            shell, sudo=sudo, su=su, doas=doas
        )
        return result.stdout


BUILDERS_OUTPUT = (
    f"{'NAME/NODE':<22}{'DRIVER/ENDPOINT':<28}{'STATUS':<12}{'BUILDKIT':<14}PLATFORMS\n"
    f"{'multiarch*':<22}{'docker-container':<28}\n"
    f"{r' \_ multiarch0':<22}{'buildx_build_multiarch0':<28}{'running':<12}{'v0.20.2':<14}linux/amd64*, linux/arm64\n"
    f"{r' \_ multiarch1':<22}{'buildx_build_multiarch1':<28}{'running':<12}{'v0.20.2':<14}linux/ppc64le\n"
    f"{'remote':<22}{'remote':<28}{'inactive':<12}{'':<14}linux/amd64\n"
    f"{r' \_ remote0':<22}{'ssh://builder.example':<28}{'inactive':<12}{'':<14}linux/amd64\n"
    f"{'broken':<22}{'docker-container':<28}error\n"
)

EXPECTED_BUILDERS = {
    "multiarch": {
        "driver": "docker-container",
        "status": "running",
        "platforms": ["linux/amd64", "linux/arm64", "linux/ppc64le"],
        "endpoint": "buildx_build_multiarch0",
        "is_default": True,
    },
    "remote": {
        "driver": "remote",
        "status": "inactive",
        "platforms": ["linux/amd64"],
        "endpoint": "ssh://builder.example",
        "is_default": False,
    },
    "broken": {
        "driver": "docker-container",
        "status": "error",
        "platforms": [],
        "endpoint": "",
        "is_default": False,
    },
}


async def materialize(host, operation, **kwargs):
    """Materialize one operation against a simulated host's fresh fact cache."""
    sudo = kwargs.pop("_sudo", False)
    su = kwargs.pop("_su", False)
    doas = kwargs.pop("_doas", False)
    ctx = OpContext(
        host=host, facts=FactCache(host, phase="prepare"), sudo=sudo, su=su, doas=doas
    )
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


# --- Facts ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exit_status", "stdout", "stderr", "flags"),
    [
        (127, "", "docker: not found", {"sudo": True}),
        (1, "", "sudo: docker: command not found", {"sudo": True}),
        (1, "", "doas: docker: not found", {"doas": True}),
        (1, "", "/bin/sh: 1: docker: not found", {"su": True}),
        (1, "docker: command not found", "", {"sudo": True}),
    ],
)
async def test_buildx_available_missing_docker_raises(
    exit_status, stdout, stderr, flags
):
    host = CannedPrivilegedHost(stdout, exit_status=exit_status, stderr=stderr)
    with pytest.raises(reemote.CommandNotFoundError):
        await BuildxAvailable.process(host, **flags)


async def test_all_fact_seams_bypass_shell_and_return_copies():
    rows = {name: dict(row) for name, row in EXPECTED_BUILDERS.items()}
    for row in rows.values():
        row["platforms"] = list(row["platforms"])
    host = SimulatedHost(
        name="h",
        buildx_available=True,
        buildx_builders=rows,
        buildx_active_builder="multiarch",
        buildx_disk_usage={"total": "5GB"},
        docker_image_tags={"app:1"},
    )
    assert await BuildxAvailable.process(host) is True
    returned = await BuildxBuilders.process(host)
    assert returned == EXPECTED_BUILDERS
    returned["multiarch"]["platforms"].append("linux/s390x")
    assert host.buildx_builders == rows
    assert await BuildxActiveBuilder.process(host) == "multiarch"
    assert (await BuildxDiskUsage.process(host))["total"] == "5GB"
    assert await _DockerImageTags.process(host) == {"app:1"}
    assert host.ran_shells == []


async def test_empty_seams_are_non_none_and_project_absent_active_builder():
    host = SimulatedHost(name="h")
    assert await BuildxAvailable.process(host) is True
    assert await BuildxBuilders.process(host) == {}
    assert await BuildxActiveBuilder.process(host) is None
    assert (await BuildxDiskUsage.process(host))["total"] == ""
    assert host.ran_shells == []


async def test_elevated_facts_use_separate_stores_and_forward_all_flags():
    host = SimulatedHost(
        name="h",
        elevated_buildx_builders=EXPECTED_BUILDERS,
        elevated_buildx_active_builder="multiarch",
        elevated_docker_image_tags={"app:1"},
        elevated_buildx_disk_usage={"total": "8GB"},
    )
    assert await BuildxBuilders.process(host, sudo=True, su=True, doas=True) == EXPECTED_BUILDERS
    assert await BuildxActiveBuilder.process(host, sudo=True) == "multiarch"
    assert await _DockerImageTags.process(host, sudo=True) == {"app:1"}
    assert (await BuildxDiskUsage.process(host, sudo=True))["total"] == "8GB"
    assert host.buildx_builders == {}
    assert host.ran_shells == []

    canned = CannedPrivilegedHost(BUILDERS_OUTPUT)
    await BuildxBuilders.process(canned, sudo=True, su=True, doas=True)
    assert canned.privileged_shells == [
        (BuildxBuilders.COMMAND, True, True, True)
    ]


@pytest.mark.parametrize("fact_cls", [BuildxAvailable, BuildxBuilders, BuildxActiveBuilder, BuildxDiskUsage])
def test_fact_command_renders_elevated_shell_variants(fact_cls):
    assert fact_cls.command() == fact_cls.COMMAND
    assert fact_cls.command(sudo=True) == f"sudo {fact_cls.COMMAND}"
    assert fact_cls.command(doas=True) == f"doas -n {fact_cls.COMMAND}"
    assert fact_cls.command(su=True) == f"su -c '{fact_cls.COMMAND}'"


# --- SimulatedHost and end-to-end ---------------------------------------------


async def test_builder_and_build_seams_converge_facts():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, buildx.builder, builder="multiarch",
        platforms=("linux/amd64",), bootstrap=False, use=True,
    )
    for command in commands:
        await send_command(host, command)
    assert host.buildx_builders["multiarch"]["status"] == "inactive"
    assert await BuildxActiveBuilder.process(host) == "multiarch"
    ctx, commands = await materialize(host, buildx.builder, builder="multiarch", platforms=("linux/amd64",))
    assert [command.action for command in commands] == ["inspect"]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(host, buildx.builder, builder="multiarch", platforms=("linux/amd64",))
    assert commands == []
    assert not ctx.changed
    ctx, commands = await materialize(host, buildx.build, path="/srv/app", tags=("app:1",), load=True)
    for command in commands:
        await send_command(host, command)
    assert await _DockerImageTags.process(host) == {"app:1"}
    _ctx, commands = await materialize(host, buildx.build, path="/srv/app", tags=("app:1",), load=True)
    assert commands == []


async def test_build_without_load_does_not_invent_local_tags():
    host = SimulatedHost(name="h")
    await send_command(host, BuildxBuildCommand(path=".", tags=("app:1",), push=True))
    assert await _DockerImageTags.process(host) == set()
    _ctx, commands = await materialize(host, buildx.build, path=".", tags=("app:1",), push=True)
    assert commands


async def test_prune_and_remove_seams_clear_fact_state():
    host = SimulatedHost(
        name="h", buildx_builders={"multiarch": dict(EXPECTED_BUILDERS["multiarch"])},
        buildx_active_builder="multiarch",
        buildx_disk_usage={"total": "5GB", "reclaimable": "1GB"},
    )
    await send_command(host, BuildxPruneCommand())
    assert await BuildxDiskUsage.process(host) == {
        "total": "", "reclaimable": "", "shared": "", "private": ""
    }
    await send_command(host, BuildxBuilderCommand(action="remove", builder="multiarch"))
    assert await BuildxBuilders.process(host) == {}
    assert await BuildxActiveBuilder.process(host) is None


async def test_elevated_builder_and_image_stores_are_independent():
    rootless = {"rootless": dict(EXPECTED_BUILDERS["multiarch"], is_default=True)}
    host = SimulatedHost(
        name="h", buildx_builders=rootless, docker_image_tags={"app:1"},
    )
    _ctx, commands = await materialize(
        host, buildx.builder, builder="elevated", _sudo=True,
    )
    for command in commands:
        await send_command(host, command, sudo=True)
    await send_command(host, BuildxBuildCommand(path=".", tags=("app:2",), load=True), sudo=True)
    assert host.buildx_builders == rootless
    assert host.docker_image_tags == {"app:1"}
    assert host.elevated_buildx_active_builder == "elevated"
    assert host.elevated_docker_image_tags == {"app:2"}
    _ctx, commands = await materialize(host, buildx.builder, builder="elevated", _sudo=True)
    assert commands == []


async def test_end_to_end_dry_run_plan_apply_and_noop():
    def deploy(host):
        yield op(
            buildx.builder, name="Provision builder", builder="multiarch", sudo=True
        )
        yield op(
            buildx.build, name="Build image", path="/srv/app",
            tags=("app:1",), builder="multiarch", load=True, sudo=True,
        )

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(inventory, deploy, host_factory=lambda entry: host, dry=True)
    assert report is None
    assert host.elevated_buildx_builders == {}
    planned = plans["h"][0]
    assert planned.changed
    assert format_plan(plans).count("Provision builder") == 1

    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ sudo docker buildx create --name multiarch --driver docker-container --bootstrap" in log
    assert "$ sudo docker buildx use multiarch" in log
    assert "$ sudo docker buildx build --builder multiarch -t app:1 --load /srv/app" in log
    assert host.elevated_buildx_active_builder == "multiarch"
    assert host.elevated_docker_image_tags == {"app:1"}
    _runtimes, plans = await run_prepare([host], deploy)
    assert all(not plan.changed for plan in plans["h"])


async def test_repeated_builder_is_noop_during_apply_not_prepare():
    def deploy(host):
        for _ in range(2):
            yield op(buildx.builder, name="Ensure builder", builder="multiarch")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert [plan.changed for plan in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, False]
    assert len(host.buildx_builders) == 1


# --- Unknown **kwargs absorption ---------------------------------------------


@pytest.mark.parametrize(
    ("operation", "kwargs"),
    [
        (buildx.builder, {"builder": "multiarch"}),
        (buildx.use, {"builder": "multiarch"}),
        (buildx.prune, {}),
        (buildx.build, {"path": "."}),
    ],
)
async def test_operations_absorb_unknown_kwargs(operation, kwargs):
    host = SimulatedHost(name="h", buildx_active_builder="other")
    ctx, commands = await materialize(host, operation, **kwargs, future_option=True)
    assert ctx.changed
    assert commands


# --- Descriptors and exports --------------------------------------------------


def test_descriptors_are_hashable_and_public_exports_are_wired():
    for descriptor in (
        BuildxBuilderCommand(action="create", builder="multiarch"),
        BuildxPruneCommand(),
        BuildxBuildCommand(path="."),
    ):
        name = type(descriptor).__name__
        assert hash(descriptor)
        assert getattr(reemote, name) is type(descriptor)
        assert getattr(buildx, name) is type(descriptor)
        assert name in reemote.__all__
        assert name in buildx.__all__
        assert name in buildx.buildx.__all__
    for name in (
        "BuildxAvailable", "BuildxBuilders", "BuildxActiveBuilder",
        "BuildxDiskUsage", "BuildxBuilder", "BuildxDiskUsageInfo",
    ):
        assert getattr(reemote, name) is getattr(buildx, name)
        assert getattr(buildx, name) is getattr(buildx.buildx, name)
        assert name in reemote.__all__
        assert name in buildx.__all__
        assert name in buildx.buildx.__all__
    for name in ("builder", "use", "prune", "build"):
        assert getattr(buildx, name) is getattr(buildx.buildx, name)
        assert getattr(reemote, name, None) is not getattr(buildx, name)
    assert reemote.buildx is buildx
    assert "buildx" in reemote.modules.__all__
