# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute the firewalld article's scripts offline, including their CLI paths."""

import ast
import copy
import importlib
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

from reemote import firewalld, run, run_waves, validate_inventory
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/firewalld.md"
EXAMPLES = ROOT / "examples/articles/firewalld"
SCRIPTS = (
    "firewalld_hello", "firewalld_install", "firewalld_zones", "firewalld_rules",
    "firewalld_application", "firewalld_advanced", "firewalld_runtime",
    "firewalld_inspect", "firewalld_cleanup",
)
NAMES = ("firewalld_article_common", *SCRIPTS)
CONFIGURE = ("firewalld_hello", "firewalld_zones", "firewalld_rules",
             "firewalld_application", "firewalld_advanced")
RELOADERS = ("firewalld_zones", "firewalld_application", "firewalld_cleanup")
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
    "persistent host state. The existing-container demonstration mentioned above "
    "belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); this article uses "
    "SSH for that part of the workflow."
)


def zone_record(**overrides):
    record = firewalld.FirewalldZones.parse(["public", "  target: default"])["public"]
    record.update(overrides)
    return record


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
    inventory = json.loads(re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1])
    commands = []

    class FleetHost(SimulatedHost):
        def remove_tree(self, src):
            # The base seam removes only the exact path. Model recursive
            # removal here so cleanup also checks the greeting's children.
            super().remove_tree(src)
            self._purge_subtree(src)

        def execute_command(self, cmd, **kwargs):
            # The base seam has no runtime service-definition store. Enforce
            # the real daemon's definition-before-runtime-membership boundary.
            if isinstance(cmd, firewalld.FirewalldZoneEntryCommand) and cmd.present:
                zones = self.firewalld_permanent_zones if cmd.permanent else self.firewalld_zones
                assert cmd.zone in zones
                if cmd.kind == "service" and not cmd.permanent:
                    assert cmd.value in self.runtime_service_names
            commands.append((self.name, cmd))
            result = super().execute_command(cmd, **kwargs)
            if isinstance(cmd, firewalld.FirewalldReloadCommand):
                self.runtime_service_names = set(self.firewalld_services)
            return result

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        host.firewalld_status = {"running": True, "version": "1.3.3"}
        host.firewalld_default_zone = "public"
        baseline = {"public": zone_record(interfaces=["eth0"], services=["ssh"])}
        host.firewalld_permanent_zones = copy.deepcopy(baseline)
        host.firewalld_zones = copy.deepcopy(baseline)
        host.firewalld_zones["public"]["active"] = True
        host.firewalld_services = firewalld.FirewalldServices.parse([
            "service: ssh", "  ports: 22/tcp", "service: http", "  ports: 80/tcp",
            "service: https", "  ports: 443/tcp", "service: ftp", "  ports: 21/tcp",
        ])
        host.runtime_service_names = set(host.firewalld_services)
        monkeypatch.setattr(host, "aclose", AsyncMock())
    calls = []

    async def driver(entries, deploy, *, dry=False):
        report, result_hosts = await run_waves(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry,
        )
        calls.append((dry, report))
        return report, result_hosts

    common = examples[NAMES[0]]
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(common, "Host", factory)
    monkeypatch.setattr(common, "run_waves", driver)
    monkeypatch.setattr(examples["firewalld_inspect"], "Host", factory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(hosts=hosts, commands=commands, calls=calls,
                           inventory=inventory, path=path, common=common)


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


async def apply(examples, fleet, name, *args):
    extra = ["--allow-reload"] if name in RELOADERS else []
    return await invoke(examples, fleet, name, "--apply", *extra, *args)


async def configure(examples, fleet):
    for name in CONFIGURE:
        await apply(examples, fleet, name)


def section(text, heading):
    return text.split(heading, 1)[1].split("\n## ", 1)[0].strip()


def row_commands(fleet):
    """Only the commands a row's own firewall work sends, never the prerequisite's.

    Provisioning runs package and service descriptors; the assertions below are
    about ``firewall-cmd`` objects, so the installer's commands are filtered out.
    """
    return [cmd for _, cmd in fleet.commands
            if type(cmd).__module__.endswith("firewalld.firewalld")]


def test_article_contract_and_references():
    text = ARTICLE.read_text()
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    assert text.startswith("# Managing firewalld with Python\n")
    intro = text.split("\n\n")[1]
    assert "firewalld" in intro and "Reemote" in intro and "firewalld module" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert section(text, HEADING) == section(alpine, HEADING) + "\n\n" + BRIDGE
    assert text.index("## Inventory") < text.index("## Runnable examples")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[1].startswith("References")
    assert re.search(r"^\s+- firewalld: articles/firewalld\.md$",
                     (ROOT / "mkdocs.yml").read_text(), re.MULTILINE)
    for url in (
        "https://www.redhat.com/en/blog/beginners-guide-firewalld",
        "https://www.redhat.com/en/blog/firewalld-rules-and-scenarios",
        "https://firewalld.org/documentation/concepts.html",
        "https://ravi36.medium.com/firewalld-tutorial-beginners-to-advanced-guide-to-linux-firewall-c483b8a41ff8",
    ):
        assert url in text
    for forbidden in ("oneuptime", "clockworknet", "educba", "Nawaz Dhandala"):
        assert forbidden not in text
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if "://" not in target and not target.startswith("#"):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target


def test_fences_equal_every_runnable_script():
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == len(SCRIPTS) + 1
    documented = {block.splitlines()[0].removeprefix("# ").removesuffix(".py"): block
                  for block in blocks[1:]}
    assert set(documented) == set(SCRIPTS)
    for name, block in documented.items():
        assert ast.dump(ast.parse(block)) == ast.dump(ast.parse((EXAMPLES / f"{name}.py").read_text()))
        assert f"[`{name}.py`]" in ARTICLE.read_text()
    assert {path.stem for path in EXAMPLES.glob("*.py")} == set(NAMES)


async def test_canonical_fence_preview_and_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text())[0]
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if not (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "asyncio.run"
    )]
    module = types.ModuleType("firewalld_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def offline_run(entries, deploy, *, dry=False):
        result = await run(entries, deploy, dry=dry, host_factory=SimulatedHost.from_inventory)
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", offline_run)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert host.remote_files["/tmp/reemote-host.txt"] == f"written on {host.name}\n".encode()
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_help_from_another_directory(name, tmp_path):
    assert name not in sys.stdlib_module_names
    result = subprocess.run([sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout


@pytest.mark.parametrize("families", [(), ("Ubuntu",), ("Alpine",), ("RedHat",),
                                     ("Ubuntu", "Alpine", "RedHat")])
def test_inventory_selection(examples, tmp_path, families):
    entries = [{"host": family, "family": family, "connection": {"address": "192.0.2.1"}}
               for family in families]
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries))
    validate_inventory(entries)
    selected = examples[NAMES[0]].load_inventory(path)
    assert selected == [entry for entry in entries if entry["family"] == "Ubuntu"]


def test_inventory_rejects_containers(examples, tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([{"host": "lab", "family": "Ubuntu", "connection": {
        "connector": "docker", "identifier": "ubuntu:24.04", "docker_cmd": "podman",
    }}]))
    with pytest.raises(ValueError, match="persistent SSH"):
        examples[NAMES[0]].load_inventory(path)


@pytest.mark.parametrize("name", SCRIPTS)
async def test_empty_inventory_makes_no_connections(examples, fleet, name):
    fleet.path.write_text("[]")
    assert await invoke(examples, fleet, name) is None
    assert not fleet.calls and not fleet.commands
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


@pytest.mark.parametrize("name", SCRIPTS)
async def test_preview_never_mutates_even_when_definitions_are_missing(examples, fleet, name):
    await apply(examples, fleet, "firewalld_install")
    if name in ("firewalld_rules", "firewalld_application", "firewalld_advanced", "firewalld_runtime"):
        await apply(examples, fleet, "firewalld_zones")
    before = {host.name: copy.deepcopy((host.firewalld_zones, host.firewalld_permanent_zones,
                                      host.firewalld_services, host.remote_files))
              for host in fleet.hosts.values()}
    fleet.commands.clear()
    fleet.calls.clear()
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert all(dry for dry, _ in fleet.calls[1:]), f"{name} ran its own pass for real"
    for host in fleet.hosts.values():
        assert before[host.name] == (host.firewalld_zones, host.firewalld_permanent_zones,
                                    host.firewalld_services, host.remote_files)


@pytest.mark.parametrize("name", (*CONFIGURE, "firewalld_runtime", "firewalld_install"))
async def test_apply_twice_converges(examples, fleet, name):
    if name in ("firewalld_rules", "firewalld_application", "firewalld_advanced", "firewalld_runtime"):
        await apply(examples, fleet, "firewalld_zones")
    first = await apply(examples, fleet, name)
    assert any(entry.changed for entry in first.merged().log)
    fleet.commands.clear()
    second = await apply(examples, fleet, name)
    assert not any(entry.changed for entry in second.merged().log)
    assert not fleet.commands


@pytest.mark.parametrize("name", RELOADERS)
async def test_reload_authorization_is_required_before_connections(examples, fleet, name):
    with pytest.raises(SystemExit) as error:
        await invoke(examples, fleet, name, "--apply")
    assert error.value.code == 2
    assert not fleet.calls and not fleet.commands
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


async def test_install_converges_the_package_then_the_daemon(examples, fleet):
    await apply(examples, fleet, "firewalld_install")
    for host in fleet.hosts.values():
        assert "firewalld" in host.apt_packages
        assert host.services["firewalld.service"] == "active"
        assert "firewalld.service" in host.enabled_services
    fleet.commands.clear()
    await invoke(examples, fleet, "firewalld_zones")
    assert not fleet.commands, "the installer's pass is the one every daemon row reuses"


async def test_bare_preview_converges_the_daemon_not_the_definitions(examples, fleet):
    await invoke(examples, fleet, "firewalld_zones")
    for host in fleet.hosts.values():
        assert "firewalld" in host.apt_packages
        assert host.services["firewalld.service"] == "active"
        assert "firewalld.service" in host.enabled_services
        assert set(host.firewalld_zones) == set(host.firewalld_permanent_zones) == {"public"}


async def test_missing_zones_still_fail_before_the_deploy(examples, fleet):
    with pytest.raises(RuntimeError, match="missing permanent zones"):
        await invoke(examples, fleet, "firewalld_rules", "--apply")
    for candidate in fleet.hosts.values():
        candidate.aclose.assert_awaited()
    assert not row_commands(fleet)


async def test_daemon_that_stays_down_fails_before_the_deploy(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    host.firewalld_status["running"] = False
    with pytest.raises(RuntimeError, match="did not come up"):
        await invoke(examples, fleet, "firewalld_zones")
    assert host.services["firewalld.service"] == "active"
    assert not row_commands(fleet)


async def test_read_failure_closes_every_connection(examples, fleet, monkeypatch):
    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "gather_fact", AsyncMock(side_effect=RuntimeError("probe failed")))
    with pytest.raises(RuntimeError, match="probe failed"):
        await invoke(examples, fleet, "firewalld_zones")
    for host in fleet.hosts.values():
        host.aclose.assert_awaited()
    assert not row_commands(fleet)


async def test_one_host_definition_drift_only_reloads_that_host(examples, fleet):
    await apply(examples, fleet, "firewalld_zones")
    await apply(examples, fleet, "firewalld_application")
    host = next(iter(fleet.hosts.values()))
    host.firewalld_services[fleet.common.SERVICE]["ports"].remove("8443/tcp")
    fleet.commands.clear()
    await apply(examples, fleet, "firewalld_application")
    reloads = [name for name, cmd in fleet.commands if isinstance(cmd, firewalld.FirewalldReloadCommand)]
    assert reloads == [host.name]


async def test_recover_missing_runtime_zone_and_force_reload(examples, fleet):
    await apply(examples, fleet, "firewalld_zones")
    host = next(iter(fleet.hosts.values()))
    host.firewalld_zones.pop(fleet.common.ZONES[0])
    fleet.commands.clear()
    await apply(examples, fleet, "firewalld_zones")
    assert [name for name, cmd in fleet.commands
            if isinstance(cmd, firewalld.FirewalldReloadCommand)] == [host.name]
    await apply(examples, fleet, "firewalld_application")
    fleet.commands.clear()
    await apply(examples, fleet, "firewalld_application", "--force-reload")
    assert {name for name, cmd in fleet.commands
            if isinstance(cmd, firewalld.FirewalldReloadCommand)} == set(fleet.hosts)


async def test_membership_repairs_only_runtime_drift_and_retires_entries(examples, fleet):
    await apply(examples, fleet, "firewalld_zones")
    for host in fleet.hosts.values():
        for store in (host.firewalld_zones, host.firewalld_permanent_zones):
            for zone in fleet.common.ZONES:
                store[zone]["services"].append("ftp")
                store[zone]["ports"].append("9000/tcp")
    await apply(examples, fleet, "firewalld_rules")
    for host in fleet.hosts.values():
        for zone in fleet.common.ZONES:
            host.firewalld_zones[zone]["services"].remove("http")
    fleet.commands.clear()
    await apply(examples, fleet, "firewalld_rules")
    assert len(fleet.commands) == len(fleet.hosts) * len(fleet.common.ZONES)
    assert all(isinstance(cmd, firewalld.FirewalldZoneEntryCommand)
               and not cmd.permanent and cmd.value == "http" for _, cmd in fleet.commands)


async def test_local_forward_converges_with_daemon_printed_empty_address(examples, fleet):
    await apply(examples, fleet, "firewalld_zones")
    await apply(examples, fleet, "firewalld_advanced")
    # firewall-cmd prints all four fields, including the empty toaddr, even
    # when the add request omitted it. Use that read-back rather than echoing
    # the operation's command string into the simulated fact.
    printed = firewalld.FirewalldZones.parse([
        "reemote-dev", "  forward-ports:",
        "\tport=18081:proto=tcp:toport=8080:toaddr=",
    ])["reemote-dev"]["forward_ports"]
    assert printed == ["port=18081:proto=tcp:toport=8080:toaddr="]
    for host in fleet.hosts.values():
        for store in (host.firewalld_zones, host.firewalld_permanent_zones):
            store[fleet.common.ZONES[0]]["forward_ports"] = printed.copy()
    fleet.commands.clear()
    report = await apply(examples, fleet, "firewalld_advanced")
    assert not any(entry.changed for entry in report.merged().log)
    assert not fleet.commands


async def test_runtime_open_remove_and_reload_loss(examples, fleet):
    await apply(examples, fleet, "firewalld_zones")
    await apply(examples, fleet, "firewalld_runtime")
    for host in fleet.hosts.values():
        assert fleet.common.TEMP_PORT in host.firewalld_zones[fleet.common.ZONES[0]]["ports"]
        assert fleet.common.TEMP_PORT not in host.firewalld_permanent_zones[fleet.common.ZONES[0]]["ports"]
    await apply(examples, fleet, "firewalld_runtime", "--remove")
    fleet.commands.clear()
    await apply(examples, fleet, "firewalld_runtime", "--remove")
    assert not fleet.commands
    await apply(examples, fleet, "firewalld_runtime")
    await apply(examples, fleet, "firewalld_zones", "--force-reload")
    for host in fleet.hosts.values():
        assert fleet.common.TEMP_PORT not in host.firewalld_zones[fleet.common.ZONES[0]]["ports"]


async def test_inspection_checks_both_scopes_and_closes_on_failure(examples, fleet):
    await configure(examples, fleet)
    fleet.commands.clear()
    data = await invoke(examples, fleet, "firewalld_inspect", "--services", "--check")
    assert set(data) == {"status", "default_zone", "runtime", "permanent", "services"}
    assert not fleet.commands
    host = next(iter(fleet.hosts.values()))
    host.firewalld_permanent_zones[fleet.common.ZONES[0]]["rich_rules"].clear()
    with pytest.raises(RuntimeError, match="incomplete advanced rules in permanent"):
        await invoke(examples, fleet, "firewalld_inspect", "--check")
    for candidate in fleet.hosts.values():
        candidate.aclose.assert_awaited()


async def test_cleanup_converges_and_preserves_unmanaged_objects(examples, fleet):
    before = {host.name: copy.deepcopy(host.firewalld_permanent_zones["public"])
              for host in fleet.hosts.values()}
    await configure(examples, fleet)
    sibling = fleet.common.HELLO_DIR + "-keep/untouched.txt"
    for host in fleet.hosts.values():
        host.remote_files[sibling] = b"unmanaged\n"
    await apply(examples, fleet, "firewalld_runtime")
    first = await apply(examples, fleet, "firewalld_cleanup")
    assert any(entry.changed for entry in first.merged().log)
    for host in fleet.hosts.values():
        assert set(host.firewalld_zones) == {"public"}
        assert set(host.firewalld_permanent_zones) == {"public"}
        assert host.firewalld_permanent_zones["public"] == before[host.name]
        assert host.firewalld_default_zone == "public"
        assert host.firewalld_status["running"]
        assert set(host.firewalld_services) == {"ssh", "http", "https", "ftp"}
        assert fleet.common.HELLO_DIR not in host.directory_stats
        assert not any(path.startswith(fleet.common.HELLO_DIR + "/") for path in host.remote_files)
        assert host.remote_files[sibling] == b"unmanaged\n"
    fleet.commands.clear()
    second = await apply(examples, fleet, "firewalld_cleanup")
    assert not any(entry.changed for entry in second.merged().log)
    assert not fleet.commands


@pytest.mark.parametrize("hazard", ["default", "interface", "source", "foreign_service"])
async def test_cleanup_refuses_non_lab_dependencies(examples, fleet, hazard):
    await configure(examples, fleet)
    for host in fleet.hosts.values():
        if hazard == "default":
            host.firewalld_default_zone = fleet.common.ZONES[0]
        elif hazard == "interface":
            host.firewalld_zones[fleet.common.ZONES[0]]["interfaces"].append("eth0")
        elif hazard == "source":
            host.firewalld_permanent_zones[fleet.common.ZONES[0]]["sources"].append("10.0.0.0/8")
        else:
            host.firewalld_zones["public"]["services"].append(fleet.common.SERVICE)
    fleet.commands.clear()
    with pytest.raises(Exception, match="refusing"):
        await apply(examples, fleet, "firewalld_cleanup")
    assert not fleet.commands


@pytest.mark.parametrize("name", [name for name in SCRIPTS if name != "firewalld_inspect"])
async def test_off_family_deploys_emit_no_commands(examples, name):
    module = examples[name]
    deploy = module.build_deploy() if hasattr(module, "build_deploy") else module.deploy
    for family in ("RedHat", "Alpine"):
        entry = {"host": family, "family": family, "connection": {"address": "192.0.2.1"}}
        host = SimulatedHost.from_inventory(entry)
        report, _ = await run_waves([entry], deploy, host_factory=lambda _, host=host: host)
        assert not any(item.changed for item in report.merged().log)
        assert not host.firewalld_permanent_zones and not host.remote_files


async def test_documented_workflow_converges(examples, fleet):
    text = ARTICLE.read_text()
    for marker in ("initial-workflow", "converged-workflow"):
        fleet.commands.clear()
        body = text.split(f"<!-- {marker} -->", 1)[1]
        block = re.search(r"```bash\n(.*?)\n```", body, re.DOTALL)[1]
        for line in block.splitlines():
            command = shlex.split(line)
            assert command[:3] == ["uv", "run", "python"]
            await invoke(examples, fleet, Path(command[3]).stem, *command[4:])
        if marker == "converged-workflow":
            assert not fleet.commands
