# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the netplan article.

The scripts are imported from ``examples/articles/netplan`` and exercised against
``SimulatedHost``; the canonical container fence is executed straight from the
article. No SSH connection, netplan binary or network change is involved.
"""

import ast
import contextlib
import copy
import importlib
import io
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

from reemote import Host, OperationRequest, netplan, run, validate_inventory
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.netplan.netplan import (
    NetplanApplyCommand,
    NetplanFileInstallCommand,
    NetplanFileRemoveCommand,
    NetplanFileUploadCommand,
    NetplanGenerateCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/netplan.md"
EXAMPLES = ROOT / "examples/articles/netplan"
NAMES = (
    "netplan_article_common",
    "netplan_hello",
    "netplan_static_ip",
    "netplan_rendered",
    "netplan_dhcp",
    "netplan_vlan",
    "netplan_inspect",
    "netplan_apply_try",
    "netplan_cleanup",
)
SCRIPT_NAMES = NAMES[1:]
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
YAML_FENCE = re.compile(r"```yaml\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
    "persistent host state."
)
WRITE_EXAMPLES = ("netplan_static_ip", "netplan_rendered", "netplan_dhcp", "netplan_vlan")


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
    block = JSON_FENCE.search(ARTICLE.read_text(encoding="utf-8"))
    return json.loads(block[1])


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    commands = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            return super().execute_command(cmd, **kwargs)

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        monkeypatch.setattr(host, "aclose", AsyncMock())

    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        calls.append((dry, result))
        return result

    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "run", driver)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(examples["netplan_inspect"], "Host", factory)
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


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def without_module_docstring(source: str) -> ast.Module:
    tree = ast.parse(source)
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        tree.body.pop(0)
    return tree


async def invoke(examples, fleet, name, *args):
    argv = ["--inventory", str(fleet.path), *args]
    return await examples[name].main(argv)


async def transcript(examples, fleet, name, *args) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        await invoke(examples, fleet, name, *args)
    return buffer.getvalue().strip()


def seed_vendor_host(host: SimulatedHost) -> None:
    """Give the simulated host the vendor drop-in and merged view it ships with."""
    text = "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n"
    host.remote_files["/etc/netplan/50-cloud-init.yaml"] = text.encode()
    host.file_stats["/etc/netplan/50-cloud-init.yaml"] = {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(text),
    }
    host.netplan_config = "network:\n  version: 2\n  renderer: networkd\n"


def replay_lines(marker: str) -> list[list[str]]:
    tail = ARTICLE.read_text(encoding="utf-8").split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    plans = []
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"], line
        argv = command[4:]
        assert "--inventory" not in argv, line
        plans.append([Path(command[3]).stem, *argv, "--inventory", None])
    return plans


async def replay(examples, fleet, marker) -> None:
    for plan in replay_lines(marker):
        name, *argv = plan
        argv[argv.index(None)] = str(fleet.path)
        await examples[name].main(argv)


def changed_entries(report) -> list:
    return [entry for entry in report.log if entry.changed]


def test_title_intro_and_verbatim_canonical_section():
    text = ARTICLE.read_text(encoding="utf-8")
    alpine = (ROOT / "docs/articles/alpine.md").read_text(encoding="utf-8")
    canonical = section(alpine, HEADING).strip()

    assert text.startswith(
        "# Using Netplan with Python\n"
    )
    intro = text.split("\n## ", 1)[0]
    assert "Netplan is" in intro and "Reemote is" in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    for earlier, later in (
        ("## How netplan configures a network", "## The Reemote netplan module"),
        ("## The Reemote netplan module", "## Managing a static IP address in Python"),
        ("## Inventory for the netplan host", "## Runnable examples for the"),
        ("## Runnable examples for the", "## Write one static IPv4 address"),
    ):
        assert text.index(earlier) < text.index(later)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert "Using Netplan with Python: articles/netplan.md" in (
        ROOT / "mkdocs.yml"
    ).read_text()


async def test_canonical_fence_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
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
    module = types.ModuleType("netplan_canonical")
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
    assert capsys.readouterr().out.strip() == TEXT_FENCE.findall(
        ARTICLE.read_text(encoding="utf-8")
    )[0].strip()


def test_every_article_script_matches_its_runnable_file(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(blocks) == len(SCRIPT_NAMES) + 1
    documented = {}
    for block in blocks[1:]:
        first = block.splitlines()[0]
        assert first.startswith("# ")
        documented[first.removeprefix("# ").removesuffix(".py")] = block
    assert set(documented) == set(SCRIPT_NAMES)
    for name, block in documented.items():
        actual = without_module_docstring(
            (EXAMPLES / f"{name}.py").read_text(encoding="utf-8")
        )
        assert ast.dump(actual) == ast.dump(without_module_docstring(block)), name


@pytest.mark.parametrize("name", SCRIPT_NAMES)
def test_every_example_is_indexed_and_runs_its_own_help(name, tmp_path):
    text = ARTICLE.read_text(encoding="utf-8")
    assert f"[`{name}.py`]" in text
    assert f"examples/articles/netplan/{name}.py" in text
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


def test_inventory_selection_uses_ubuntu_family(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert [entry["host"] for entry in inventory] == ["ubuntu"]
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
    "netplan_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "netplan_static_ip": (
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanGenerateCommand,
    ),
    "netplan_rendered": (
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanGenerateCommand,
    ),
    "netplan_dhcp": (
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanGenerateCommand,
    ),
    "netplan_vlan": (
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanGenerateCommand,
    ),
}


@pytest.mark.parametrize("name", tuple(EXPECTED_FIRST))
async def test_deploys_preview_apply_and_converge(examples, fleet, name):
    module = examples[name]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert requests == list(module.deploy(host))
    for request in requests:
        assert isinstance(request, OperationRequest)
        hash(request)
        assert request.when == (fleet.common.is_ubuntu,)
        assert request.sudo.elevates() is (name != "netplan_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert not host.remote_files
    await invoke(examples, fleet, name, "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == EXPECTED_FIRST[name]
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_static_dropin_lands_private_and_validated(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["netplan_static_ip"]
    await invoke(examples, fleet, "netplan_static_ip", "--apply")
    dropin = fleet.common.STATIC_DROPIN
    assert host.remote_files[dropin] == module.STATIC_CONTENT.encode()
    assert host.file_stats[dropin] == {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(module.STATIC_CONTENT),
    }
    install = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, NetplanFileInstallCommand
    ))
    assert (install.dest, install.mode) == (dropin, 600)
    assert install.user is None and install.group is None
    assert install.spool.startswith("/tmp/reemote-netplan-")
    upload = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, NetplanFileUploadCommand
    ))
    assert upload.dest == install.spool
    assert upload.content == module.STATIC_CONTENT
    assert str(upload) == f"scp <netplan conf> -> {install.spool}"
    generate = next(
        cmd for _name, cmd in fleet.commands if isinstance(cmd, NetplanGenerateCommand)
    )
    assert generate.shell() == "netplan generate"
    assert not [path for path in host.remote_files if path.startswith("/tmp/")]
    assert "optional: true" in module.STATIC_CONTENT


async def test_rendered_document_is_a_pure_function_of_the_table(examples, fleet):
    module = examples["netplan_rendered"]
    again = module.render_document(module.LAB_INTERFACES, module.NAMESERVERS)
    assert again == module.DOCUMENT
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "netplan_rendered", "--apply")
    assert host.remote_files[fleet.common.LAB_DROPIN] == module.DOCUMENT.encode()
    article = ARTICLE.read_text(encoding="utf-8")
    rendered = next(
        block for block in YAML_FENCE.findall(article) if "lab1:alias" in block
    )
    assert rendered.strip() == module.DOCUMENT.strip()
    assert "metric: 100" in rendered and "metric: 200" in rendered


async def test_only_the_last_dhcp_write_validates(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "netplan_dhcp", "--apply")
    generates = [cmd for _name, cmd in fleet.commands if isinstance(
        cmd, NetplanGenerateCommand
    )]
    assert len(generates) == 1
    for path, content in examples["netplan_dhcp"].DHCP_LINKS:
        assert host.remote_files[path] == content.encode()
    assert "match:" in examples["netplan_dhcp"].DHCP_LINKS[0][1]
    assert "use-dns: false" in examples["netplan_dhcp"].DHCP_LINKS[1][1]


async def test_apply_is_stateless_and_offers_a_rollback_window(examples, fleet):
    module = examples["netplan_apply_try"]
    deploy = module.build_deploy()
    host = next(iter(fleet.hosts.values()))
    requests = list(deploy(host))
    assert len(requests) == 1
    assert requests[0].func is netplan.apply
    assert requests[0].kwargs["use_try"] is True
    assert requests[0].kwargs["timeout"] == module.DEFAULT_TIMEOUT

    await invoke(examples, fleet, "netplan_apply_try", "--apply")
    first = [cmd for _name, cmd in fleet.commands if isinstance(cmd, NetplanApplyCommand)]
    assert [cmd.shell() for cmd in first] == ["netplan try --timeout 90"]
    fleet.commands.clear()
    await invoke(examples, fleet, "netplan_apply_try", "--apply")
    second = [cmd for _name, cmd in fleet.commands if isinstance(cmd, NetplanApplyCommand)]
    assert [cmd.shell() for cmd in second] == ["netplan try --timeout 90"]
    assert changed_entries(fleet.calls[-1][1][1])
    fleet.commands.clear()
    await invoke(examples, fleet, "netplan_apply_try", "--direct", "--apply")
    direct = [cmd for _name, cmd in fleet.commands if isinstance(cmd, NetplanApplyCommand)]
    assert [cmd.shell() for cmd in direct] == ["netplan apply"]
    with pytest.raises(ValueError, match="positive"):
        module.build_deploy(timeout=0)


async def test_cleanup_removes_only_the_managed_dropins(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    seed_vendor_host(host)
    for name in WRITE_EXAMPLES:
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "netplan_cleanup", "--apply")
    removals = [cmd for _name, cmd in fleet.commands if isinstance(
        cmd, NetplanFileRemoveCommand
    )]
    assert sorted(cmd.path for cmd in removals) == sorted(fleet.common.MANAGED_DROPINS)
    assert list(host.remote_files) == ["/etc/netplan/50-cloud-init.yaml"]
    fleet.commands.clear()
    await invoke(examples, fleet, "netplan_cleanup", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_inspection_reads_the_four_facts(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    seed_vendor_host(host)
    result = await invoke(examples, fleet, "netplan_inspect")
    assert not fleet.commands
    row = result["ubuntu"]
    assert row["renderer"] == "networkd"
    assert row["files"] == ["/etc/netplan/50-cloud-init.yaml"]
    assert not any(row["managed"].values())
    assert row["config"] == "network:\n  version: 2\n  renderer: networkd"
    assert not examples["netplan_inspect"].managed_are_present(result)
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "netplan_inspect", "--check")
    assert exc.value.code == 1
    assert not fleet.commands
    for name in WRITE_EXAMPLES:
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    result = await invoke(examples, fleet, "netplan_inspect", "--check")
    assert examples["netplan_inspect"].managed_are_present(result)
    assert result["ubuntu"]["files"] == sorted(
        ["/etc/netplan/50-cloud-init.yaml", *fleet.common.MANAGED_DROPINS]
    )
    assert all(host.aclose.await_count for host in fleet.hosts.values())
    assert not fleet.commands


@pytest.mark.parametrize(
    "name", ("netplan_hello", *WRITE_EXAMPLES, "netplan_cleanup")
)
async def test_off_family_hosts_are_not_mutated(examples, name):
    host = SimulatedHost(name="off", family="RedHat")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "RedHat", "connection": {}}],
        examples[name].deploy,
        host_factory=lambda _entry: host,
    )
    assert not host.remote_files
    assert not host.file_stats
    assert not any(entry.changed for entry in report.log)


async def test_off_family_hosts_send_no_apply_command(examples):
    seen = []

    class Recording(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            seen.append(cmd)
            return super().execute_command(cmd, **kwargs)

    target = Recording(name="off", family="RedHat")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "RedHat", "connection": {}}],
        examples["netplan_apply_try"].build_deploy(),
        host_factory=lambda _entry: target,
    )
    assert not seen
    assert not any(entry.changed for entry in report.log)


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(fences) == 11
    out = await transcript(examples, fleet, "netplan_hello")
    assert out == fences[1]
    out = await transcript(examples, fleet, "netplan_static_ip")
    assert out == fences[2]
    out = await transcript(examples, fleet, "netplan_static_ip", "--apply")
    assert fences[3] in out
    out = await transcript(examples, fleet, "netplan_static_ip", "--apply")
    assert out == fences[4]
    out = await transcript(examples, fleet, "netplan_dhcp", "--apply")
    assert fences[5] in out
    out = await transcript(examples, fleet, "netplan_vlan", "--apply")
    assert fences[6] in out
    await transcript(examples, fleet, "netplan_rendered", "--apply")
    seed_vendor_host(next(iter(fleet.hosts.values())))
    out = await transcript(examples, fleet, "netplan_inspect", "--check")
    assert out == fences[7]
    out = await transcript(examples, fleet, "netplan_apply_try")
    assert out == fences[8]
    out = await transcript(examples, fleet, "netplan_apply_try", "--apply")
    assert fences[9] in out
    out = await transcript(examples, fleet, "netplan_cleanup", "--apply")
    assert fences[10] in out


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    seed_vendor_host(host)
    await replay(examples, fleet, "initial-workflow")
    assert sorted(host.remote_files) == sorted(
        [
            "/etc/netplan/50-cloud-init.yaml",
            "/tmp/reemote-hello.txt",
            "/tmp/reemote-host.txt",
            *fleet.common.MANAGED_DROPINS,
        ]
    )
    saved = copy.deepcopy(host.remote_files)
    fleet.commands.clear()
    before = len(fleet.calls)
    await replay(examples, fleet, "converged-workflow")
    assert not fleet.commands
    applied = [result for dry, result in fleet.calls[before:] if not dry]
    assert applied
    for _plans, report, _hosts in applied:
        assert not any(entry.changed for entry in report.log)
    assert saved == host.remote_files


def test_article_links_sources_and_omits_upstream_credits():
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for target in (
        "https://netplan.readthedocs.io/en/stable/",
        "https://netplan.readthedocs.io/en/stable/netplan-yaml/",
        "https://netplan.readthedocs.io/en/stable/examples/",
        "https://linuxize.com/post/netplan-configuration-on-ubuntu/",
        "https://wiki.debian.org/Netplan",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/netplan/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/netplan.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/systemd_networkd.md",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("oneuptime", "linux-postinstall", "geerling", "devopera"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
