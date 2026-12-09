# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute the uv article's examples offline, including every optional policy."""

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

from reemote import Host, OperationRequest, run, uv, validate_inventory
from reemote.modules.files.files import RemoveTreeCommand
from reemote.modules.snap.snap import SnapInstallCommand
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/uv.md"
EXAMPLES = ROOT / "examples/articles/uv"
BASELINE = ("uv_hello", "uv_bootstrap", "uv_python", "uv_environment", "uv_packages", "uv_tools")
SCRIPTS = (*BASELINE, "uv_inspect", "uv_maintenance", "uv_cleanup")
NAMES = ("uv_article_common", *SCRIPTS)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the examples below reuse the same "
    "Ubuntu hosts, so repeated runs demonstrate convergence against persistent host "
    "state. The existing-container demonstration mentioned above belongs to the "
    "[Alpine walkthrough](https://reemote.org/articles/alpine/); here, SSH provides the persistent "
    "connection target."
)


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
    return json.loads(re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1])


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    common = examples[NAMES[0]]
    commands = []
    calls = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            # The generic seam deliberately has no cross-module installation or
            # filesystem effects. Model only those extra dependencies for this lab.
            if type(cmd).__name__.startswith("Uv"):
                assert self.uv_install, "uv must be bootstrapped before use"
            if isinstance(cmd, (uv.UvPipInstallCommand, uv.UvPipRequirementsCommand)):
                assert cmd.venv == common.VENV
                assert common.VENV in self.uv_venvs
            commands.append((self.name, cmd))
            result = super().execute_command(cmd, **kwargs)
            if isinstance(cmd, SnapInstallCommand) and "astral-uv" in cmd.packages:
                self.uv_install.update(version="0.12.21", tool_bin_dir="/home/lab/.local/bin")
            if isinstance(cmd, uv.UvVenvCreateCommand):
                self.existing_files.add(f"{cmd.path}/bin/activate")
            if isinstance(cmd, uv.UvVenvRemoveCommand):
                self.existing_files.discard(f"{cmd.path}/bin/activate")
                self.uv_packages.clear()
            if isinstance(cmd, RemoveTreeCommand):
                self._purge_subtree(cmd.src)
            return result

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        monkeypatch.setattr(host, "aclose", AsyncMock())
        host.uv_available_pythons = {
            "cpython-3.13.10-linux-x86_64-gnu": {
                "key": "cpython-3.13.10-linux-x86_64-gnu",
                "implementation": "cpython", "version": "3.13.10",
            }
        }

    async def driver(entries, deploy, *, dry=False):
        result = await run(entries, deploy, dry=dry,
                           host_factory=lambda entry: hosts[entry["host"]])
        calls.append((dry, deploy, result))
        return result

    monkeypatch.setattr(common, "run", driver)
    monkeypatch.setattr(examples["uv_inspect"], "Host", SimpleNamespace(
        from_inventory=lambda entry: hosts[entry["host"]]))
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(common=common, hosts=hosts, commands=commands,
                           calls=calls, path=path, inventory=inventory)


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


async def replay(examples, fleet, marker):
    tail = ARTICLE.read_text().split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    results = []
    for line in block.splitlines():
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"]
        path = Path(command[3])
        assert path.parent == Path("examples/articles/uv")
        results.append(await invoke(examples, fleet, path.stem, *command[4:]))
    return results


def test_article_contract_links_and_navigation():
    text = ARTICLE.read_text()
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    canonical = alpine.split(HEADING, 1)[1].split("\n## ", 1)[0].rstrip()
    section = text.split(HEADING, 1)[1].split("\n## ", 1)[0].rstrip()
    assert section == canonical + "\n\n" + BRIDGE
    assert text.startswith("# Managing Python on servers using Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "uv is" in intro and "Reemote is" in intro and "uv module" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert text.index("## Inventory") < text.index("## Runnable examples")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[1].startswith("References")
    assert "### uv module background" in text
    assert (
        "        - Managing Python on servers using Python: articles/uv.md"
    ) in (ROOT / "mkdocs.yml").read_text()
    assert "docs.astral.sh/uv/" in text
    assert "TheRealBecks" not in text and "uv-ansible-example" not in text
    assert ":::example:" not in text and ":::canonical:::" not in text
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if "://" not in target and not target.startswith("#"):
            assert (ARTICLE.parent / target.split("#")[0]).exists(), target
    for name in ("Info", "Pythons", "AvailablePythons", "Packages", "Tools",
                 "pythons", "venv", "packages", "tools", "tools_update_shell", "tools_upgrade_all"):
        assert f"uv.{name}" in text


def test_all_python_fences_match_runnable_sources():
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == len(SCRIPTS) + 1
    documented = {block.splitlines()[0].removeprefix("# "): block for block in blocks[1:]}
    assert set(documented) == {f"{name}.py" for name in SCRIPTS}
    for name, source in documented.items():
        assert ast.dump(ast.parse(source)) == ast.dump(ast.parse((EXAMPLES / name).read_text()))
        assert f"[`{name}`]" in ARTICLE.read_text()


async def test_canonical_fence_executes_and_reproduces_transcript(monkeypatch, capsys):
    tree = ast.parse(PYTHON_FENCE.findall(ARTICLE.read_text())[0])
    assert ast.unparse(tree.body[-1]) == "asyncio.run(main())"
    tree.body.pop()
    module = types.ModuleType("uv_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def driver(inventory, deploy, *, dry=False):
        result = await run(inventory, deploy, dry=dry, host_factory=SimulatedHost.from_inventory)
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", driver)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert host.remote_files["/tmp/reemote-host.txt"] == f"written on {host.name}\n".encode()
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


@pytest.mark.parametrize("name", SCRIPTS)
def test_script_help_is_independent(name, tmp_path):
    result = subprocess.run([sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout
    assert ("--check" if name == "uv_inspect" else "--apply") in result.stdout
    assert name not in sys.stdlib_module_names


def test_inventory_selects_all_real_ubuntu_hosts(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert len(inventory) == 2
    for entry in inventory:
        assert entry["family"] == "Ubuntu"
        assert entry["connection"]["connector"] == "ssh"
        assert "known_hosts" not in entry["connection"]
        assert entry["connection"]["address"] not in ("localhost", "127.0.0.1")
    common = examples[NAMES[0]]
    assert common.INVENTORY_PATH == ROOT / "inventory.json"
    other = {"host": "other", "family": "RedHat", "connection": {}}
    extra = {**inventory[0], "host": "another-ubuntu"}
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([other, *inventory, extra]))
    assert common.load_inventory(path) == [*inventory, extra]
    path.write_text(json.dumps([{**inventory[0], "connection": {
        "connector": "docker", "identifier": "ubuntu:24.04", "docker_cmd": "podman",
    }}]))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


@pytest.mark.parametrize("name", SCRIPTS)
async def test_empty_selection_is_a_noop(name, examples, fleet):
    fleet.path.write_text('[{"host": "other", "family": "RedHat", "connection": {}}]')
    args = ("--update-shell",) if name == "uv_maintenance" else ()
    for mode in ((), ("--check",) if name == "uv_inspect" else ("--apply",)):
        result = await invoke(examples, fleet, name, *args, *mode)
        if name == "uv_inspect":
            assert result == {}
        else:
            assert result is None
    assert fleet.calls == [] and fleet.commands == []
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


@pytest.mark.parametrize("name", BASELINE)
async def test_standalone_preview_apply_and_convergence(name, examples, fleet):
    assert await invoke(examples, fleet, name) == []
    assert fleet.commands == []
    assert all(dry for dry, _, _ in fleet.calls)
    reports = await invoke(examples, fleet, name, "--apply")
    assert any(report.changed for report in reports)
    fleet.commands.clear()
    reports = await invoke(examples, fleet, name, "--apply")
    assert reports and all(not report.changed for report in reports)
    assert fleet.commands == []


async def test_workflows_converge_inspect_and_cleanup(examples, fleet):
    for host in fleet.hosts.values():
        host.remote_files["/tmp/unrelated"] = b"keep me"
        host.uv_tools["unrelated"] = {"name": "unrelated", "version": "1.0", "entrypoints": []}
    initial = await replay(examples, fleet, "initial-workflow")
    assert examples["uv_inspect"].lab_is_ready(initial[-1])
    for host in fleet.hosts.values():
        assert host.uv_packages == {"six": "1.17.0", "packaging": "25.0"}
        assert fleet.common.VENV in host.uv_venvs
        assert host.remote_files[f"{fleet.common.LAB}/host.txt"] == f"written on {host.name}\n".encode()
    fleet.commands.clear()
    repeated = await replay(examples, fleet, "converged-workflow")
    assert all(not report.changed for reports in repeated for report in reports)
    assert fleet.commands == []
    await replay(examples, fleet, "optional-workflow")
    assert fleet.commands == []
    removed, repeated_removal, rows = await replay(examples, fleet, "cleanup-workflow")
    assert any(report.changed for report in removed)
    assert all(not report.changed for report in repeated_removal)
    assert not examples["uv_inspect"].lab_is_ready(rows)
    for host in fleet.hosts.values():
        assert not host.uv_venvs and not host.uv_packages
        assert set(host.uv_tools) == {"unrelated"}
        assert host.uv_pythons and host.uv_install
        assert host.remote_files["/tmp/unrelated"] == b"keep me"
        assert not any(path.startswith(fleet.common.LAB + "/") for path in host.remote_files)


async def test_preview_stops_before_unavailable_facts(examples, fleet, monkeypatch):
    await invoke(examples, fleet, "uv_bootstrap", "--apply")
    fleet.commands.clear()
    packages_read = AsyncMock(side_effect=AssertionError("must not query a missing venv"))
    monkeypatch.setattr(uv.Packages, "process", packages_read)
    await invoke(examples, fleet, "uv_packages")
    packages_read.assert_not_awaited()
    assert not fleet.commands
    assert not any(host.uv_pythons for host in fleet.hosts.values())


async def test_failed_bootstrap_does_not_run_later_stages(examples, fleet, monkeypatch):
    original = fleet.common.run

    async def fail(entries, deploy, *, dry=False):
        if deploy is examples["uv_bootstrap"].deploy and not dry:
            raise RuntimeError("download unavailable")
        return await original(entries, deploy, dry=dry)

    monkeypatch.setattr(fleet.common, "run", fail)
    with pytest.raises(RuntimeError, match="download unavailable"):
        await invoke(examples, fleet, "uv_packages", "--apply")
    assert not any(type(cmd).__name__.startswith("Uv") for _, cmd in fleet.commands)


async def test_requirements_always_runs_but_file_converges(examples, fleet):
    for _ in range(2):
        reports = await invoke(examples, fleet, "uv_packages", "--requirements", "--apply")
    assert all(not report.changed for report in reports[:-1])
    assert reports[-1].changed
    for entry in reports[-1].log:
        assert entry.commands == (uv.UvPipRequirementsCommand(
            path=fleet.common.REQUIREMENTS, venv=fleet.common.VENV),)
        assert not entry.sudo
    for host in fleet.hosts.values():
        assert host.remote_files[fleet.common.REQUIREMENTS] == b"six==1.17.0\npackaging==25.0\n"


async def test_latest_python_resolves_catalogue_then_converges(examples, fleet):
    reports = await invoke(examples, fleet, "uv_python", "--latest", "--apply")
    assert all(entry.commands == (uv.UvPythonInstallCommand(version="3.13.10"),)
               for entry in reports[-1].log)
    reports = await invoke(examples, fleet, "uv_python", "--latest", "--apply")
    assert all(not report.changed for report in reports)


async def test_maintenance_policies_are_explicit(examples, fleet):
    with pytest.raises(SystemExit) as error:
        await invoke(examples, fleet, "uv_maintenance", "--apply")
    assert error.value.code == 2
    for _ in range(2):
        reports = await invoke(examples, fleet, "uv_maintenance", "--upgrade-all", "--apply")
        assert reports[-1].changed
        assert all(entry.commands == (uv.UvToolUpgradeAllCommand(),) for entry in reports[-1].log)
    reports = await invoke(examples, fleet, "uv_maintenance", "--update-shell", "--apply")
    assert reports[-1].changed
    reports = await invoke(examples, fleet, "uv_maintenance", "--update-shell", "--apply")
    assert all(not report.changed for report in reports)


async def test_maintenance_without_a_choice_previews_both_policies(examples, fleet):
    """A bare run shows the two account-wide policies instead of exiting 2.

    Only ``--apply`` has to pick one, because both of them change the login. The
    prerequisites and the shell policy have to converge first: a preview stops at
    the first stage that would change something, which is the article's own
    dependency rule rather than a property of this CLI.
    """
    maintenance = examples["uv_maintenance"]
    await invoke(examples, fleet, "uv_bootstrap", "--apply")
    await invoke(examples, fleet, "uv_maintenance", "--update-shell", "--apply")
    fleet.calls.clear()
    fleet.commands.clear()
    assert await invoke(examples, fleet, "uv_maintenance") == []
    assert [stage for _, stage, _ in fleet.calls][-2:] == [
        maintenance.update_shell,
        maintenance.upgrade_tools,
    ]
    assert all(dry for dry, _, _ in fleet.calls)
    assert not fleet.commands
    fleet.calls.clear()
    await invoke(examples, fleet, "uv_maintenance", "--upgrade-all")
    assert [stage for _, stage, _ in fleet.calls][-1:] == [maintenance.upgrade_tools]


async def test_cleanup_bootstraps_before_it_removes(examples, fleet):
    """The teardown asks uv what tools it has, so the prerequisite has to lead.

    ``uv.tools`` plans against ``uv tool list``, and the read-only phase gathers
    it before any request runs, so on a host that never installed uv the bare
    preview exits 127 -- the failing row in the issue #125 sweep. The venv and lab
    removals are guarded existence probes that would only report no change. The
    cleanup chain now leads with the article's bootstrap stages, which is where a
    preview of an unbootstrapped host stops.
    """
    bootstrap = examples["uv_bootstrap"]
    assert await invoke(examples, fleet, "uv_cleanup") == []
    assert [deploy for _, deploy, _ in fleet.calls] == [bootstrap.install_snapd]
    assert not any(type(cmd).__name__.startswith("Uv") for _, cmd in fleet.commands)


async def test_inspection_applies_the_bootstrap_before_gathering(examples, fleet, monkeypatch):
    """All five uv facts shell out to uv, so the read needs the binary first.

    The gather is the whole script -- a read-only run has no later stage that could
    install the tool, which is why the sweep's bare row raised on the missing
    executable. The article's own bootstrap stages therefore run for real ahead of
    the first fact, and the host ends the inspection carrying uv.
    """
    bootstrap = examples["uv_bootstrap"]
    original = examples["uv_inspect"].collect
    seen = []

    async def spy(hosts):
        seen.extend(fleet.calls)
        return await original(hosts)

    monkeypatch.setattr(examples["uv_inspect"], "collect", spy)
    rows = await invoke(examples, fleet, "uv_inspect")
    assert [deploy for _, deploy, _ in seen] == [
        stage for _, stage in bootstrap.STAGES for _ in (0, 1)
    ]
    assert [dry for dry, _, _ in seen] == [True, False] * len(bootstrap.STAGES)
    assert rows and all(host.uv_install for host in fleet.hosts.values())


async def test_inspection_fails_check_on_absent_environment_and_closes(examples, fleet):
    with pytest.raises(SystemExit) as error:
        await invoke(examples, fleet, "uv_inspect", "--check")
    assert error.value.code == 1
    for host in fleet.hosts.values():
        # The prerequisite pass and the gather each close what they opened, so the
        # pin is that the host was closed, not how many times.
        host.aclose.assert_awaited()


async def test_inspection_closes_when_a_fact_fails(examples, fleet, monkeypatch):
    monkeypatch.setattr(examples["uv_inspect"], "gather_fact",
                        AsyncMock(side_effect=RuntimeError("probe failed")))
    with pytest.raises(RuntimeError, match="probe failed"):
        await invoke(examples, fleet, "uv_inspect")
    for host in fleet.hosts.values():
        host.aclose.assert_awaited()


def test_inspection_rejects_version_drift(examples):
    inspect = examples["uv_inspect"]
    good = {"h": {"info": {"version": "0.12.21"}, "venv_present": True,
                  "pythons": [{"managed": True, "version": "3.13.10"}],
                  "packages": [{"name": "six", "version": "1.17.0"}, {"name": "packaging", "version": "25.0"}],
                  "tools": [{"name": "pycowsay", "version": "0.0.0.2"}]}}
    assert inspect.lab_is_ready(good)
    for category in ("packages", "tools", "pythons"):
        drift = copy.deepcopy(good)
        drift["h"][category][0]["version"] = "0.0.0"
        assert not inspect.lab_is_ready(drift)
    assert not inspect.lab_is_ready({})


async def test_request_schema_guards_and_privilege_boundary(examples):
    found = set()
    for module in examples.values():
        for value in vars(module).values():
            if not callable(value) or getattr(value, "__module__", None) != module.__name__:
                continue
            if not inspect.isgeneratorfunction(value):
                continue
            requests = list(value(Host(name="h", family="Ubuntu")))
            assert requests
            for request in requests:
                assert isinstance(request, OperationRequest)
                hash(request)
                assert request.when == (examples[NAMES[0]].is_ubuntu,)
                if request.func.__module__.endswith("uv.uv"):
                    found.add(request.func.__name__)
                    assert not request.sudo.elevates() and request.env == ()
            _, report, _ = await run(
                [{"host": "other", "family": "RedHat", "connection": {}}], value,
                host_factory=SimulatedHost.from_inventory)
            assert all(entry.skipped and not entry.commands for entry in report.log)
    assert found == {"pythons", "venv", "packages", "tools", "tools_update_shell", "tools_upgrade_all"}
