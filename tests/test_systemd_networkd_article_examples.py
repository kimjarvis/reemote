# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the systemd_networkd article.

The scripts are imported from ``examples/articles/systemd_networkd`` and exercised
against ``SimulatedHost``; the canonical container fence is executed straight from
the article. No SSH connection, networkd daemon or network change is involved.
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

from reemote import (
    Host,
    OperationError,
    OperationRequest,
    run,
    systemd,
    systemd_networkd,
    validate_inventory,
)
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from reemote.modules.systemd_networkd.systemd_networkd import (
    NetworkctlCommand,
    NetworkdFileInstallCommand,
    NetworkdFileRemoveCommand,
    NetworkdFileUploadCommand,
)
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/systemd_networkd.md"
EXAMPLES = ROOT / "examples/articles/systemd_networkd"
NAMES = (
    "systemd_networkd_article_common",
    "systemd_networkd_hello",
    "systemd_networkd_service",
    "systemd_networkd_static",
    "systemd_networkd_rendered",
    "systemd_networkd_dhcp",
    "systemd_networkd_bond",
    "systemd_networkd_inspect",
    "systemd_networkd_activate",
    "systemd_networkd_cleanup",
)
SCRIPT_NAMES = NAMES[1:]
WRITE_EXAMPLES = (
    "systemd_networkd_static",
    "systemd_networkd_rendered",
    "systemd_networkd_dhcp",
    "systemd_networkd_bond",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
INI_FENCE = re.compile(r"```ini\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence "
    "against persistent host state."
)
HEADINGS = (
    "Try the canonical example first",
    "How systemd-networkd configures a link",
    "The Reemote systemd_networkd module",
    "Managing network services from Python",
    "Inventory for the systemd_networkd host",
    "Runnable examples for the inventory hosts",
    "Run the canonical pair on a real host",
    "Keep the daemon running and enabled",
    "Write one static IPv4 unit",
    "Render units on the control side",
    "Keep a DHCP link predictable, and stage a .link file",
    "Layer a bond, a VLAN and a bridge",
    "Inspect the result",
    "Drive the running daemon",
    "Remove the managed units",
    "Test the examples, then check convergence",
    "Implementation summary",
    "References",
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
    block = JSON_FENCE.search(ARTICLE.read_text(encoding="utf-8"))
    return json.loads(block[1])


def seed_links(host: SimulatedHost) -> None:
    """Give the simulated host the loopback row ``networkctl list`` always prints."""
    host.networkd_links = {
        "lo": {
            "index": 1,
            "type": "loopback",
            "administrative_state": "unmanaged",
            "operational_state": "carrier",
            "up": True,
            "mac": None,
            "addresses": ["127.0.0.1/8", "127.0.0.53/8", "::1/128"],
            "network_file": None,
        },
    }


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
        seed_links(host)
        # The article's host is one the daemon is driven through: ``networkctl`` sits
        # on its PATH, which is the presence ``has_networkctl`` guards on.
        host.command_paths["networkctl"] = "/usr/bin/networkctl"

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
    monkeypatch.setattr(examples["systemd_networkd_inspect"], "Host", factory)
    # The harness opens its own hosts for the presence probe; reuse the same ones.
    monkeypatch.setattr(common, "Host", factory)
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


@pytest.fixture(autouse=True)
def unfilled_networkctl_snapshot(examples):
    """Start each test with the probe unrun, so a guard cannot ride on a neighbour."""
    examples[NAMES[0]].NETWORKCTL.clear()
    yield


def mark_cli(examples, *names: str) -> None:
    """Record what ``capture_networkctl`` would have probed, without opening SSH."""
    examples[NAMES[0]].NETWORKCTL.update({name: True for name in names})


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


def networkctl_commands(fleet, action: str | None = None):
    return [
        cmd
        for _name, cmd in fleet.commands
        if isinstance(cmd, NetworkctlCommand)
        and (action is None or cmd.action == action)
    ]


def test_title_intro_and_verbatim_canonical_section():
    text = ARTICLE.read_text(encoding="utf-8")
    alpine = (ROOT / "docs/articles/alpine.md").read_text(encoding="utf-8")
    canonical = section(alpine, HEADING).strip()

    assert text.startswith(
        "# Use systemd_networkd to manage network services in Python\n"
    )
    intro = text.split("\n## ", 1)[0]
    assert "systemd-networkd" in intro and "Reemote is" in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    found = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert found == list(HEADINGS)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert (
        "systemd_networkd",
        "articles/systemd_networkd.md",
    ) in nav_entries()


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
    module = types.ModuleType("systemd_networkd_canonical")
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
    assert f"examples/articles/systemd_networkd/{name}.py" in text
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


def test_inventory_selection_keeps_supported_families(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert [entry["host"] for entry in inventory] == ["ubuntu"]
    assert all(entry["family"] == "Ubuntu" for entry in inventory)
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    common = examples[NAMES[0]]
    assert common.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    path = tmp_path / "inventory.json"
    ubuntu = {"host": "ubuntu", "family": "Ubuntu", "connection": {"connector": "ssh"}}
    redhat = {"host": "rh", "family": "RedHat", "connection": {"connector": "ssh"}}
    alpine = {"host": "alpine", "family": "Alpine", "connection": {"connector": "ssh"}}
    path.write_text(json.dumps([ubuntu, redhat, alpine]))
    # Both systemd families load; the OpenRC family is dropped, not failed on.
    assert [entry["host"] for entry in common.load_inventory(path)] == ["ubuntu", "rh"]
    assert common.is_ubuntu_or_redhat(Host(name="h", family="Ubuntu"))
    assert common.is_ubuntu_or_redhat(Host(name="h", family="RedHat"))
    assert not common.is_ubuntu_or_redhat(Host(name="h", family="Alpine"))
    # An inventory with no supported host is a valid no-op, not an error.
    path.write_text(json.dumps([alpine]))
    assert common.load_inventory(path) == []
    docker = dict(redhat, connection={"connector": "docker", "identifier": "rockylinux:9"})
    path.write_text(json.dumps([docker]))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


def _pair():
    return (NetworkdFileUploadCommand, NetworkdFileInstallCommand)


EXPECTED_FIRST = {
    "systemd_networkd_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "systemd_networkd_static": (*_pair(), NetworkctlCommand),
    "systemd_networkd_rendered": (*_pair(), *_pair(), NetworkctlCommand),
    "systemd_networkd_dhcp": (*_pair(), NetworkctlCommand, *_pair()),
    "systemd_networkd_bond": (*_pair(),) * 7 + (*_pair(), NetworkctlCommand),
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
        assert request.when == (fleet.common.is_ubuntu_or_redhat,)
        assert request.sudo.elevates() is (name != "systemd_networkd_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert not host.remote_files
    await invoke(examples, fleet, name, "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == EXPECTED_FIRST[name]
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_static_unit_lands_readable_and_reloaded(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["systemd_networkd_static"]
    await invoke(examples, fleet, "systemd_networkd_static", "--apply")
    path = f"{fleet.common.NETWORK_DIR}/{fleet.common.STATIC_UNIT}"
    assert host.remote_files[path] == module.STATIC_CONTENT.encode()
    assert host.file_stats[path] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(module.STATIC_CONTENT),
    }
    install = next(
        cmd for _name, cmd in fleet.commands
        if isinstance(cmd, NetworkdFileInstallCommand)
    )
    assert install.dest == path
    assert install.spool.startswith("/tmp/reemote-systemd-networkd-")
    upload = next(
        cmd for _name, cmd in fleet.commands
        if isinstance(cmd, NetworkdFileUploadCommand)
    )
    assert upload.dest == install.spool
    assert upload.content == module.STATIC_CONTENT
    assert str(upload) == f"scp <networkd unit> -> {install.spool}"
    reloads = networkctl_commands(fleet, "reload")
    assert [cmd.shell() for cmd in reloads] == ["networkctl reload"]
    assert not [p for p in host.remote_files if p.startswith("/tmp/")]
    assert "Name=eth1" in module.STATIC_CONTENT
    reason = fleet.calls[-1][1][1].log[0].reason
    assert reason == f"networkd unit {path} missing or differs from the content"
    article = ARTICLE.read_text(encoding="utf-8")
    assert any(
        block.strip() == module.STATIC_CONTENT.strip()
        for block in INI_FENCE.findall(article)
    )


async def test_static_second_pass_neither_writes_nor_reloads(examples, fleet):
    await invoke(examples, fleet, "systemd_networkd_static", "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_static", "--apply")
    assert not fleet.commands
    path = f"{fleet.common.NETWORK_DIR}/{fleet.common.STATIC_UNIT}"
    assert fleet.calls[-1][1][1].log[0].reason == (
        f"networkd unit already up to date ({path})"
    )


async def test_rendered_documents_are_a_pure_function_of_the_table(examples, fleet):
    module = examples["systemd_networkd_rendered"]
    again = tuple(
        (filename, module.render_unit(sections))
        for filename, sections in module.LAB_TABLE
    )
    assert again == module.LAB_DOCUMENTS
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert [r.kwargs["reload"] for r in requests] == [False, True]
    await invoke(examples, fleet, "systemd_networkd_rendered", "--apply")
    for filename, content in module.LAB_DOCUMENTS:
        assert host.remote_files[f"{fleet.common.NETWORK_DIR}/{filename}"] == (
            content.encode()
        )
    assert len(networkctl_commands(fleet, "reload")) == 1
    article = ARTICLE.read_text(encoding="utf-8")
    assert any(
        block.strip() == module.LAB_DOCUMENTS[0][1].strip()
        for block in INI_FENCE.findall(article)
    )


async def test_link_write_chains_no_reload(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["systemd_networkd_dhcp"]
    await invoke(examples, fleet, "systemd_networkd_dhcp", "--apply")
    for filename in fleet.common.DHCP_UNITS:
        assert f"{fleet.common.NETWORK_DIR}/{filename}" in host.remote_files
    sequence = [
        (type(cmd), getattr(cmd, "action", None)) for _name, cmd in fleet.commands
    ]
    assert sequence == [
        (NetworkdFileUploadCommand, None),
        (NetworkdFileInstallCommand, None),
        (NetworkctlCommand, "reload"),
        (NetworkdFileUploadCommand, None),
        (NetworkdFileInstallCommand, None),
    ]  # the .network write reloads; the .link write chains nothing
    assert module.LINK_CONTENT.startswith(
        "# Managed by Reemote. Applied by systemd-udevd"
    )
    assert "Name=lan99" in module.LINK_CONTENT
    assert len(networkctl_commands(fleet, "reload")) == 1


async def test_bond_tree_lands_with_a_single_reload(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["systemd_networkd_bond"]
    await invoke(examples, fleet, "systemd_networkd_bond", "--apply")
    for filename, content in module.BOND_TREE:
        assert host.remote_files[f"{fleet.common.NETWORK_DIR}/{filename}"] == (
            content.encode()
        )
    installs = [
        cmd for _name, cmd in fleet.commands
        if isinstance(cmd, NetworkdFileInstallCommand)
    ]
    assert [Path(cmd.dest).name for cmd in installs] == list(fleet.common.BOND_UNITS)
    assert len(networkctl_commands(fleet, "reload")) == 1


async def test_service_ensures_the_daemon_and_converges(examples, fleet):
    module = examples["systemd_networkd_service"]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert [r.func for r in requests] == [systemd.service, systemd.service]
    assert requests[0].kwargs["running"] is True
    assert requests[1].kwargs["running"] is None
    await invoke(examples, fleet, "systemd_networkd_service", "--apply")
    shells = [
        cmd.shell()
        for _name, cmd in fleet.commands
        if isinstance(cmd, SystemctlCommand)
    ]
    assert shells == [
        "systemctl start systemd-networkd.service",
        "systemctl enable systemd-networkd.service",
        "systemctl enable systemd-networkd-wait-online.service",
    ]
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_service", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_activate_splits_converging_and_stateless_requests(examples, fleet):
    module = examples["systemd_networkd_activate"]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.build_deploy()(host))
    assert [r.func for r in requests] == [
        systemd_networkd.link_state,
        systemd_networkd.reload,
    ]
    renewing = list(module.build_deploy(renew=True)(host))
    assert renewing[1].func is systemd_networkd.reconfigure_links
    assert renewing[1].kwargs == {"interfaces": ("lo",), "renew": True}
    with pytest.raises(ValueError, match="interface name is required"):
        module.build_deploy(interface="")

    await invoke(examples, fleet, "systemd_networkd_activate", "--apply")
    assert networkctl_commands(fleet, "reload")
    assert not networkctl_commands(fleet, "up")  # lo is already up
    entries = fleet.calls[-1][1][1].log
    assert entries[0].reason == "link lo is already up"
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_activate", "--apply")
    assert [cmd.shell() for cmd in networkctl_commands(fleet)] == [
        "networkctl reload"
    ]  # stateless: the reload runs again
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_activate", "--renew", "--apply")
    assert [cmd.shell() for cmd in networkctl_commands(fleet)] == [
        "networkctl renew lo"
    ]


async def test_link_state_refuses_an_unknown_interface(examples, fleet):
    module = examples["systemd_networkd_activate"]
    host = next(iter(fleet.hosts.values()))
    mark_cli(examples, host.name)
    with pytest.raises(OperationError, match="not known to networkctl"):
        await run(
            fleet.inventory,
            module.build_deploy(interface="nosuchlink"),
            host_factory=lambda _entry: host,
        )


async def test_inspection_reads_the_four_facts(examples, fleet):
    result = await invoke(examples, fleet, "systemd_networkd_inspect")
    assert not fleet.commands
    row = result["ubuntu"]
    assert row["units"] == {}
    assert list(row["links"]) == ["lo"]
    assert row["config"] == {}
    assert not any(row["managed"].values())
    assert not examples["systemd_networkd_inspect"].managed_are_present(result)
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "systemd_networkd_inspect", "--check")
    assert exc.value.code == 1
    for name in WRITE_EXAMPLES:
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    result = await invoke(examples, fleet, "systemd_networkd_inspect", "--check")
    assert examples["systemd_networkd_inspect"].managed_are_present(result)
    assert sorted(result["ubuntu"]["units"]) == sorted(fleet.common.MANAGED_UNITS)
    assert all(host.networkd_links["lo"]["up"] for host in fleet.hosts.values())
    assert all(host.aclose.await_count for host in fleet.hosts.values())
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_inspect")
    assert not fleet.commands


async def test_activate_probes_for_the_cli_it_names(examples, fleet, capsys):
    # Every request in this row runs networkctl, so the row asks the harness for the
    # presence read and carries it as a guard -- ahead of the preview, whose
    # NetworkdLinks read is what would otherwise exit 127.
    module = examples["systemd_networkd_activate"]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.build_deploy()(host))
    assert all(
        fleet.common.has_networkctl in request.when for request in requests
    )
    await invoke(examples, fleet, "systemd_networkd_activate")
    assert fleet.common.NETWORKCTL == {host.name: True}
    assert "== Skipped" not in capsys.readouterr().out


async def test_activate_skips_every_request_without_the_cli(examples, fleet, capsys):
    # A default Enterprise Linux install has no networkctl: the row reports the host
    # and plans its requests as skips instead of failing on a 127.
    host = next(iter(fleet.hosts.values()))
    host.command_paths.clear()
    await invoke(examples, fleet, "systemd_networkd_activate", "--apply")
    out = capsys.readouterr().out
    assert "== Skipped (no networkctl): ubuntu ==" in out
    assert "[skipped: when guard has_networkctl]" in out
    assert fleet.common.NETWORKCTL == {host.name: False}
    assert not networkctl_commands(fleet)
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_rows_that_never_name_the_cli_send_no_probe(examples, fleet, capsys):
    # The write rows converge files; only the daemon verbs need the tool, so the
    # preview of a write row does not open a connection to ask about it.
    await invoke(examples, fleet, "systemd_networkd_static")
    assert not fleet.common.NETWORKCTL
    assert "== Skipped" not in capsys.readouterr().out


async def test_inspection_reads_the_files_where_networkctl_is_absent(examples, fleet, capsys):
    # The CLI is one of the four facts' tools, not a precondition for the row: the
    # unit listing and the manager config still come back, and the skip is reported.
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "systemd_networkd_static", "--apply")
    host.command_paths.clear()
    result = await invoke(examples, fleet, "systemd_networkd_inspect")
    row = result[host.name]
    assert row["links_read"] is False
    assert row["links"] == {}
    assert list(row["units"]) == [fleet.common.STATIC_UNIT]
    assert not all(row["managed"].values())
    out = capsys.readouterr().out
    assert "== Skipped (no networkctl): ubuntu ==" in out
    assert "(networkctl is not installed here; the read was skipped)" in out
    # The managed-unit gate is file-based, so it still passes once the units land.
    for name in WRITE_EXAMPLES:
        await invoke(examples, fleet, name, "--apply")
    assert examples["systemd_networkd_inspect"].managed_are_present(
        await invoke(examples, fleet, "systemd_networkd_inspect", "--check")
    )


@pytest.mark.parametrize(
    "name", ("systemd_networkd_hello", "systemd_networkd_service", *WRITE_EXAMPLES,
             "systemd_networkd_cleanup")
)
async def test_off_family_hosts_are_not_mutated(examples, name):
    # Alpine boots OpenRC and runs no systemd-networkd, so it stays excluded from
    # the supported families; its requests are skipped, never applied.
    host = SimulatedHost(name="off", family="Alpine")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "Alpine", "connection": {}}],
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

    target = Recording(name="off", family="Alpine")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "Alpine", "connection": {}}],
        examples["systemd_networkd_activate"].build_deploy(),
        host_factory=lambda _entry: target,
    )
    assert not seen
    assert not any(entry.changed for entry in report.log)


async def test_static_unit_lands_on_redhat(examples):
    # RedHat is now a supported family: the same networkd unit write and chained
    # reload that converge on Ubuntu also run (and mutate) on a RedHat host.
    common = examples[NAMES[0]]
    module = examples["systemd_networkd_static"]
    commands = []

    class RhHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append(cmd)
            return super().execute_command(cmd, **kwargs)

    host = RhHost(name="rh", family="RedHat")
    seed_links(host)
    _plans, report, _hosts = await run(
        [{"host": "rh", "family": "RedHat", "connection": {}}],
        module.deploy,
        host_factory=lambda _entry: host,
    )
    path = f"{common.NETWORK_DIR}/{common.STATIC_UNIT}"
    assert host.remote_files[path] == module.STATIC_CONTENT.encode()
    assert any(entry.changed for entry in report.log)
    assert [cmd.shell() for cmd in commands if isinstance(cmd, NetworkctlCommand)] == [
        "networkctl reload"
    ]


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(fences) == 17
    out = await transcript(examples, fleet, "systemd_networkd_hello")
    assert out == fences[1]
    out = await transcript(examples, fleet, "systemd_networkd_service", "--apply")
    assert fences[2] in out
    out = await transcript(examples, fleet, "systemd_networkd_service", "--apply")
    assert fences[3] in out
    out = await transcript(examples, fleet, "systemd_networkd_static")
    assert out == fences[4]
    out = await transcript(examples, fleet, "systemd_networkd_static", "--apply")
    assert fences[5] in out
    out = await transcript(examples, fleet, "systemd_networkd_static")
    assert out == fences[6]
    out = await transcript(examples, fleet, "systemd_networkd_rendered")
    assert out == fences[7]
    out = await transcript(examples, fleet, "systemd_networkd_rendered", "--apply")
    assert fences[8] in out
    out = await transcript(examples, fleet, "systemd_networkd_dhcp", "--apply")
    assert fences[9] in out
    out = await transcript(examples, fleet, "systemd_networkd_bond", "--apply")
    assert fences[10] in out
    out = await transcript(examples, fleet, "systemd_networkd_inspect", "--check")
    assert out == fences[11]
    out = await transcript(examples, fleet, "systemd_networkd_activate")
    assert out == fences[12]
    out = await transcript(examples, fleet, "systemd_networkd_activate", "--apply")
    assert fences[13] in out
    out = await transcript(examples, fleet, "systemd_networkd_cleanup", "--apply")
    assert fences[14] in out
    out = await transcript(examples, fleet, "systemd_networkd_cleanup", "--apply")
    assert fences[15] in out
    out = await transcript(examples, fleet, "systemd_networkd_inspect")
    assert out == fences[16]


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await replay(examples, fleet, "initial-workflow")
    assert sorted(host.remote_files) == sorted(
        [
            "/tmp/reemote-hello.txt",
            "/tmp/reemote-host.txt",
            *(
                f"{fleet.common.NETWORK_DIR}/{name}"
                for name in fleet.common.MANAGED_UNITS
            ),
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
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_cleanup", "--apply")
    removals = [
        cmd
        for _name, cmd in fleet.commands
        if isinstance(cmd, NetworkdFileRemoveCommand)
    ]
    assert sorted(Path(cmd.path).name for cmd in removals) == sorted(
        fleet.common.MANAGED_UNITS
    )
    assert list(host.remote_files) == [
        "/tmp/reemote-hello.txt",
        "/tmp/reemote-host.txt",
    ]
    fleet.commands.clear()
    await invoke(examples, fleet, "systemd_networkd_cleanup", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


def test_article_links_sources_and_omits_upstream_credits():
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for target in (
        "https://www.freedesktop.org/software/systemd/man/latest/systemd.network.html",
        "https://www.freedesktop.org/software/systemd/man/latest/systemd.netdev.html",
        "https://www.freedesktop.org/software/systemd/man/latest/systemd.link.html",
        "https://www.freedesktop.org/software/systemd/man/latest/networkctl.html",
        "https://wiki.archlinux.org/title/Systemd-networkd",
        "https://gist.github.com/17twenty/465b813e6219a363a80a",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/systemd_networkd/",
        "https://reemote.org/modules/systemd_networkd/",
        "https://reemote.org/modules/systemd/",
        "https://reemote.org/modules/netplan/",
        "https://reemote.org/connectors/ssh/",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("oneuptime", "openstack", "geerling", "devopera"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
