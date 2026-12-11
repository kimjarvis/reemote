# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline execution and source-drift checks for the Compose deployment article."""

import ast
import hashlib
import importlib
import importlib.util
import inspect
import json
import re
import shlex
import subprocess
import sys
import types
from dataclasses import replace
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, call

import pytest
import yaml

from reemote import Host, InventoryError, OperationRequest, run, validate_inventory
from reemote.commands import WaitTimeoutError
from reemote.core import FactCache, OpContext
from reemote.drivers import command_shell
from reemote.modules.docker_compose_v2 import (
    ComposeCommand,
    ComposeProjects,
    ComposeProjectServices,
    ComposeServiceExecCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "examples/articles/docker_compose_v2"
ARTICLE = ROOT / "docs/articles/docker_compose_v2.md"
NAMES = (
    "compose_article_common",
    "compose_stage",
    "compose_deploy",
    "hello",
    "bootstrap",
    "one_off",
    "remove",
    "rolling",
    "inspect_stack",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
    "persistent host state. The existing-container demonstration mentioned above "
    "belongs to the Alpine walkthrough; here, SSH keeps the application state "
    "between runs."
)


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]

@pytest.fixture(scope="module")
def examples():
    saved_path = sys.path[:]
    saved = {name: sys.modules.pop(name, None) for name in NAMES}
    sys.path.insert(0, str(DIRECTORY))
    try:
        yield {name: importlib.import_module(name) for name in NAMES}
    finally:
        sys.path[:] = saved_path
        for name, module in saved.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


@pytest.fixture(scope="module")
def application():
    spec = importlib.util.spec_from_file_location(
        "compose_article_app", DIRECTORY / "assets/app/app_runtime.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def host():
    return SimulatedHost(name="ubuntu", family="Ubuntu")


async def apply(host, deploy, *, dry=False):
    return await run(
        [{"host": host.name, "family": host.family, "connection": {}}],
        deploy,
        dry=dry,
        host_factory=lambda _entry: host,
    )


async def materialize(host, request):
    ctx = OpContext(
        host=host, facts=FactCache(host, phase="prepare"), sudo=request.sudo.elevates()
    )
    return [
        command async for command in request.func(ctx, *request.args, **request.kwargs)
    ]


def key(common):
    return common.PROJECT_DIRECTORY, common.COMPOSE_FILES, common.PROJECT_NAME


def test_canonical_section_verbatim_with_bridge():
    heading = "## Try the canonical example first"
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    article = ARTICLE.read_text()
    source = alpine.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    copied = article.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    assert copied == source + "\n\n" + BRIDGE
    assert article.startswith("# Deploy applications with docker compose in Python\n")
    intro = article.split("\n## ", 1)[0]
    assert "docker_compose_v2" in intro and "Reemote" in intro
    assert article.split("\n## ", 1)[1].startswith("Try the canonical example first\n")


async def test_canonical_fence_runs_dry_and_apply(monkeypatch):
    source = PYTHON_FENCE.findall(ARTICLE.read_text())[0]
    tree = ast.parse(source)
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    module = types.ModuleType("compose_article_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def simulate(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, dry=dry, host_factory=SimulatedHost.from_inventory
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulate)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not item.remote_files for item in calls[0][1][2])
    for item in calls[1][1][2]:
        assert item.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert (
            item.remote_files["/tmp/reemote-host.txt"]
            == f"written on {item.name}\n".encode()
        )


def test_all_article_excerpts_match_exercised_source(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) >= 7
    for block in blocks[1:]:
        label, code = block.split("\n", 1)
        assert label.startswith("# ") and ".py:" in label
        filename, selected = label[2:].split(": ")
        source = ast.parse((DIRECTORY / filename).read_text())
        functions = {
            node.name: node
            for node in source.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        expected = [ast.dump(functions[name]) for name in selected.split(", ")]
        actual = [ast.dump(node) for node in ast.parse(code).body]
        assert actual == expected, filename
    for name in NAMES:
        assert f"{name}.py" in ARTICLE.read_text()


def test_inventory_is_real_ssh_and_family_filtered(examples, tmp_path):
    common = examples["compose_article_common"]
    inventory = json.loads(
        re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    )
    validate_inventory(inventory)
    assert Host.from_inventory(inventory[0]).family == "Ubuntu"
    assert inventory[0]["connection"]["address"] == "192.168.0.251"
    assert "known_hosts" not in inventory[0]["connection"]
    repository = json.loads((ROOT / "inventory.json").read_text())
    assert common.INVENTORY == [
        item for item in repository if item["family"] == "Ubuntu"
    ]
    path = tmp_path / "inventory.json"
    # An inventory that holds no Ubuntu host is a valid no-op, not an error.
    path.write_text(
        json.dumps([{"host": "alpine", "family": "Alpine", "connection": {}}])
    )
    assert common.load_inventory(path) == []
    inventory[0]["connection"] = {
        "connector": "docker",
        "identifier": "ubuntu:24.04",
        "docker_cmd": "docker",
    }
    path.write_text(json.dumps(inventory))
    with pytest.raises(InventoryError, match="persistent Ubuntu SSH"):
        common.load_inventory(path)


@pytest.mark.parametrize("name", NAMES[1:])
def test_cli_help_never_connects(name):
    result = subprocess.run(
        [sys.executable, str(DIRECTORY / f"{name}.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout
    if name != "inspect_stack":
        assert "--apply" in result.stdout


@pytest.mark.parametrize(
    "name,entry",
    [
        ("hello", "deploy"),
        ("bootstrap", "packages"),
        ("bootstrap", "service"),
        ("compose_stage", "deploy"),
        ("compose_deploy", "deploy"),
        ("one_off", "deploy"),
        ("remove", "deploy"),
    ],
)
def test_requests_use_actual_api_and_family_guards(examples, host, name, entry):
    requests = list(getattr(examples[name], entry)(host))
    assert requests
    for request in requests:
        assert isinstance(request, OperationRequest)
        hash(request)
        assert request.when == (examples["compose_article_common"].is_ubuntu,)
        assert set(request.kwargs) <= set(inspect.signature(request.func).parameters)
        elevated = name != "hello" and request.func.__name__ != "wait_url"
        assert request.sudo.elevates() is elevated


async def test_default_cli_and_common_runner_preview_only(examples, monkeypatch, host):
    common = examples["compose_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    assert not common.parse_args("demo", []).apply
    assert common.parse_args("demo", ["--apply"]).apply
    with pytest.raises(SystemExit):
        common.parse_args("demo", ["--release", "bad\nrelease"], releases=True)
    calls = []

    async def simulated(inventory, deploy, *, dry=False):
        calls.append(dry)
        return await apply(host, deploy, dry=dry)

    monkeypatch.setattr(common, "run", simulated)
    assert await common.execute(examples["hello"].deploy) is None
    assert calls == [True] and not host.remote_files
    await common.execute(examples["hello"].deploy, apply_changes=True)
    assert calls == [True, True, False]
    assert host.remote_files


@pytest.mark.parametrize(
    "name", ["hello", "compose_stage", "compose_deploy", "one_off", "remove"]
)
@pytest.mark.parametrize("apply_changes", [False, True])
async def test_entrypoint_forwards_cli_choices(
    examples, monkeypatch, name, apply_changes
):
    module = examples[name]
    execute = AsyncMock()
    monkeypatch.setattr(module, "execute", execute)
    argv = ["--apply"] if apply_changes else []
    releases = name in ("compose_stage", "compose_deploy")
    if releases:
        argv += ["--release", "v2"]
    await module.main(argv)
    execute.assert_awaited_once()
    assert execute.await_args.kwargs == {"apply_changes": apply_changes}
    deployment = execute.await_args.args[0]
    if releases:
        assert deployment.func is module.deploy
        assert deployment.keywords == {"release": "v2"}
    else:
        assert deployment is module.deploy


async def test_preview_failure_prevents_apply(examples, monkeypatch):
    common = examples["compose_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    runner = AsyncMock(side_effect=RuntimeError("preview failed"))
    monkeypatch.setattr(common, "run", runner)
    with pytest.raises(RuntimeError, match="preview failed"):
        await common.execute(examples["hello"].deploy, apply_changes=True)
    runner.assert_awaited_once_with(
        common.INVENTORY, examples["hello"].deploy, dry=True
    )


async def test_hello_converges_on_persistent_ssh_host(examples, host):
    _, first, _ = await apply(host, examples["hello"].deploy)
    _, second, _ = await apply(host, examples["hello"].deploy)
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)


async def test_bootstrap_packages_and_service_converge_except_refresh(examples, host):
    bootstrap = examples["bootstrap"]
    _, first, _ = await apply(host, bootstrap.packages)
    _, second, _ = await apply(host, bootstrap.packages)
    assert all(entry.changed for entry in first.log)
    assert [entry.changed for entry in second.log] == [True, False]
    assert {"docker.io", "docker-compose-v2", "curl"} <= set(host.apt_packages)
    # Package-to-init-system discovery is not synthesized by SimulatedHost.
    host.services["docker.service"] = "inactive"
    _, first, _ = await apply(host, bootstrap.service)
    _, second, _ = await apply(host, bootstrap.service)
    assert first.log[0].changed and not second.log[0].changed
    assert host.services["docker.service"] == "active"
    assert "docker.service" in host.enabled_services


async def test_bootstrap_waits_for_package_application_before_service(
    examples, monkeypatch
):
    module = examples["bootstrap"]
    execute = AsyncMock()
    monkeypatch.setattr(module, "execute", execute)
    await module.main([])
    assert execute.await_count == 1
    assert execute.await_args.args == (module.packages,)
    execute.reset_mock()
    await module.main(["--apply"])
    assert [call.args[0] for call in execute.await_args_list] == [
        module.packages,
        module.service,
    ]
    assert all(call.kwargs["apply_changes"] for call in execute.await_args_list)


async def test_bootstrap_package_failure_prevents_service_planning(
    examples, monkeypatch
):
    module = examples["bootstrap"]
    execute = AsyncMock(side_effect=RuntimeError("package install failed"))
    monkeypatch.setattr(module, "execute", execute)
    with pytest.raises(RuntimeError, match="package install failed"):
        await module.main(["--apply"])
    execute.assert_awaited_once_with(module.packages, apply_changes=True)


async def test_stage_installs_all_assets_and_protected_env_and_converges(
    examples, host
):
    stage = examples["compose_stage"]
    common = examples["compose_article_common"]
    _, first, _ = await apply(host, stage.deploy)
    _, second, _ = await apply(host, stage.deploy)
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    for name, content in stage.ASSETS:
        path = f"{common.PROJECT_DIRECTORY}/{name}"
        assert host.remote_files[path] == content.encode()
        assert host.file_stats[path]["user"] == "root"
        assert host.file_stats[path]["mode"] == 644
    path = common.PROJECT_DIRECTORY + "/.env"
    assert host.remote_files[path] == b"APP_RELEASE=v1\nAPP_ENV=production\n"
    assert host.file_stats[path]["mode"] == 600
    assert host.directory_stats[common.PROJECT_DIRECTORY]["mode"] == 750
    assert set(stage.ASSET_NAMES) == {
        item.relative_to(stage.ASSET_DIRECTORY).as_posix()
        for item in stage.ASSET_DIRECTORY.rglob("*")
        if item.is_file() and "__pycache__" not in item.parts
    }


async def test_update_then_rollback_changes_only_environment(examples, host):
    stage = examples["compose_stage"]
    await apply(host, stage.deploy)
    for release in ("v2", "v1"):
        deploy = partial(stage.deploy, release=release)
        _, changed, _ = await apply(host, deploy)
        _, repeat, _ = await apply(host, deploy)
        assert [entry.name for entry in changed.log if entry.changed] == [
            "Stage protected application environment"
        ]
        assert not any(entry.changed for entry in repeat.log)


async def test_full_deploy_previews_without_mutation_and_reports_stateless_steps(
    examples, host
):
    common = examples["compose_article_common"]
    deploy = examples["compose_deploy"].deploy
    _, report, _ = await apply(host, deploy, dry=True)
    assert report is None and not host.remote_files
    assert not host.elevated_docker_compose_projects
    # This seam models the post-start endpoint, not Docker or an actual build.
    host.http_endpoints[common.HEALTH_URL] = {
        "status": 200,
        "body": '{"release": "v1"}',
    }
    await apply(host, deploy)
    _, repeat, _ = await apply(host, deploy)
    assert len(repeat.log) == 12
    assert [entry.changed for entry in repeat.log] == [False] * 9 + [True] * 3
    assert [entry.name for entry in repeat.log if entry.changed] == [
        "Build the application image",
        "Reconcile the application stack",
        "Verify the release through the reverse proxy",
    ]
    assert host.elevated_docker_compose_projects[0]["Name"] == common.PROJECT_NAME
    assert host.docker_compose_projects == []
    requests = list(deploy(host))
    build = (await materialize(host, requests[-3]))[0]
    up = (await materialize(host, requests[-2]))[0]
    assert isinstance(build, ComposeCommand) and build.action == "build"
    assert up.action == "up" and up.pull == "missing" and not up.force_recreate
    assert build.files == up.files == common.COMPOSE_FILES
    assert all(Path(path).is_absolute() for path in common.COMPOSE_FILES)
    assert " ".join(f"-f {path}" for path in common.COMPOSE_FILES) in up.shell()


@pytest.mark.parametrize(
    "status,body", [(503, '{"release": "v1"}'), (200, '{"release": "v2"}')]
)
async def test_readiness_rejects_bad_status_or_wrong_release(
    examples, host, status, body
):
    common = examples["compose_article_common"]
    host.http_endpoints[common.HEALTH_URL] = {"status": status, "body": body}
    request = list(examples["compose_deploy"].deploy(host))[-1]
    wait = (await materialize(host, request))[0]
    with pytest.raises(WaitTimeoutError):
        await replace(wait, timeout=0).wait(host)


async def test_one_off_is_argv_based_no_deps_and_always_reported(examples, host):
    (request,) = examples["one_off"].deploy(host)
    command = (await materialize(host, request))[0]
    assert isinstance(command, ComposeServiceExecCommand)
    assert command.no_deps and command.service == "web"
    assert command.command[:2] == ("python", "-c")
    assert "run --rm --no-deps web python -c" in command.shell()
    for _ in range(2):
        _, report, _ = await apply(host, examples["one_off"].deploy)
        assert report.log[0].changed


@pytest.mark.parametrize("presence", ["running", "stopped", "project-only", "absent"])
async def test_down_uses_updated_presence_gate_and_preserves_other_projects(
    examples, host, presence
):
    common = examples["compose_article_common"]
    host.elevated_docker_compose_projects = [{"Name": "unrelated"}]
    if presence != "absent":
        host.elevated_docker_compose_projects.append({"Name": common.PROJECT_NAME})
    if presence in ("running", "stopped"):
        host.elevated_docker_compose_services[key(common)] = [
            {
                "Service": "web",
                "State": "running" if presence == "running" else "exited",
            }
        ]
    deploy = examples["remove"].deploy
    (request,) = deploy(host)
    assert request.kwargs["remove_volumes"] is False
    commands = await materialize(host, request)
    assert all("-v" not in command.shell().split() for command in commands)
    _, first, _ = await apply(host, deploy)
    _, second, _ = await apply(host, deploy)
    assert first.log[0].changed is (presence != "absent")
    assert not second.log[0].changed
    assert host.elevated_docker_compose_projects == [{"Name": "unrelated"}]
    assert await materialize(host, request) == []


@pytest.mark.parametrize("row_count", [1, 3], ids=["single-object", "ndjson"])
async def test_removal_gates_on_service_rows_of_either_json_shape(
    examples, monkeypatch, row_count
):
    common = examples["compose_article_common"]
    host = Host(name="ubuntu", family="Ubuntu")
    services = "\n".join(
        json.dumps({"Service": name, "State": "running", "Health": "healthy"})
        for name in ("web", "redis", "proxy")[:row_count]
    )
    transport = AsyncMock(
        side_effect=[
            types.SimpleNamespace(stdout=output, stderr="", exit_status=0)
            for output in (services, "", '[{"Name":"unrelated"}]')
        ]
    )
    monkeypatch.setattr(host, "run_shell_privileged_result", transport)
    monkeypatch.setattr(
        host, "run_shell", AsyncMock(side_effect=AssertionError("unprivileged read"))
    )
    (request,) = examples["remove"].deploy(host)
    # Use real fact transport/parsing, not the simulator's already-parsed rows.
    for present in (True, False):
        ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"), sudo=True)
        commands = [command async for command in request.func(ctx, **request.kwargs)]
        assert ctx.changed is present
        assert len(commands) == int(present)
        if present:
            command = commands[0]
            assert command.action == "down" and not command.remove_volumes
            assert command.project_directory == common.PROJECT_DIRECTORY
            assert command.project_name == common.PROJECT_NAME
            assert command.files == common.COMPOSE_FILES
            assert "-v" not in command.shell().split()
        else:
            assert "already absent" in ctx.reason
    # The single-object/NDJSON service rows gate removal directly on the first
    # read; only the empty second read falls back to the project list, which
    # shows no such project.
    assert transport.await_args_list == [
        call(
            ComposeProjectServices.command(*key(common)),
            sudo=True,
            su=False,
            doas=False,
        ),
        call(
            ComposeProjectServices.command(*key(common)),
            sudo=True,
            su=False,
            doas=False,
        ),
        call(ComposeProjects.command(), sudo=True, su=False, doas=False),
    ]


async def test_rollout_is_serial_and_stops_before_next_host_on_failure(
    examples, monkeypatch
):
    rolling = examples["rolling"]
    monkeypatch.setattr(rolling, "INVENTORY", [{"host": "a"}, {"host": "b"}])
    calls = []

    async def execute(deploy, *, inventory, apply_changes):
        calls.append((inventory[0]["host"], deploy.keywords["release"], apply_changes))
        if apply_changes:
            raise RuntimeError("health check failed")

    monkeypatch.setattr(rolling, "execute", execute)
    await rolling.rollout(release="v2")
    assert calls == [("a", "v2", False), ("b", "v2", False)]
    calls.clear()
    with pytest.raises(RuntimeError, match="health check failed"):
        await rolling.rollout(release="v2", apply_changes=True)
    assert calls == [("a", "v2", True)]


@pytest.mark.parametrize(
    "output", ["", '[{"ID":"abc"}]', '{"ID":"abc"}', '{"ID":"abc"}\n{"ID":"def"}']
)
async def test_inspection_preserves_cli_output_hashes_config_and_closes(
    examples, monkeypatch, capsys, host, output
):
    module = examples["inspect_stack"]
    common = examples["compose_article_common"]
    host.elevated_docker_compose_version = "2.39.1"
    secret_config = "services:\n  web:\n    environment:\n      TOKEN: do-not-print\n"
    host.elevated_docker_compose_rendered_configs[key(common)] = secret_config
    host.shell_results[command_shell(module.INSPECT_COMMAND, sudo=True)] = {
        "exit_status": 0,
        "stdout": output,
        "stderr": "",
    }
    monkeypatch.setattr(module, "INVENTORY", [{"host": host.name}])
    monkeypatch.setattr(
        module, "Host", types.SimpleNamespace(from_inventory=lambda _entry: host)
    )
    close = AsyncMock(wraps=host.aclose)
    monkeypatch.setattr(host, "aclose", close)
    await module.main([])
    text = capsys.readouterr().out
    assert output in text
    assert "2.39.1" in text
    assert hashlib.sha256(secret_config.encode()).hexdigest() in text
    assert "do-not-print" not in text
    assert close.await_count == 2


async def test_inspection_rejects_validation_failure_and_cleans_up(
    examples, monkeypatch, host
):
    module = examples["inspect_stack"]
    host.shell_results[command_shell(module.INSPECT_COMMAND, sudo=True)] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "bad YAML",
    }
    monkeypatch.setattr(module, "INVENTORY", [{"host": host.name}])
    monkeypatch.setattr(
        module, "Host", types.SimpleNamespace(from_inventory=lambda _entry: host)
    )
    close = AsyncMock(wraps=host.aclose)
    monkeypatch.setattr(host, "aclose", close)
    with pytest.raises(RuntimeError, match="validation or inspection failed") as excinfo:
        await module.main([])
    # The host's stderr is surfaced so the row is diagnosable (issue 125, finding 20).
    assert "bad YAML" in str(excinfo.value)
    assert close.await_count == 2


@pytest.mark.parametrize("missing", ["version", "configuration"])
async def test_inspection_rejects_missing_facts_and_closes(
    examples, monkeypatch, host, missing
):
    module = examples["inspect_stack"]
    common = examples["compose_article_common"]
    host.elevated_docker_compose_version = None if missing == "version" else "2.40.3"
    # A None version seam falls through to the real parser; supply empty CLI output.
    host.shell_results[command_shell("docker compose version", sudo=True)] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    host.elevated_docker_compose_rendered_configs[key(common)] = (
        None if missing == "configuration" else "services: {}\n"
    )
    host.shell_results[command_shell(module.INSPECT_COMMAND, sudo=True)] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    monkeypatch.setattr(module, "INVENTORY", [{"host": host.name}])
    monkeypatch.setattr(
        module, "Host", types.SimpleNamespace(from_inventory=lambda _entry: host)
    )
    close = AsyncMock(wraps=host.aclose)
    monkeypatch.setattr(host, "aclose", close)
    with pytest.raises(RuntimeError, match="missing Compose version or configuration"):
        await module.main([])
    assert close.await_count == 2


def test_inspection_validates_before_listing_under_one_privileged_shell(examples):
    module = examples["inspect_stack"]
    common = examples["compose_article_common"]
    shell, option, body = shlex.split(module.INSPECT_COMMAND)
    assert (shell, option) == ("sh", "-c")
    validate, listing = body.split(" && ")
    prefix = [
        "docker",
        "compose",
        "--project-directory",
        common.PROJECT_DIRECTORY,
        "--project-name",
        common.PROJECT_NAME,
        "-f",
        common.COMPOSE_FILES[0],
        "-f",
        common.COMPOSE_FILES[1],
    ]
    assert shlex.split(validate) == [*prefix, "config", "--quiet"]
    assert shlex.split(listing) == [*prefix, "ps", "--all", "--format", "json"]
    assert command_shell(module.INSPECT_COMMAND, sudo=True).startswith("sudo sh -c ")


def test_assets_form_complete_private_persistent_application():
    base = yaml.safe_load((DIRECTORY / "assets/compose.yaml").read_text())
    overlay = yaml.safe_load((DIRECTORY / "assets/compose.production.yaml").read_text())
    services = base["services"]
    assert set(services) == {"web", "redis", "proxy"}
    assert all("healthcheck" in service for service in services.values())
    assert not any("ports" in service for service in services.values())
    assert overlay["services"]["proxy"]["ports"] == ["127.0.0.1:18080:80"]
    assert services["web"]["depends_on"]["redis"]["condition"] == "service_healthy"
    assert services["proxy"]["depends_on"]["web"]["condition"] == "service_healthy"
    assert services["redis"]["volumes"] == ["redis_data:/data"]
    assert services["redis"]["command"] == ["redis-server", "--appendonly", "yes"]
    assert "redis_data" in base["volumes"]
    dockerfile = (DIRECTORY / "assets/app/Dockerfile").read_text()
    assert "USER 10001:10001" in dockerfile
    assert "COPY . ." not in dockerfile
    nginx = (DIRECTORY / "assets/nginx.conf").read_text()
    assert "set $backend http://web:8000;" in nginx
    assert "proxy_pass $backend;" in nginx
    assert "resolver 127.0.0.11 valid=5s ipv6=off;" in nginx


def test_counter_health_and_failure_behavior(application):
    module = application

    class Cache:
        hits = 0

        def ping(self):
            return True

        def incr(self, key):
            assert key == "hits"
            self.hits += 1
            return self.hits

    cache = Cache()
    status, body = module.response("/health", cache, "v1", "production")
    assert status == 200 and body["release"] == "v1" and cache.hits == 0
    assert module.response("/", cache, "v1", "production")[1]["hits"] == 1
    assert module.response("/", cache, "v2", "production")[1]["hits"] == 2
    assert module.response("/missing", cache, "v1", "production")[0] == 404

    class BrokenCache:
        def ping(self):
            raise OSError("private backend details")

    status, body = module.response("/health", BrokenCache(), "v1", "production")
    assert status == 503 and "private" not in json.dumps(body)


@pytest.mark.parametrize(
    "path,failure,status",
    [
        ("/health", None, 200),
        ("/", None, 200),
        ("/missing", None, 404),
        ("/health", "ping", 503),
        ("/", "incr", 503),
    ],
)
def test_application_http_handler_serializes_responses(
    application, path, failure, status
):
    cache = Mock()
    cache.incr.return_value = 7
    if failure:
        getattr(cache, failure).side_effect = RuntimeError("private backend details")
    output = BytesIO()
    connection = types.SimpleNamespace(
        makefile=lambda *_args: BytesIO(f"GET {path} HTTP/1.0\r\n\r\n".encode()),
        sendall=output.write,
    )
    handler = application.make_handler(cache, "v1", "production", (RuntimeError,))
    handler(connection, ("127.0.0.1", 12345), None)
    headers, body = output.getvalue().split(b"\r\n\r\n", 1)
    assert headers.startswith(f"HTTP/1.0 {status} ".encode())
    assert b"Content-Type: application/json\r\n" in headers
    assert f"Content-Length: {len(body)}".encode() in headers
    assert body.endswith(b"\n") and b"private" not in body
    payload = json.loads(body)
    if status == 200:
        assert payload["release"] == "v1" and payload["environment"] == "production"
        if path == "/":
            assert payload["hits"] == 7
            cache.incr.assert_called_once_with("hits")
        else:
            assert "hits" not in payload
            cache.incr.assert_not_called()
    elif status == 503:
        assert payload == {"status": "unavailable", "release": "v1"}
    else:
        cache.ping.assert_not_called()
        cache.incr.assert_not_called()


def test_application_entrypoint_wires_redis_errors_and_server(application, monkeypatch):
    class RedisError(Exception):
        pass

    cache = Mock()
    cache.ping.side_effect = RedisError("private backend details")
    redis = types.SimpleNamespace(Redis=Mock(return_value=cache), RedisError=RedisError)
    monkeypatch.setitem(sys.modules, "redis", redis)
    monkeypatch.setenv("APP_RELEASE", "v2")
    monkeypatch.setenv("APP_ENV", "production")
    factory = MagicMock()
    monkeypatch.setattr(application, "ThreadingHTTPServer", factory)
    handler = Mock(wraps=application.make_handler)
    monkeypatch.setattr(application, "make_handler", handler)
    application.main()
    redis.Redis.assert_called_once_with(
        host="redis", socket_timeout=2, socket_connect_timeout=2
    )
    handler.assert_called_once_with(cache, "v2", "production", (RedisError,))
    assert factory.call_args.args[0] == ("0.0.0.0", 8000)
    factory.return_value.__enter__.return_value.serve_forever.assert_called_once_with()
    factory.return_value.__exit__.assert_called_once()


async def test_documented_cli_sequence_replays_on_one_persistent_host(
    examples, monkeypatch, host
):
    common = examples["compose_article_common"]
    inspection = examples["inspect_stack"]
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    monkeypatch.setattr(common, "INVENTORY", inventory)
    monkeypatch.setattr(examples["rolling"], "INVENTORY", inventory)
    monkeypatch.setattr(inspection, "INVENTORY", inventory)
    monkeypatch.setattr(
        inspection, "Host", types.SimpleNamespace(from_inventory=lambda _entry: host)
    )
    # inspect_stack awaits the docker_compose_v2 namespace's provisioner, which
    # drives its own ``run`` (not the simulated ``common.run``). This sequence
    # already installed the engine via the documented bootstrap command, so the
    # prerequisite is neutralized here -- provisioning is covered in its own tests.
    monkeypatch.setattr(inspection, "provision_docker_compose_v2", AsyncMock())
    host.elevated_docker_compose_version = "2.39.1"
    releases = []
    reports = []

    async def simulated_run(targets, deploy, *, dry=False):
        assert targets == inventory
        requests = list(deploy(host))
        waits = [request for request in requests if request.func.__name__ == "wait_url"]
        if waits:
            # Only the network response is simulated; staging and project state
            # must be established by the actual documented commands below.
            release = json.loads("{" + waits[0].kwargs["contains"] + "}")["release"]
            host.http_endpoints[common.HEALTH_URL] = {
                "status": 200,
                "body": json.dumps({"release": release}),
            }
        if any(request.func.__name__ == "service_exec" for request in requests):
            assert host.elevated_docker_compose_projects
            assert common.PROJECT_DIRECTORY + "/.env" in host.remote_files
        before = host.remote_files.copy()
        result = await run(targets, deploy, dry=dry, host_factory=lambda _entry: host)
        if dry:
            assert host.remote_files == before
        else:
            reports.append(result[1])
            if waits:
                releases.append(release)
                assert host.remote_files[common.PROJECT_DIRECTORY + "/.env"] == (
                    f"APP_RELEASE={release}\nAPP_ENV=production\n".encode()
                )
            # SimulatedHost does not discover systemd units from package installs.
            if "docker.io" in host.apt_packages:
                host.services.setdefault("docker.service", "inactive")
        return result

    monkeypatch.setattr(common, "run", simulated_run)
    commands = re.findall(
        r"^uv run python examples/articles/docker_compose_v2/(\w+)\.py(.*)$",
        ARTICLE.read_text(),
        re.MULTILINE,
    )
    assert {name for name, _args in commands} == set(NAMES) - {"compose_article_common"}
    for name, arguments in commands:
        if name == "inspect_stack":
            assert "docker.io" in host.apt_packages
            path = common.PROJECT_DIRECTORY + "/compose.yaml"
            assert path in host.remote_files
            host.elevated_docker_compose_rendered_configs[key(common)] = (
                host.remote_files[path].decode()
            )
            host.shell_results[command_shell(inspection.INSPECT_COMMAND, sudo=True)] = {
                "exit_status": 0,
                "stdout": json.dumps(host.elevated_docker_compose_projects),
                "stderr": "",
            }
        await examples[name].main(shlex.split(arguments))
    assert releases == ["v1", "v1", "v2", "v1", "v2", "v1"]
    assert host.elevated_docker_compose_projects[0]["Name"] == common.PROJECT_NAME
    assert host.remote_files[common.PROJECT_DIRECTORY + "/.env"] == (
        b"APP_RELEASE=v1\nAPP_ENV=production\n"
    )
    removals = [
        report
        for report in reports
        if report.log[0].name == "Remove the article stack but retain its data"
    ]
    assert len(removals) == 2
    assert removals[0].log[0].changed
    assert not removals[1].log[0].changed
    # Returning from the last v2 release changes only .env among staged files.
    assert [entry.changed for entry in reports[-1].log] == [False] * 8 + [True] * 4


def test_article_links_navigation_and_configuration_fences():
    text = ARTICLE.read_text()
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if target.startswith("../"):
            assert (ARTICLE.parent / target.split("#", 1)[0]).is_file(), target
    config = yaml.safe_load((ROOT / "mkdocs.yml").read_text())
    articles = [entry["Articles"] for entry in config["nav"] if "Articles" in entry]
    assert len(articles) == 1

    def leaves(entries):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for label, value in entry.items():
                if isinstance(value, list):
                    yield from leaves(value)
                else:
                    yield {label: value}

    assert list(leaves(articles[0])).count({"Docker Compose": "articles/docker_compose_v2.md"}) == 1
    assert text.index("## Inventory for persistent Ubuntu hosts") < text.index(
        "## Indexed runnable examples"
    )
    assert text.rsplit("\n## ", 1)[1].startswith("Implementation summary\n")
    assert "## Verified Ubuntu SSH run" in text
    assert "do not reproduce the separate live run" in text
    for language, name in (
        ("yaml", "compose.yaml"),
        ("yaml", "compose.production.yaml"),
        ("nginx", "nginx.conf"),
    ):
        matches = re.findall(
            rf"```{language}\n# {re.escape(name)}\n(.*?)\n```", text, re.DOTALL
        )
        assert matches == [(DIRECTORY / "assets" / name).read_text().strip()]
    for block in re.findall(r"```bash\n(.*?)\n```", text, re.DOTALL):
        checked = subprocess.run(
            ["bash", "-n"], input=block, capture_output=True, text=True, check=False
        )
        assert checked.returncode == 0, checked.stderr
