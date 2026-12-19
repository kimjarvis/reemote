# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline execution of the files article's canonical and persistent-host examples."""

import ast
import copy
import hashlib
import importlib
import json
import re
import shlex
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from jinja2 import UndefinedError

from reemote import Host, OperationRequest, files, run, validate_inventory
from reemote.drivers import command_shell
from reemote.hosts import CommandError
from reemote.modules.files.files import (
    FileCommand,
    InstallCommand,
    InstallSpoolCommand,
    InstallValidateCommand,
    PutCommand,
    RemoveTreeCommand,
    _install_spool_path,
)
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/files.md"
EXAMPLES = ROOT / "examples/articles/files"
BUILDERS = (
    "files_hello",
    "files_layout",
    "files_payload",
    "files_links",
    "files_edits",
    "files_templates",
)
SCRIPTS = (*BUILDERS, "files_inspect", "files_cleanup")
NAMES = ("files_article_common", *SCRIPTS)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu, RedHat and Alpine hosts, so repeated runs demonstrate "
    "convergence against persistent host state."
)

# Every family the article claims to run on, so an escalation choice that only
# works on one of them fails here rather than on a reader's host.
FAMILIES = ("Ubuntu", "RedHat", "Alpine")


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
    return json.loads(
        re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    )


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    commands = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            result = super().execute_command(cmd, **kwargs)
            # The generic seam removes only an exact path; Linux rm -rf also
            # removes descendants. Keep this filesystem detail local to the lab.
            if isinstance(cmd, RemoveTreeCommand):
                self._purge_subtree(cmd.src)
            # SCP writes bytes in the generic seam but does not update the
            # separate presence store consumed by FileExists.
            if isinstance(cmd, PutCommand):
                self.existing_files.add(cmd.dest)
            return result

    hosts = {}
    for entry in inventory:
        host = FleetHost.from_inventory(entry)
        # The Alpine demo host ships no sudo at all, only a passwordless doas.
        # Seeding the probe seam per family is what makes an elevated fact read
        # ride the tool this suite picks for that family.
        host.privilege_tools = (
            {"doas": "usable"} if entry["family"] == "Alpine" else {"sudo": "usable"}
        )
        hosts[entry["host"]] = host
    for host in hosts.values():
        monkeypatch.setattr(host, "aclose", AsyncMock())
    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, dry=dry, host_factory=lambda entry: hosts[entry["host"]]
        )
        calls.append((dry, result))
        return result

    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "run", driver)
    monkeypatch.setattr(
        examples["files_inspect"],
        "Host",
        SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]]),
    )
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        calls=calls,
        inventory=inventory,
        path=path,
        common=common,
    )


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


def escalation(request: OperationRequest) -> str:
    """The escalation tool a request asks for, or ``""`` when it asks for none."""
    return next(
        (tool for tool in ("doas", "sudo", "su") if getattr(request, tool).elevates()),
        "",
    )


def deploy_for(module):
    if hasattr(module, "build_deploy"):
        return module.build_deploy()
    return module.deploy


def changed(report):
    return [entry for entry in report.log if entry.changed]


def state(host):
    return copy.deepcopy(
        (
            host.remote_files,
            host.file_stats,
            host.directory_stats,
            host.link_stats,
            host.links,
            host.same_files,
            host.existing_files,
        )
    )


async def replay(examples, fleet, marker):
    tail = ARTICLE.read_text().split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    results = []
    for line in block.splitlines():
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"]
        script = Path(command[3])
        assert script.parent == Path("examples/articles/files")
        results.append(await invoke(examples, fleet, script.stem, *command[4:]))
    return results


def test_article_structure_canonical_inventory_navigation_and_references():
    text = ARTICLE.read_text()
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    canonical = HEADING + alpine.split(HEADING, 1)[1].split("\n## ", 1)[0].rstrip()
    assert text.startswith("# Managing files on servers with Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "Reemote is" in intro and "files module" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert canonical + "\n\n" + BRIDGE in text
    assert text.index("## Inventory") < text.index("## Runnable examples")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert "### Files module background" in text
    assert ("Files", "articles/files.md") in nav_entries()
    for domain in ("gnu.org", "docs.python.org", "jinja.palletsprojects.com"):
        assert domain in text
    for source in ("spacelift", "ricetheme", "dev.to", "labex"):
        assert source not in text.lower()
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if "://" not in target and not target.startswith("#"):
            assert (ARTICLE.parent / target.split("#")[0]).exists(), target


async def test_canonical_fence_executes_and_matches_published_output(
    monkeypatch, capsys
):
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
    module = types.ModuleType("files_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def driver(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, dry=dry, host_factory=SimulatedHost.from_inventory
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", driver)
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


def test_all_script_and_asset_fences_match_files():
    text = ARTICLE.read_text()
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == len(SCRIPTS) + 1
    documented = {
        block.splitlines()[0].removeprefix("# "): block for block in blocks[1:]
    }
    assert set(documented) == {f"{name}.py" for name in SCRIPTS}
    for name, source in documented.items():
        assert ast.dump(ast.parse(source)) == ast.dump(
            ast.parse((EXAMPLES / name).read_text())
        )
    for language, asset in (("sh", "worker.sh"), ("jinja", "app.ini.j2")):
        fence = re.search(rf"```{language}\n(.*?)\n```", text, re.DOTALL)[1]
        assert fence == (EXAMPLES / "assets" / asset).read_text().rstrip("\n")


@pytest.mark.parametrize("name", SCRIPTS)
def test_example_index_and_independent_cli_help(name, tmp_path):
    assert f"[`{name}.py`]" in ARTICLE.read_text()
    assert name not in sys.stdlib_module_names
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout
    assert ("--check" if name == "files_inspect" else "--apply") in result.stdout


def test_inventory_is_real_ssh_and_loads_every_family(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert len(inventory) == 3
    assert [entry["family"] for entry in inventory] == list(FAMILIES)
    for entry in inventory:
        connection = entry["connection"]
        assert connection["connector"] == "ssh"
        assert connection["address"] not in ("localhost", "127.0.0.1")
        assert "known_hosts" not in connection
    common = examples[NAMES[0]]
    assert common.INVENTORY_PATH == ROOT / "inventory.json"
    assert set(common.BECOME_METHODS) == {entry["family"] for entry in inventory}
    # Nothing is filtered out by family: a mixed roster loads whole, in order.
    other = {"host": "other", "family": "RedHat", "connection": {}}
    another = {**inventory[0], "host": "another-ubuntu"}
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([other, *inventory, another]))
    assert common.load_inventory(path) == [other, *inventory, another]
    # An empty roster is a valid no-op rather than an error.
    path.write_text("[]")
    assert common.load_inventory(path) == []
    container = {
        "host": "container",
        "family": "Ubuntu",
        "connection": {
            "connector": "docker",
            "identifier": "ubuntu:24.04",
            "docker_cmd": "podman",
        },
    }
    path.write_text(json.dumps([container]))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


@pytest.mark.parametrize("name", SCRIPTS)
async def test_empty_inventory_makes_no_connections(name, examples, fleet, capsys):
    fleet.path.write_text("[]")
    await invoke(examples, fleet, name)
    assert "No hosts in the inventory" in capsys.readouterr().out
    assert not fleet.calls and not fleet.commands
    assert all(host.aclose.await_count == 0 for host in fleet.hosts.values())


def test_privilege_kwargs_picks_the_family_escalation_tool(examples):
    common = examples[NAMES[0]]
    assert common.BECOME_METHODS == {
        "Ubuntu": "sudo",
        "RedHat": "sudo",
        "Alpine": "doas",
    }
    privilege_kwargs = common.privilege_kwargs
    assert privilege_kwargs("Ubuntu") == {"sudo": True}
    assert privilege_kwargs("RedHat") == {"sudo": True}
    # A stock Alpine image ships no sudo, so the sudo spelling cannot elevate.
    assert privilege_kwargs("Alpine") == {"doas": True}
    # An unknown family falls back to the tool the rest of the fleet has.
    assert privilege_kwargs("Debian") == {"sudo": True}


@pytest.mark.parametrize("name", (*BUILDERS, "files_cleanup"))
def test_requests_are_stable_unguarded_and_escalate_per_family(name, examples):
    common = examples[NAMES[0]]
    deploy = deploy_for(examples[name])
    for family in FAMILIES:
        host = Host(name=f"host-{family.lower()}", family=family)
        first, second = list(deploy(host)), list(deploy(host))
        assert first and first == second
        for request in first:
            assert isinstance(request, OperationRequest)
            hash(request)
            # No family guard survives the widening: every host takes every request.
            assert request.when == ()
            assert request.when_failure(host) is None
            path = request.kwargs.get("path", request.kwargs.get("dest", ""))
            elevated = path.startswith("/etc/") or name == "files_cleanup"
            expected = common.BECOME_METHODS[family] if elevated else ""
            assert escalation(request) == expected, (family, request.name)


@pytest.mark.parametrize("name", (*BUILDERS, "files_cleanup"))
async def test_preview_is_read_only(name, examples, fleet):
    before = {name: state(host) for name, host in fleet.hosts.items()}
    assert await invoke(examples, fleet, name) is None
    assert [dry for dry, _ in fleet.calls] == [True]
    assert fleet.commands == []
    assert before == {name: state(host) for name, host in fleet.hosts.items()}


@pytest.mark.parametrize("name", BUILDERS)
async def test_each_builder_applies_independently_and_converges(name, examples, fleet):
    assert changed(await invoke(examples, fleet, name, "--apply"))
    assert [dry for dry, _ in fleet.calls] == [True, False]
    fleet.commands.clear()
    second = await invoke(examples, fleet, name, "--apply")
    assert not changed(second)
    assert not fleet.commands


async def test_hello_contents_and_layout_preserve_log(examples, fleet):
    common = fleet.common
    for host in fleet.hosts.values():
        host.remote_files[common.LOG_FILE] = b"keep existing log bytes\n"
    await invoke(examples, fleet, "files_hello", "--apply")
    await invoke(examples, fleet, "files_layout", "--apply")
    for host in fleet.hosts.values():
        assert (
            host.remote_files[f"{common.USER_DIR}/hello.txt"]
            == b"Hello from reemote!\n"
        )
        assert (
            host.remote_files[f"{common.USER_DIR}/host.txt"]
            == f"written on {host.name}\n".encode()
        )
        assert host.remote_files[common.LOG_FILE] == b"keep existing log bytes\n"
        assert host.file_stats[common.LOG_FILE]["mode"] == 640
        assert host.directory_stats[common.ROOT_DIR]["mode"] == 755
    for _ in range(2):
        report = await invoke(examples, fleet, "files_layout", "--touch", "--apply")
        assert len(changed(report)) == len(fleet.hosts)
        assert all(
            isinstance(cmd, FileCommand)
            for entry in changed(report)
            for cmd in entry.commands
        )


async def test_payload_freezes_local_read_and_uses_stable_stream(
    examples, fleet, monkeypatch
):
    module = examples["files_payload"]
    assert module.ASSET.read_text() == module.DEFAULT_CONTENT
    asset = Mock()
    asset.read_text.return_value = "#!/bin/sh\nprintf 'custom payload\\n'\n"
    monkeypatch.setattr(module, "ASSET", asset)
    await invoke(examples, fleet, "files_payload", "--apply")
    asset.read_text.assert_called_once_with(encoding="utf-8")
    for host in fleet.hosts.values():
        assert (
            host.remote_files[module.SCRIPT_FILE]
            == asset.read_text.return_value.encode()
        )
        assert (
            host.remote_files[f"{module.USER_DIR}/worker.sh"]
            == asset.read_text.return_value.encode()
        )
    deploy = module.build_deploy()
    host = next(iter(fleet.hosts.values()))
    a, b = list(deploy(host)), list(deploy(host))
    assert a[1].func is files.put
    assert a[1].kwargs["src"] is b[1].kwargs["src"]
    assert a[1].kwargs["src"].seekable()


async def test_payload_spool_validation_install_order_and_elevation(examples, fleet):
    report = await invoke(examples, fleet, "files_payload", "--apply")
    installs = [
        entry for entry in report.log if entry.name == "Install the protected script"
    ]
    assert len(installs) == len(fleet.hosts)
    for entry in installs:
        assert [type(cmd) for cmd in entry.commands] == [
            InstallSpoolCommand,
            InstallValidateCommand,
            InstallCommand,
        ]
        spool, validate, install = entry.commands
        # The transfer rides the login user whatever the family, while the two
        # shell steps carry that family's own escalation prefix on the wire.
        common = fleet.common
        family = fleet.hosts[entry.host].family
        become = common.privilege_kwargs(family)
        prefix = "sudo" if common.BECOME_METHODS[family] == "sudo" else "doas -n"
        assert command_shell(spool, **become).startswith("scp ")
        assert command_shell(validate, **become) == f"{prefix} sh -n {spool.dest}"
        assert command_shell(install, **become).startswith(f"{prefix} sh -c '")
        assert install.dest == common.SCRIPT_FILE
    assert all(
        not any("reemote-install-" in path for path in host.remote_files)
        for host in fleet.hosts.values()
    )


async def test_validation_failure_preserves_old_destination(examples, fleet):
    dest = fleet.common.SCRIPT_FILE
    spool = _install_spool_path(dest)
    for host in fleet.hosts.values():
        host.remote_files[dest] = b"old script\n"
        host.fail_validate.add(spool)
    with pytest.raises(CommandError):
        await invoke(examples, fleet, "files_payload", "--apply")
    for host in fleet.hosts.values():
        assert host.remote_files[dest] == b"old script\n"
    assert any(isinstance(cmd, InstallValidateCommand) for _, cmd in fleet.commands)
    assert not any(isinstance(cmd, InstallCommand) for _, cmd in fleet.commands)


@pytest.mark.parametrize(
    ("name", "path_name", "mode"),
    [
        ("files_payload", "SCRIPT_FILE", 755),
        ("files_edits", "ROOT_CONFIG", 600),
        ("files_templates", "TEMPLATE_FILE", 644),
    ],
)
async def test_metadata_drift_repaired_without_content_upload(
    name, path_name, mode, examples, fleet
):
    await invoke(examples, fleet, name, "--apply")
    path = getattr(fleet.common, path_name)
    for host in fleet.hosts.values():
        host.file_stats[path].update(user="supervisor", group="supervisor", mode=666)
    fleet.commands.clear()
    assert changed(await invoke(examples, fleet, name, "--apply"))
    assert not any(
        isinstance(cmd, (InstallSpoolCommand, PutCommand)) for _, cmd in fleet.commands
    )
    for host in fleet.hosts.values():
        row = host.file_stats[path]
        assert (row["user"], row["group"], row["mode"]) == ("root", "root", mode)


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        (None, "workers = 4\n"),
        ("", "workers = 4\n"),
        ("workers=1", "workers = 4\n"),
        ("# workers = 1\nport = 80\n", "# workers = 1\nport = 80\nworkers = 4\n"),
        ("workers=1\n\nworkers = 9\nport=80\n", "workers = 4\n\nport=80\n"),
        ("  workers = 2\r\nlabel = example\r\n", "workers = 4\nlabel = example\n"),
    ],
)
def test_transform_preserves_unowned_lines_and_has_a_fixed_point(
    original, expected, examples
):
    transform = examples["files_edits"].ensure_workers
    assert transform(original) == expected
    assert transform(expected) == expected


async def test_edit_and_transform_use_distinct_write_paths_and_private_readback(
    examples, fleet
):
    common = fleet.common
    for host in fleet.hosts.values():
        for path in (common.USER_CONFIG, common.ROOT_CONFIG):
            host.remote_files[path] = b"# keep\nworkers=1\nport=80\nworkers=9\n"
    report = await invoke(examples, fleet, "files_edits", "--apply")
    for entry in report.log:
        if entry.name == "Edit the login-owned configuration":
            assert [type(cmd) for cmd in entry.commands] == [PutCommand]
        if entry.name == "Transform the protected configuration":
            assert [type(cmd) for cmd in entry.commands] == [
                InstallSpoolCommand,
                InstallCommand,
            ]
    for host in fleet.hosts.values():
        for path in (common.USER_CONFIG, common.ROOT_CONFIG):
            assert host.remote_files[path] == b"# keep\nworkers = 4\nport=80\n"
        assert not host.login_can_read(common.ROOT_CONFIG)
    fleet.commands.clear()
    assert not changed(await invoke(examples, fleet, "files_edits", "--apply"))
    assert not fleet.commands


async def test_template_exact_render_and_single_render_before_run(
    examples, fleet, monkeypatch
):
    module = examples["files_templates"]
    expected = (
        "# Rendered locally; this file configures no running service.\n"
        "[app]\nlabel = files-lab\nport = 8080\n"
        "peer_1 = 127.0.0.1\npeer_2 = 192.0.2.10\n"
    )
    assert module.render_config() == expected
    assert "label = A&B" in module.render_config(label="A&B", peers=())
    render = Mock(wraps=module.render_config)
    monkeypatch.setattr(module, "render_config", render)
    await invoke(examples, fleet, "files_templates", "--apply")
    render.assert_called_once_with()
    assert all(
        host.remote_files[module.TEMPLATE_FILE] == expected.encode()
        for host in fleet.hosts.values()
    )


async def test_undefined_template_variable_fails_before_connections(
    examples, fleet, monkeypatch, tmp_path
):
    (tmp_path / "app.ini.j2").write_text("label = {{ missing_variable }}\n")
    monkeypatch.setattr(examples["files_templates"], "ASSETS", tmp_path)
    with pytest.raises(UndefinedError, match="missing_variable"):
        await invoke(examples, fleet, "files_templates", "--apply")
    assert not fleet.calls and not fleet.commands


async def test_inspection_absence_and_probe_error_close_hosts(
    examples, fleet, monkeypatch
):
    module = examples["files_inspect"]
    rows = await invoke(examples, fleet, "files_inspect")
    assert not module.lab_is_ready(rows)
    assert not module.lab_is_ready({})
    assert all(row["metadata"] is None for row in rows.values())
    with pytest.raises(SystemExit) as error:
        await invoke(examples, fleet, "files_inspect", "--check")
    assert error.value.code == 1
    for host in fleet.hosts.values():
        assert host.aclose.await_count == 2
        host.aclose.reset_mock()
    monkeypatch.setattr(
        module, "collect", AsyncMock(side_effect=RuntimeError("probe failed"))
    )
    with pytest.raises(RuntimeError, match="probe failed"):
        await invoke(examples, fleet, "files_inspect")
    for host in fleet.hosts.values():
        host.aclose.assert_awaited_once()
    assert not fleet.commands


async def test_complete_documented_workflow_converges_inspects_and_cleans(
    examples, fleet
):
    common = fleet.common
    sentinel = "/etc/reemote-files-article-unrelated/keep.txt"
    for host in fleet.hosts.values():
        host.remote_files[sentinel] = b"do not remove\n"
    results = await replay(examples, fleet, "apply-workflow")
    rows = results[-1]
    assert examples["files_inspect"].lab_is_ready(rows)
    for row in rows.values():
        assert (
            row["sha256"]
            == hashlib.sha256(
                examples["files_payload"].DEFAULT_CONTENT.encode()
            ).hexdigest()
        )
        assert row["same_inode"]
        assert row["links"] == dict.fromkeys(common.LINKS, common.RELEASE_FILE)
        assert row["metadata"]["mode"] == 600
    fleet.commands.clear()
    repeated = await replay(examples, fleet, "apply-workflow")
    assert all(not changed(report) for report in repeated[:-1])
    assert not fleet.commands
    # The check must reject ownership/mode, required text and link drift.
    for key, value in (
        ("metadata", {"user": "root", "group": "root", "mode": 644}),
        ("content", "workers = 1\n"),
        ("same_inode", False),
        ("links", dict.fromkeys(common.LINKS, "/wrong")),
    ):
        drifted = copy.deepcopy(rows)
        drifted[next(iter(rows))][key] = value
        assert not examples["files_inspect"].lab_is_ready(drifted)
    before = {name: state(host) for name, host in fleet.hosts.items()}
    await invoke(examples, fleet, "files_cleanup")
    assert before == {name: state(host) for name, host in fleet.hosts.items()}
    assert not fleet.commands
    cleaned = await replay(examples, fleet, "cleanup-workflow")
    assert changed(cleaned[1]) and not changed(cleaned[2])
    assert not examples["files_inspect"].lab_is_ready(cleaned[3])
    for host in fleet.hosts.values():
        assert host.remote_files == {sentinel: b"do not remove\n"}
        assert not host.links and not host.same_files
        assert common.ROOT_DIR not in host.directory_stats
        assert common.USER_DIR not in host.directory_stats
