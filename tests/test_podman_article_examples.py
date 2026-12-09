# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Exercise the Podman article scripts through real drivers, without SSH."""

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
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from reemote import podman, quadlet, run, run_waves, validate_inventory
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/podman.md"
EXAMPLES = ROOT / "examples/articles/podman"
SCRIPTS = (
    "podman_hello",
    "podman_install",
    "podman_resources",
    "podman_container",
    "podman_build",
    "podman_linger",
    "podman_quadlet",
    "podman_inspect",
    "podman_cleanup",
)
NAMES = ("podman_article_common", *SCRIPTS)
MUTATING = tuple(name for name in SCRIPTS if name != "podman_inspect")
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
    "persistent host state. The existing-container demonstration mentioned above "
    "belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); this article uses "
    "SSH for that part of the workflow."
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)


def result(stdout="", status=0):
    return {
        "exit_status": status,
        "stdout": stdout,
        "stderr": "failure" if status else "",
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
def fleet(examples, monkeypatch, tmp_path):
    inventory = json.loads(
        re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    )
    validate_inventory(inventory)
    common = examples[NAMES[0]]
    commands, events, calls = [], [], []
    q = examples["podman_quadlet"]

    class FleetHost(SimulatedHost):
        def make_directory(self, path):
            # Model the implicit parents created by mkdir -p as well.
            for directory in (PurePosixPath(path), *PurePosixPath(path).parents):
                if str(directory) != "/":
                    super().make_directory(str(directory))

        def remove_tree(self, src):
            # The base seam only removes the exact path, not its descendants.
            paths = set(self.remote_files) | self.existing_files | set(self.file_stats)
            paths |= set(self.directory_stats)
            for path in paths | {src}:
                if path == src or path.startswith(src.rstrip("/") + "/"):
                    super().remove_tree(path)

        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd, kwargs))
            events.append((self.name, cmd))
            if isinstance(cmd, podman.PodmanBuildCommand):
                assert f"{cmd.path}/Containerfile" in self.remote_files
                assert f"{cmd.path}/index.html" in self.remote_files
            return super().execute_command(cmd, **kwargs)

        async def _run_shell(self, shell):
            events.append((self.name, shell))
            answer = await super()._run_shell(shell)
            if answer.exit_status == 0:
                if shell == "sudo loginctl enable-linger supervisor":
                    self.quadlet_linger.add("supervisor")
                elif shell == q.RELOAD:
                    self.regenerate_quadlet_units()
            return answer

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        host.os_user = "supervisor"
        host.home_directories[""] = "/home/supervisor"
        host.os_env["XDG_CONFIG_HOME"] = ""
        host.podman_system_info = {
            "host": {"security": {"rootless": True}, "cgroupVersion": "v2"}
        }
        host.quadlet_linger.add("supervisor")
        host.shell_results[common.MANAGER_CHECK] = result()
        host.shell_results["sudo loginctl enable-linger supervisor"] = result()
        host.shell_results[q.RELOAD] = result()
        host.shell_results[
            q.validation_command({"generator": host.quadlet_generator_path})
        ] = result(
            "---reemote-podman-article.service---\n[Service]\nExecStart=/usr/bin/podman run ...\n"
        )
        # These are explicit transport fixtures, not an emulation of nginx or the generator.
        host.shell_results[examples["podman_inspect"].http_command(18080)] = result(
            "Welcome to nginx!"
        )
        host.shell_results[examples["podman_inspect"].http_command(18081)] = result(
            examples["podman_build"].PAGE
        )
        monkeypatch.setattr(host, "aclose", AsyncMock())

    async def driver(entries, deploy, *, dry=False):
        report, returned = await run_waves(
            entries, deploy, dry=dry, host_factory=lambda entry: hosts[entry["host"]]
        )
        calls.append((dry, report))
        return report, returned

    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(common, "Host", factory)
    monkeypatch.setattr(common, "run_waves", driver)
    monkeypatch.setattr(examples["podman_inspect"], "Host", factory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        events=events,
        calls=calls,
        inventory=inventory,
        path=path,
        common=common,
    )


@pytest.fixture
def older_ubuntu_fleet(fleet):
    """The fleet plus one Ubuntu release predating Podman 4.4, so no Quadlet generator.

    The published article's own inventory is two capable hosts; the live demo
    roster issue 125 swept has a third that is too old, which is what turned
    ``podman_linger.py``'s capability check into a whole-run abort. This host
    reproduces that shape offline.
    """
    entry = {
        "host": "ubuntu22",
        "family": "Ubuntu",
        "connection": {
            "connector": "ssh",
            "address": "192.168.0.115",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
    }
    fleet.inventory.append(entry)
    fleet.path.write_text(json.dumps(fleet.inventory))
    host = type(next(iter(fleet.hosts.values()))).from_inventory(entry)
    host.os_user = "supervisor"
    host.home_directories[""] = "/home/supervisor"
    host.os_env["XDG_CONFIG_HOME"] = ""
    host.podman_system_info = {
        "host": {"security": {"rootless": True}, "cgroupVersion": "v2"}
    }
    host.quadlet_linger.add("supervisor")
    host.quadlet_generator_path = ""
    host.shell_results[fleet.common.MANAGER_CHECK] = result()
    fleet.hosts["ubuntu22"] = host
    return fleet


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


async def apply(examples, fleet, name, *args):
    return await invoke(examples, fleet, name, "--apply", *args)


def state(host):
    return copy.deepcopy(
        (
            host.remote_files,
            host.directory_stats,
            host.apt_packages,
            host.podman_containers,
            host.podman_images,
            host.podman_networks,
            host.podman_volumes,
            host.quadlet_units,
            host.quadlet_generated_units,
            host.quadlet_linger,
        )
    )


def section(text, heading):
    return text.split(heading, 1)[1].split("\n## ", 1)[0].strip()


def test_article_contract_and_navigation():
    text = ARTICLE.read_text()
    intro = text.split("\n\n")[1]
    assert all(
        word in intro
        for word in ("Podman", "Docker", "Reemote", "podman module", "quadlet module")
    )
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    assert section(text, HEADING) == section(alpine, HEADING) + "\n\n" + BRIDGE
    assert text.index("## Inventory") < text.index("## Runnable examples")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[1].startswith(
        "References\n\n### Podman and Quadlet background"
    )
    assert (
        "- Podman and Quadlet: articles/podman.md" in (ROOT / "mkdocs.yml").read_text()
    )
    assert "podman-quadlet-basic-usage.7.html" in text
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if "://" not in target and not target.startswith("#"):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    assert {path.stem for path in EXAMPLES.glob("*.py")} == set(NAMES)
    for name in SCRIPTS:
        assert f"[`{name}.py`]" in text
        assert f"uv run python examples/articles/podman/{name}.py" in text


def test_python_excerpts_match_the_tested_scripts(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert (
        len(blocks) == 7
    )  # canonical plus six explicitly labelled deployment excerpts
    for block in blocks[1:]:
        name, symbol = block.splitlines()[0].removeprefix("# ").split(": ")
        actual = inspect.getsource(
            getattr(examples[name.removesuffix(".py")], symbol)
        ).strip()
        assert block.split("\n", 1)[1] == actual
        ast.parse(block)


async def test_canonical_fence_and_transcript(monkeypatch, capsys):
    tree = ast.parse(PYTHON_FENCE.findall(ARTICLE.read_text())[0])
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    module = types.ModuleType("podman_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def offline(entries, deploy, *, dry=False):
        answer = await run(
            entries, deploy, dry=dry, host_factory=SimulatedHost.from_inventory
        )
        calls.append((dry, answer))
        return answer

    monkeypatch.setattr(module, "run", offline)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert (
            host.remote_files["/tmp/reemote-host.txt"]
            == f"written on {host.name}\n".encode()
        )
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


@pytest.mark.parametrize("name", SCRIPTS)
def test_help_from_another_directory(name, tmp_path):
    answer = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert answer.returncode == 0, answer.stderr
    assert "--inventory" in answer.stdout


def test_inventory_filtering_and_ssh_only(examples, tmp_path):
    common = examples[NAMES[0]]
    path = tmp_path / "inventory.json"
    entries = [
        {"host": family, "family": family, "connection": {"address": "192.0.2.1"}}
        for family in ("Ubuntu", "Alpine", "RedHat")
    ]
    path.write_text(json.dumps(entries))
    assert common.load_inventory(path) == entries[:1]
    entries[0]["connection"] = {
        "connector": "docker",
        "identifier": "ubuntu:24.04",
        "docker_cmd": "podman",
    }
    path.write_text(json.dumps(entries))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


@pytest.mark.parametrize("name", SCRIPTS)
async def test_empty_inventory_never_connects(examples, fleet, name):
    fleet.path.write_text("[]")
    assert await invoke(examples, fleet, name) is None
    assert not fleet.commands and not fleet.calls
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


@pytest.mark.parametrize("name", SCRIPTS)
async def test_preview_is_nonmutating(examples, fleet, name):
    before = {host.name: state(host) for host in fleet.hosts.values()}
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert all(dry for dry, _ in fleet.calls)
    for host in fleet.hosts.values():
        assert state(host) == before[host.name]
        assert examples["podman_quadlet"].RELOAD not in host.ran_shells
        assert "sudo loginctl enable-linger supervisor" not in host.ran_shells


@pytest.mark.parametrize("name", SCRIPTS[:5] + ("podman_quadlet",))
async def test_two_applies_converge(examples, fleet, name):
    first = await apply(examples, fleet, name)
    assert any(entry.changed for entry in first.merged().log)
    fleet.commands.clear()
    second = await apply(examples, fleet, name)
    assert not any(entry.changed for entry in second.merged().log)
    assert not fleet.commands
    for host in fleet.hosts.values():
        assert not host.elevated_podman_containers and not host.elevated_podman_images
        assert not host.elevated_podman_networks and not host.elevated_podman_volumes


async def test_linger_is_fact_gated_and_explicit(examples, fleet):
    for host in fleet.hosts.values():
        host.quadlet_linger.clear()
    with pytest.raises(RuntimeError, match="enable linger explicitly"):
        await apply(examples, fleet, "podman_quadlet")
    assert not fleet.commands
    await invoke(examples, fleet, "podman_linger")
    assert all(not host.quadlet_linger for host in fleet.hosts.values())
    await apply(examples, fleet, "podman_linger")
    await apply(examples, fleet, "podman_linger")
    for host in fleet.hosts.values():
        assert host.quadlet_linger == {"supervisor"}
        assert host.ran_shells.count("sudo loginctl enable-linger supervisor") == 1


def _apply_fault(fleet, host, fault):
    if fault == "rootful":
        host.podman_system_info["host"]["security"]["rootless"] = False
    elif fault == "missing":
        host.podman_system_info = {}
    elif fault == "cgroup":
        host.podman_system_info["host"]["cgroupVersion"] = "v1"
    elif fault == "generator":
        host.quadlet_generator_path = ""
    elif fault == "manager":
        host.shell_results[fleet.common.MANAGER_CHECK] = result(status=1)
    elif fault == "home":
        host.home_directories[""] = "/"
    elif fault == "config":
        host.os_env["XDG_CONFIG_HOME"] = "relative"


@pytest.mark.parametrize(
    "fault,match",
    [
        ("rootful", "rootless Podman"),
        ("missing", "rootless Podman"),
        ("cgroup", "cgroup v2"),
        ("generator", "no Quadlet generator"),
        ("manager", "user manager unavailable"),
    ],
)
async def test_capability_fault_on_every_host_raises(examples, fleet, fault, match):
    for item in fleet.hosts.values():
        _apply_fault(fleet, item, fault)
    with pytest.raises(RuntimeError, match=match):
        await apply(examples, fleet, "podman_quadlet")
    assert not fleet.commands and not fleet.calls
    for item in fleet.hosts.values():
        item.aclose.assert_awaited_once()


@pytest.mark.parametrize(
    "fault,match",
    [("home", "safe home"), ("config", "login configuration")],
)
async def test_identity_fault_on_one_host_raises_immediately(examples, fleet, fault, match):
    """A broken login identity is an inventory problem, not a distribution capability.

    Unlike the engine, cgroup, generator, manager and linger checks, one host's
    unreadable identity still aborts the whole run rather than being skipped.
    """
    _apply_fault(fleet, next(iter(fleet.hosts.values())), fault)
    with pytest.raises(RuntimeError, match=match):
        await apply(examples, fleet, "podman_quadlet")
    assert not fleet.commands and not fleet.calls
    for item in fleet.hosts.values():
        item.aclose.assert_awaited_once()


async def test_one_old_release_is_skipped_and_the_rest_converge(
    examples, older_ubuntu_fleet, capsys
):
    for name in ("podman_linger", "podman_quadlet"):
        report = await apply(examples, older_ubuntu_fleet, name)
        assert report is not None
    commanded = {name for name, _, _ in older_ubuntu_fleet.commands}
    assert commanded == set(older_ubuntu_fleet.hosts) - {"ubuntu22"}
    assert "ubuntu22: skipped: no Quadlet generator" in capsys.readouterr().out


async def test_linger_enables_quadlet_for_the_capable_hosts(examples, older_ubuntu_fleet):
    for host in older_ubuntu_fleet.hosts.values():
        host.quadlet_linger.clear()
    with pytest.raises(
        RuntimeError, match="no Ubuntu host.*enable linger explicitly"
    ):
        await apply(examples, older_ubuntu_fleet, "podman_quadlet")
    await apply(examples, older_ubuntu_fleet, "podman_linger")
    assert not older_ubuntu_fleet.hosts["ubuntu22"].quadlet_linger
    for name, host in older_ubuntu_fleet.hosts.items():
        if name != "ubuntu22":
            assert host.quadlet_linger == {"supervisor"}
    report = await apply(examples, older_ubuntu_fleet, "podman_quadlet")
    assert report is not None


async def test_custom_xdg_path_and_rootless_sources(examples, fleet):
    for host in fleet.hosts.values():
        host.os_env["XDG_CONFIG_HOME"] = "/home/supervisor/custom config"
    await apply(examples, fleet, "podman_quadlet")
    for host in fleet.hosts.values():
        source = host.remote_files[
            f"/home/supervisor/custom config/containers/systemd/{fleet.common.UNIT}"
        ].decode()
        for line in (
            "[Install]",
            "WantedBy=default.target",
            "PublishPort=127.0.0.1:18081:80",
            f"Image={examples['podman_build'].BUILT_IMAGE}",
            "Restart=on-failure",
            f"Network={fleet.common.PREFIX}.network",
            f"Volume={fleet.common.PREFIX}.volume:/var/cache/nginx",
        ):
            assert line in source
    for _, cmd, flags in fleet.commands:
        assert not any(flags.values())
        if isinstance(cmd, quadlet.QuadletSystemctlCommand):
            assert cmd.user_mode and cmd.action not in ("enable", "disable")


async def test_changed_sources_restart_but_unchanged_sources_do_not(examples, fleet):
    await apply(examples, fleet, "podman_quadlet")
    for host in fleet.hosts.values():
        path = f"/home/supervisor/.config/containers/systemd/{fleet.common.UNIT}"
        host.remote_files[path] = host.remote_files[path].replace(
            b"TZ=UTC", b"TZ=Europe/London"
        )
    fleet.commands.clear()
    await apply(examples, fleet, "podman_quadlet")
    restarts = [
        cmd
        for _, cmd, _ in fleet.commands
        if isinstance(cmd, quadlet.QuadletSystemctlCommand)
    ]
    assert len(restarts) == len(fleet.hosts)
    assert all(cmd.action == "restart" for cmd in restarts)
    fleet.commands.clear()
    await apply(examples, fleet, "podman_quadlet")
    assert not fleet.commands
    await apply(examples, fleet, "podman_quadlet", "--restart")
    assert all(cmd.action == "restart" for _, cmd, _ in fleet.commands)


@pytest.mark.parametrize("failure", ["validate", "missing-service", "reload"])
async def test_validation_and_reload_fail_closed(examples, fleet, failure):
    q = examples["podman_quadlet"]
    for host in fleet.hosts.values():
        command = (
            q.RELOAD
            if failure == "reload"
            else q.validation_command({"generator": host.quadlet_generator_path})
        )
        host.shell_results[command] = result(
            status=0 if failure == "missing-service" else 1
        )
    with pytest.raises(
        RuntimeError, match="validation failed|did not produce|daemon-reload failed"
    ):
        await apply(examples, fleet, "podman_quadlet")
    assert not any(
        isinstance(cmd, quadlet.QuadletSystemctlCommand) for _, cmd, _ in fleet.commands
    )
    for host in fleet.hosts.values():
        assert not host.quadlet_generated_units
        host.aclose.assert_awaited()
        if failure != "reload":
            assert q.RELOAD not in host.ran_shells


async def test_container_parameters_and_build_inputs(examples, fleet):
    await apply(examples, fleet, "podman_container")
    creates = [
        cmd
        for _, cmd, _ in fleet.commands
        if isinstance(cmd, podman.PodmanContainerCommand) and cmd.action == "create"
    ]
    assert len(creates) == len(fleet.hosts)
    for cmd in creates:
        assert cmd.ports == ("127.0.0.1:18080:80",)
        assert cmd.networks == (fleet.common.NETWORK,)
        assert cmd.volumes == (f"{fleet.common.VOLUME}:/usr/share/nginx/html",)
    await apply(examples, fleet, "podman_build")
    build = examples["podman_build"]
    for host in fleet.hosts.values():
        for filename, content in build.INPUTS:
            assert (
                host.remote_files[
                    f"/home/supervisor/.local/share/{fleet.common.PREFIX}/build/{filename}"
                ]
                == content.encode()
            )
        assert any(build.BUILT_IMAGE in row["Names"] for row in host.podman_images)


async def test_inspect_http_and_failure_closure(examples, fleet):
    await apply(examples, fleet, "podman_container")
    await apply(examples, fleet, "podman_quadlet")
    data = await invoke(examples, fleet, "podman_inspect", "--check")
    assert set(data["info"]) == set(fleet.hosts)
    host = next(iter(fleet.hosts.values()))
    command = examples["podman_inspect"].http_command(18081)
    for response, match in (
        (result(status=7), "HTTP check"),
        (result("wrong page"), "unexpected HTTP"),
    ):
        host.shell_results[command] = response
        with pytest.raises(RuntimeError, match=match):
            await invoke(examples, fleet, "podman_inspect", "--check")
    for item in fleet.hosts.values():
        item.aclose.assert_awaited()


async def test_inspection_fact_error_closes_hosts(examples, fleet, monkeypatch):
    monkeypatch.setattr(
        examples["podman_inspect"],
        "gather_fact",
        AsyncMock(side_effect=RuntimeError("read failed")),
    )
    with pytest.raises(RuntimeError, match="read failed"):
        await invoke(examples, fleet, "podman_inspect")
    for host in fleet.hosts.values():
        assert host.aclose.await_count == 2  # preflight, then collect


async def test_scoped_cleanup_preserves_data_then_deletes_only_lab_volumes(
    examples, fleet
):
    await apply(examples, fleet, "podman_container")
    await apply(examples, fleet, "podman_quadlet")
    common, q = fleet.common, examples["podman_quadlet"]
    for host in fleet.hosts.values():
        # Seed generated runtime resources independently: the simulator does not run systemd/Podman.
        host.podman_containers.extend(
            [
                {"Names": [common.QUADLET_CONTAINER], "State": "running"},
                {"Names": ["foreign"], "State": "running"},
            ]
        )
        host.podman_networks.extend([{"name": q.QUADLET_NETWORK}, {"name": "foreign"}])
        host.podman_volumes.extend([{"Name": q.QUADLET_VOLUME}, {"Name": "foreign"}])
        host.quadlet_units["foreign.container"] = {"type": "container", "mtime": 0.0}
        for suffix in ("volume", "network"):
            host.quadlet_generated_units[f"{common.PREFIX}-{suffix}.service"] = {
                "load": "loaded",
                "active": "active",
                "enabled": "generated",
            }
    fleet.commands.clear()
    await apply(examples, fleet, "podman_cleanup")
    for host in fleet.hosts.values():
        cmds = [cmd for name, cmd, _ in fleet.commands if name == host.name]
        stops = [
            i
            for i, cmd in enumerate(cmds)
            if isinstance(cmd, quadlet.QuadletSystemctlCommand) and cmd.action == "stop"
        ]
        removals = [
            i
            for i, cmd in enumerate(cmds)
            if isinstance(cmd, quadlet.QuadletFileRemoveCommand)
        ]
        containers = [
            i
            for i, cmd in enumerate(cmds)
            if isinstance(cmd, podman.PodmanContainerCommand)
        ]
        networks = [
            i
            for i, cmd in enumerate(cmds)
            if isinstance(cmd, podman.PodmanNetworkCommand)
        ]
        assert len(stops) == 3 and max(stops) < min(removals) < min(containers)
        assert max(containers) < min(networks)
        assert host.podman_containers == [{"Names": ["foreign"], "State": "running"}]
        assert host.podman_networks == [{"name": "foreign"}]
        assert {row["Name"] for row in host.podman_volumes} == {
            common.VOLUME,
            q.QUADLET_VOLUME,
            "foreign",
        }
        assert set(host.quadlet_units) == {"foreign.container"}
        assert host.quadlet_linger == {"supervisor"} and host.podman_images
        assert not any(
            f".local/share/{common.PREFIX}/" in path for path in host.remote_files
        )
    fleet.commands.clear()
    await apply(examples, fleet, "podman_cleanup")
    assert not fleet.commands
    await apply(examples, fleet, "podman_cleanup", "--delete-data")
    for host in fleet.hosts.values():
        assert host.podman_volumes == [{"Name": "foreign"}]
    assert not any(
        isinstance(cmd, podman.PodmanPruneCommand) for _, cmd, _ in fleet.commands
    )


async def test_documented_workflow_replayed_twice(examples, fleet):
    text = section(ARTICLE.read_text(), "## Repeated runs and scoped cleanup")
    workflow = re.search(r"```bash\n(.*?)\n```", text, re.DOTALL)[1]
    commands = [shlex.split(line) for line in workflow.splitlines()]
    assert [Path(command[3]).stem for command in commands] == list(SCRIPTS[:-1])
    for host in fleet.hosts.values():
        host.quadlet_linger.clear()
    for pass_number in range(2):
        fleet.commands.clear()
        for command in commands:
            assert command[:3] == ["uv", "run", "python"]
            args = [
                str(fleet.path) if arg == "podman-inventory.json" else arg
                for arg in command[4:]
            ]
            answer = await examples[Path(command[3]).stem].main(args)
            if pass_number and "--apply" in args:
                assert not any(entry.changed for entry in answer.merged().log)
        if pass_number == 0:
            before = {host.name: state(host) for host in fleet.hosts.values()}
        else:
            assert not fleet.commands
            assert {host.name: state(host) for host in fleet.hosts.values()} == before
    for host in fleet.hosts.values():
        lab = f"/home/supervisor/.local/share/{fleet.common.PREFIX}"
        assert host.remote_files[f"{lab}/hello.txt"] == b"Hello from reemote!\n"
        assert (
            host.remote_files[f"{lab}/host.txt"] == f"written on {host.name}\n".encode()
        )
        events = [event for name, event in fleet.events if name == host.name]
        validate = examples["podman_quadlet"].validation_command(
            {"generator": host.quadlet_generator_path}
        )
        validation_index = events.index(validate)
        reload_index = events.index(examples["podman_quadlet"].RELOAD)
        writes = [
            i
            for i, event in enumerate(events)
            if isinstance(event, quadlet.QuadletFileInstallCommand)
        ]
        starts = [
            i
            for i, event in enumerate(events)
            if isinstance(event, quadlet.QuadletSystemctlCommand)
        ]
        assert max(writes) < validation_index < reload_index < min(starts)


async def test_restart_recovers_after_staged_sources_fail_validation(examples, fleet):
    await apply(examples, fleet, "podman_quadlet")
    q = examples["podman_quadlet"]
    for host in fleet.hosts.values():
        path = f"/home/supervisor/.config/containers/systemd/{fleet.common.UNIT}"
        host.remote_files[path] = b"[Container]\nImage=old-image\n"
        command = q.validation_command({"generator": host.quadlet_generator_path})
        host.shell_results[command] = result(status=1)
    with pytest.raises(RuntimeError, match="validation failed"):
        await apply(examples, fleet, "podman_quadlet")
    for host in fleet.hosts.values():
        assert host.quadlet_generated_units[fleet.common.SERVICE]["active"] == "active"
        command = q.validation_command({"generator": host.quadlet_generator_path})
        host.shell_results[command] = result(fleet.common.SERVICE)
    fleet.commands.clear()
    await apply(examples, fleet, "podman_quadlet", "--restart")
    assert len(fleet.commands) == len(fleet.hosts)
    assert all(
        isinstance(cmd, quadlet.QuadletSystemctlCommand) and cmd.action == "restart"
        for _, cmd, _ in fleet.commands
    )


async def test_failed_linger_action_is_not_accepted(examples, fleet):
    for host in fleet.hosts.values():
        host.quadlet_linger.clear()
        host.shell_results["sudo loginctl enable-linger supervisor"] = result(status=1)
    with pytest.raises(RuntimeError, match="enabling linger failed"):
        await apply(examples, fleet, "podman_linger")
    for host in fleet.hosts.values():
        assert not host.quadlet_linger
        host.aclose.assert_awaited()


async def test_cleanup_without_quadlet(examples, fleet):
    for host in fleet.hosts.values():
        host.quadlet_generator_path = ""
    await apply(examples, fleet, "podman_container")
    await apply(examples, fleet, "podman_cleanup")
    assert all(not host.podman_containers for host in fleet.hosts.values())
    assert not any(
        isinstance(cmd, quadlet.QuadletSystemctlCommand) for _, cmd, _ in fleet.commands
    )


@pytest.mark.parametrize("name", MUTATING)
@pytest.mark.parametrize("family", ["Alpine", "RedHat"])
async def test_other_families_do_not_mutate(examples, name, family):
    inventory = [
        {"host": "other", "family": family, "connection": {"address": "192.0.2.1"}}
    ]
    host = SimulatedHost.from_inventory(inventory[0])
    before = state(host)
    report, _ = await run_waves(
        inventory,
        lambda h: examples[name].deploy(h, {"lab": "/tmp/lab"}),
        host_factory=lambda _: host,
    )
    assert not any(entry.changed for entry in report.merged().log)
    assert state(host) == before and not host.ran_shells
