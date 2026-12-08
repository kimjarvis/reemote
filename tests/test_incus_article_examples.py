# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute every Incus article example offline against persistent hosts."""

import ast
import copy
import importlib
import inspect
import json
import re
import shlex
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from reemote import CommandError, Host, Shell, run, validate_inventory
from reemote.modules.apt.apt import AptInstallCommand
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.incus.incus import (
    IncusInitCommand,
    IncusLaunchCommand,
    IncusNetworkCreateCommand,
    IncusProfileCreateCommand,
    IncusProfileDeviceAddCommand,
    IncusSetCommand,
    IncusStateCommand,
    IncusStorageCreateCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/incus.md"
EXAMPLES = ROOT / "examples/articles/incus"
NAMES = (
    "incus_article_common",
    "incus_hello",
    "incus_bootstrap",
    "incus_pools",
    "incus_network",
    "incus_profile",
    "incus_instances",
    "incus_power",
    "incus_inspect",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)


def distro():
    return {
        "name": "Ubuntu",
        "family": "Ubuntu",
        "major": 24,
        "minor": 4,
        "release_meta": {"ID": "ubuntu"},
    }


@pytest.fixture(scope="module")
def examples():
    old_path = sys.path[:]
    saved = {name: sys.modules.pop(name, None) for name in NAMES}
    sys.path.insert(0, str(EXAMPLES))
    try:
        yield {name: importlib.import_module(name) for name in NAMES}
    finally:
        sys.path[:] = old_path
        for name, module in saved.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


@pytest.fixture
def inventory():
    block = re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)
    return json.loads(block[1])


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    commands = []
    actions = []
    bootstrap = examples["incus_bootstrap"]

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            return super().execute_command(cmd, **kwargs)

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        host.linux_distribution = distro()
        monkeypatch.setattr(host, "aclose", AsyncMock())

    async def shell(host, command, *, sudo=False, **kwargs):
        # Model the raw incus CLI calls the bootstrap's probe and init run
        # outside the deploy: their outcomes depend on the installed package
        # and the simulated daemon state, exactly like the real CLI.
        actions.append((host.name, command, sudo))
        store = host._incus_store
        installed = bootstrap.PACKAGE in host.apt_packages
        if command == bootstrap.PROBE_COMMAND:
            if not installed:
                return {
                    "stdout": "",
                    "stderr": "incus: command not found",
                    "exit_status": 127,
                }
            pools = sorted(store("storage_pools", sudo))
            return {"stdout": json.dumps(pools), "stderr": "", "exit_status": 0}
        if command == bootstrap.INIT_COMMAND:
            if not installed:
                return {
                    "stdout": "",
                    "stderr": "incus: command not found",
                    "exit_status": 127,
                }
            if not store("storage_pools", sudo):
                store("storage_pools", sudo)["default"] = {
                    "name": "default",
                    "driver": "dir",
                    "status": "Created",
                    "state": "Ready",
                    "config": {},
                    "locations": [],
                    "used_by": [],
                }
            store("profiles", sudo).setdefault(
                "default",
                {
                    "name": "default",
                    "description": "",
                    "config": {},
                    "devices": {},
                    "used_by": [],
                },
            )
            return {"stdout": "", "stderr": "", "exit_status": 0}
        raise AssertionError(f"unexpected shell command: {command}")

    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        calls.append((dry, result))
        return result

    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "run", driver)
    monkeypatch.setattr(Shell, "process", shell)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(bootstrap, "Host", factory)
    monkeypatch.setattr(examples["incus_inspect"], "Host", factory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        actions=actions,
        calls=calls,
        inventory=inventory,
        path=path,
        common=common,
    )


async def invoke(examples, fleet, name, *args):
    argv = ["--inventory", str(fleet.path), *args]
    return await examples[name].main(argv)


async def replay(examples, fleet, marker):
    tail = ARTICLE.read_text().split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    for line in block.splitlines():
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"]
        argv = command[4:]
        if "--inventory" in argv:
            argv[argv.index("--inventory") + 1] = str(fleet.path)
        else:
            argv += ["--inventory", str(fleet.path)]
        await examples[Path(command[3]).stem].main(argv)


def test_canonical_copy_structure_and_navigation():
    heading = "## Try the canonical example first"
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    canonical = alpine.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    text = ARTICLE.read_text()
    copied = text.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    bridge = (
        "Unlike the throwaway-container quickstart, the migration examples below reuse "
        "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
        "persistent host state. The existing-container demonstration mentioned above "
        "belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); here we use "
        "SSH throughout."
    )
    assert copied == canonical + "\n\n" + bridge
    assert text.startswith("# Managing Incus with Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "Incus is" in intro and "Reemote is" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert text.index("## Inventory") < text.index("## Runnable example index")
    assert text.index("## Runnable example index") < text.index("## Implementation")
    assert text.rsplit("\n## ", 1)[-1].startswith("Implementation summary")
    assert "Incus: articles/incus.md" in (ROOT / "mkdocs.yml").read_text()


async def test_canonical_python_executes_and_matches_transcript(monkeypatch, capsys):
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
    module = types.ModuleType("incus_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert host.remote_files["/tmp/reemote-host.txt"] == (
            f"written on {host.name}\n".encode()
        )
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


def test_all_inline_python_matches_examples(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == 2
    for block in blocks:
        ast.parse(block)
    source = inspect.getsource(examples["incus_instances"].deploy).strip()
    assert blocks[1].split("\n", 1)[1] == source


@pytest.mark.parametrize("name", NAMES[1:])
def test_every_example_is_indexed_and_direct_cli_help_works(name, tmp_path):
    assert f"[`{name}.py`]" in ARTICLE.read_text()
    assert name not in sys.stdlib_module_names
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout


def test_article_links_and_sources():
    text = ARTICLE.read_text()
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for target in (
        "linuxcontainers.org/incus/introduction/",
        "stgraber.org/2023-10-11/introducing-incus/",
        "linuxcontainers.org/incus/docs/main/tutorial/first_steps/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/incus.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("stephane", "robert", "monotux"):
        assert credit not in lowered


def test_inventory_selection_uses_ubuntu_family(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert all(entry["family"] == "Ubuntu" for entry in inventory)
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    common = examples[NAMES[0]]
    path = tmp_path / "inventory.json"
    other = {"host": "not-selected", "family": "RedHat", "connection": {}}
    path.write_text(json.dumps([*inventory, other]))
    assert common.load_inventory(path) == inventory
    assert common.is_ubuntu(Host(name="h", family="Ubuntu"))
    assert not common.is_ubuntu(Host(name="h", family="RedHat"))
    # An inventory with no Ubuntu host is a valid no-op, not an error.
    path.write_text(json.dumps([other]))
    assert common.load_inventory(path) == []
    inventory[0]["connection"] = {
        "connector": "docker",
        "identifier": "ubuntu:24.04",
        "docker_cmd": "podman",
    }
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


EXPECTED_FIRST = {
    "incus_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "incus_pools": (IncusStorageCreateCommand,),
    "incus_network": (IncusNetworkCreateCommand,),
    "incus_profile": (
        IncusProfileCreateCommand,
        IncusSetCommand,
        IncusSetCommand,
        IncusProfileDeviceAddCommand,
    ),
    "incus_instances": (IncusLaunchCommand, IncusInitCommand),
}


@pytest.mark.parametrize("name", tuple(EXPECTED_FIRST))
async def test_deploys_preview_apply_and_converge(examples, fleet, name):
    module = examples[name]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert requests == list(module.deploy(host))
    for request in requests:
        hash(request)
        assert request.when == (fleet.common.is_ubuntu,)
        assert request.sudo.elevates() is (name != "incus_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert not host.elevated_incus_instances
    assert not host.elevated_incus_storage_pools
    await invoke(examples, fleet, name, "--apply")
    sent = tuple(type(cmd) for _, cmd in fleet.commands)
    assert sent == EXPECTED_FIRST[name]
    if name == "incus_hello":
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_pool_network_and_profile_land_in_daemon_state(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    for name in ("incus_pools", "incus_network", "incus_profile"):
        await invoke(examples, fleet, name, "--apply")
    pool = host.elevated_incus_storage_pools["fast"]
    assert pool["driver"] == "dir"
    network = host.elevated_incus_networks["labbr0"]
    assert network["type"] == "bridge"
    assert network["config"]["ipv4.address"] == "10.130.0.1/24"
    assert network["config"]["ipv4.nat"] == "true"
    assert network["config"]["ipv6.address"] == "none"
    profile = host.elevated_incus_profiles["web"]
    assert profile["config"] == {"limits.cpu": "2", "user.managed_by": "reemote"}
    assert profile["devices"]["eth0"] == {"type": "nic", "network": "labbr0"}


async def test_instances_record_profiles_and_power_state(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "incus_profile", "--apply")
    await invoke(examples, fleet, "incus_instances", "--apply")
    web = host.elevated_incus_instances["web01"]
    batch = host.elevated_incus_instances["batch01"]
    assert web["status"] == "Running"
    assert batch["status"] == "Stopped"
    assert web["profiles"] == ["default", "web"]
    assert web["config"] == {"limits.memory": "1GiB"}
    assert batch["config"] == {"user.note": "created stopped"}
    # Profile expansion is visible in the facts the next read returns.
    assert web["expanded_devices"]["eth0"]["network"] == "labbr0"
    assert web["expanded_config"]["limits.cpu"] == "2"


@pytest.mark.parametrize(
    "name", ("incus_hello", "incus_bootstrap", *tuple(EXPECTED_FIRST)[1:])
)
async def test_off_family_hosts_are_not_mutated(examples, name):
    host = SimulatedHost(name="off", family="RedHat")
    _, report, _ = await run(
        [{"host": "off", "family": "RedHat", "connection": {}}],
        examples[name].deploy,
        host_factory=lambda _: host,
    )
    assert not host.remote_files
    assert not host.apt_packages
    assert not host.elevated_incus_instances
    assert not any(entry.changed for entry in report.log)


async def test_bootstrap_preview_never_touches_the_daemon(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "incus_bootstrap")
    assert not fleet.commands
    assert not fleet.actions
    assert not host.apt_packages
    assert not host.elevated_incus_storage_pools


async def test_bootstrap_installs_then_initializes_once(examples, fleet, capsys):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "incus_bootstrap", "--apply")
    assert "incus" in host.apt_packages
    assert any(isinstance(cmd, AptInstallCommand) for _, cmd in fleet.commands)
    assert [command for _, command, _ in fleet.actions] == [
        examples["incus_bootstrap"].PROBE_COMMAND,
        examples["incus_bootstrap"].INIT_COMMAND,
    ]
    assert all(sudo for _, _, sudo in fleet.actions)
    assert "default" in host.elevated_incus_storage_pools
    assert "default" in host.elevated_incus_profiles
    capsys.readouterr()
    fleet.commands.clear()
    fleet.actions.clear()
    await invoke(examples, fleet, "incus_bootstrap", "--apply")
    assert not fleet.commands
    assert [command for _, command, _ in fleet.actions] == [
        examples["incus_bootstrap"].PROBE_COMMAND
    ]
    assert "already initialized" in capsys.readouterr().out


async def test_bootstrap_initializes_a_preinstalled_fresh_daemon(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    host.apt_packages["incus"] = ["6.0.0"]
    await invoke(examples, fleet, "incus_bootstrap", "--apply")
    assert not any(
        isinstance(cmd, IncusStorageCreateCommand) for _, cmd in fleet.commands
    )
    assert examples["incus_bootstrap"].INIT_COMMAND in [
        command for _, command, _ in fleet.actions
    ]
    assert "default" in host.elevated_incus_storage_pools


async def test_bootstrap_reports_failed_initialization(examples, fleet):
    # Calling initialize() directly with no package installed models a host
    # where both the probe and the init action fail: the failure is raised.
    with pytest.raises(RuntimeError, match="incus admin init failed"):
        await examples["incus_bootstrap"].initialize(fleet.inventory)


async def test_power_actions_converge_and_instances_reclaim(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "incus_instances", "--apply")
    fleet.commands.clear()
    for action in ("stop", "start"):
        await invoke(examples, fleet, "incus_power", action)
    assert not fleet.commands
    for action, expected in (("stop", "Stopped"), ("start", "Running")):
        await invoke(examples, fleet, "incus_power", action, "--apply")
        assert host.elevated_incus_instances["web01"]["status"] == expected
        assert [
            cmd.action for _, cmd in fleet.commands if isinstance(cmd, IncusStateCommand)
        ] == ["stop" if action == "stop" else "start"]
        fleet.commands.clear()
        await invoke(examples, fleet, "incus_power", action, "--apply")
        assert not fleet.commands
    await invoke(examples, fleet, "incus_power", "stop", "--apply")
    fleet.commands.clear()
    # The instances deploy owns the desired state: it starts web01 again.
    await invoke(examples, fleet, "incus_instances", "--apply")
    assert host.elevated_incus_instances["web01"]["status"] == "Running"
    assert any(isinstance(cmd, IncusStateCommand) for _, cmd in fleet.commands)
    with pytest.raises(ValueError, match="unsupported action"):
        examples["incus_power"].build_deploy("restart")


async def test_inspection_reads_all_facts_and_passes_check(examples, fleet):
    for name in ("incus_pools", "incus_network", "incus_profile", "incus_instances"):
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    result = await invoke(examples, fleet, "incus_inspect", "--check")
    assert set(result) == set(fleet.hosts)
    row = result[next(iter(fleet.hosts))]
    assert row["pools"] == ["fast"]
    assert row["networks"] == ["labbr0"]
    assert row["profiles"] == ["web"]
    assert row["instances"] == {"batch01": "stopped", "web01": "running"}
    assert examples["incus_inspect"].lab_is_complete(result)
    assert all(host.aclose.await_count >= 1 for host in fleet.hosts.values())
    assert not fleet.commands


async def test_inspection_empty_daemon_fails_check_only(examples, fleet):
    result = await invoke(examples, fleet, "incus_inspect")
    assert all(
        row == {"instances": {}, "pools": [], "networks": [], "profiles": []}
        for row in result.values()
    )
    assert not examples["incus_inspect"].lab_is_complete(result)
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "incus_inspect", "--check")
    assert exc.value.code == 1


async def test_inspection_closes_connections_on_error(examples, fleet, monkeypatch):
    module = examples["incus_inspect"]
    monkeypatch.setattr(
        module, "gather_fact", AsyncMock(side_effect=RuntimeError("offline"))
    )
    with pytest.raises(RuntimeError, match="offline"):
        await invoke(examples, fleet, "incus_inspect")
    assert all(host.aclose.await_count == 1 for host in fleet.hosts.values())
    assert not fleet.commands


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    await replay(examples, fleet, "initial-workflow")
    host = next(iter(fleet.hosts.values()))
    assert "incus" in host.apt_packages
    assert {"default", "fast"} <= set(host.elevated_incus_storage_pools)
    assert "labbr0" in host.elevated_incus_networks
    assert "web" in host.elevated_incus_profiles
    assert host.elevated_incus_instances["web01"]["status"] == "Running"
    assert host.elevated_incus_instances["batch01"]["status"] == "Stopped"
    saved = {
        name: copy.deepcopy(host.elevated_incus_instances)
        for name, host in fleet.hosts.items()
    }
    fleet.commands.clear()
    before = len(fleet.calls)
    await replay(examples, fleet, "converged-workflow")
    assert not fleet.commands
    applied = [result for dry, result in fleet.calls[before:] if not dry]
    assert applied
    for _, report, _ in applied:
        assert not any(entry.changed for entry in report.log)
    assert saved == {
        name: host.elevated_incus_instances for name, host in fleet.hosts.items()
    }


async def test_daemon_failure_surfaces_as_command_error(examples):
    class Refusing(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            if isinstance(cmd, IncusNetworkCreateCommand):
                raise CommandError(self.name, "incus network create", 1, "denied")
            return super().execute_command(cmd, **kwargs)

    host = Refusing(name="lab", family="Ubuntu")
    with pytest.raises(CommandError, match="denied"):
        await run(
            [{"host": "lab", "family": "Ubuntu", "connection": {}}],
            examples["incus_network"].deploy,
            host_factory=lambda _: host,
        )
    assert not host.elevated_incus_networks
