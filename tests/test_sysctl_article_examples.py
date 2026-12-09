# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the sysctl article.

The scripts are imported from ``examples/articles/sysctl`` and exercised against
``SimulatedHost``; the canonical container fence is executed straight from the
article. No SSH connection, sysctl binary or kernel change is involved.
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

from reemote import OperationRequest, run, sysctl, sysctl_d, validate_inventory
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.sysctl.sysctl import (
    SysctlFileInstallCommand,
    SysctlFileRemoveCommand,
    SysctlFileUploadCommand,
    SysctlReloadCommand,
    SysctlSetCommand,
)
from reemote.modules.sysctl_d.sysctl_d import (
    SysctlDFileInstallCommand,
    SysctlDFileRemoveCommand,
    SysctlDFileUploadCommand,
    SysctlDReloadCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/sysctl.md"
EXAMPLES = ROOT / "examples/articles/sysctl"
NAMES = (
    "sysctl_article_common",
    "sysctl_hello",
    "sysctl_one_parameter",
    "sysctl_network_profile",
    "sysctl_security_profile",
    "sysctl_dropin_edit",
    "sysctl_staged_apply",
    "sysctl_inspect",
    "sysctl_cleanup",
)
SCRIPT_NAMES = NAMES[1:]
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu, RedHat and Alpine hosts, so repeated runs demonstrate "
    "convergence against persistent host state."
)
WRITE_EXAMPLES = (
    "sysctl_one_parameter",
    "sysctl_network_profile",
    "sysctl_security_profile",
    "sysctl_dropin_edit",
    "sysctl_staged_apply",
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
    monkeypatch.setattr(examples["sysctl_inspect"], "Host", factory)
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


def deploy_fn(examples, name):
    module = examples[name]
    return getattr(module, "deploy", None) or module.build_deploy()


def escalation(request) -> str:
    """The escalation tool a built request carries, in privilege_kwargs order."""
    return next(
        (tool for tool in ("doas", "sudo", "su") if getattr(request, tool).elevates()),
        "",
    )


async def invoke(examples, fleet, name, *args):
    argv = ["--inventory", str(fleet.path), *args]
    return await examples[name].main(argv)


async def transcript(examples, fleet, name, *args) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        await invoke(examples, fleet, name, *args)
    return buffer.getvalue().strip()


def text_fences() -> list[str]:
    return TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))


def pick(*markers) -> str:
    """The single non-canonical text fence containing every marker."""
    found = [
        fence
        for fence in text_fences()
        if not fence.startswith("== Dry run ==") and all(m in fence for m in markers)
    ]
    assert len(found) == 1, (markers, [f.splitlines()[0] for f in found])
    return found[0]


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

    assert text.startswith("# How to Use Python to manage sysctl parameters\n")
    intro = text.split("\n## ", 1)[0]
    assert "Reemote is" in intro
    assert "sysctl module" in intro and "sysctl_d module" in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    for earlier, later in (
        ("## How sysctl configures the kernel", "## The Reemote sysctl modules"),
        ("## The Reemote sysctl modules", "## Managing kernel parameters in Python"),
        ("## Inventory for the sysctl hosts", "## Runnable examples for the"),
        ("## Runnable examples for the", "## Set one parameter live"),
    ):
        assert text.index(earlier) < text.index(later)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert "Sysctl: articles/sysctl.md" in (ROOT / "mkdocs.yml").read_text()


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
    module = types.ModuleType("sysctl_canonical")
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
    assert capsys.readouterr().out.strip() == text_fences()[0].strip()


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
    assert f"examples/articles/sysctl/{name}.py" in text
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


def test_inventory_loader_keeps_every_family(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert [entry["host"] for entry in inventory] == ["ubuntu"]
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    common = examples[NAMES[0]]
    # Nothing is filtered out by family any more -- every persistent host loads.
    mixed = [
        {"host": "ubuntu", "family": "Ubuntu", "connection": {}},
        {"host": "alma", "family": "RedHat", "connection": {}},
        {"host": "alpine", "family": "Alpine", "connection": {}},
    ]
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(mixed))
    assert [entry["host"] for entry in common.load_inventory(path)] == [
        "ubuntu",
        "alma",
        "alpine",
    ]
    # Each family elevates with the tool it actually ships.
    assert common.BECOME_METHODS == {
        "Ubuntu": "sudo",
        "RedHat": "sudo",
        "Alpine": "doas",
    }
    assert common.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert common.privilege_kwargs("RedHat") == {"sudo": True}
    assert common.privilege_kwargs("Alpine") == {"doas": True}
    # An inventory with no host is a valid no-op, not an error.
    path.write_text(json.dumps([]))
    assert common.load_inventory(path) == []
    # A non-SSH connector is still rejected, whatever the family.
    inventory[0]["connection"] = {
        "connector": "docker",
        "identifier": "ubuntu:24.04",
        "docker_cmd": "podman",
    }
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


EXPECTED_FIRST = {
    "sysctl_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "sysctl_one_parameter": (
        SysctlSetCommand,
        SysctlFileUploadCommand,
        SysctlFileInstallCommand,
        SysctlReloadCommand,
    ),
    "sysctl_network_profile": (
        SysctlFileUploadCommand,
        SysctlFileInstallCommand,
        SysctlReloadCommand,
    ),
    "sysctl_security_profile": (
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
        SysctlDReloadCommand,
    ),
    "sysctl_dropin_edit": (
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
        SysctlDReloadCommand,
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
        SysctlDReloadCommand,
    ),
    "sysctl_staged_apply": (
        SysctlDFileUploadCommand,
        SysctlDFileInstallCommand,
    ),
}


@pytest.mark.parametrize("name", tuple(EXPECTED_FIRST))
async def test_deploys_preview_apply_and_converge(examples, fleet, name):
    host = next(iter(fleet.hosts.values()))
    deploy = deploy_fn(examples, name)
    requests = list(deploy(host))
    assert requests == list(deploy(host))
    expected = "" if name == "sysctl_hello" else fleet.common.BECOME_METHODS[host.family]
    for request in requests:
        assert isinstance(request, OperationRequest)
        hash(request)
        assert request.when == ()
        assert escalation(request) == expected
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert not host.remote_files
    await invoke(examples, fleet, name, "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == EXPECTED_FIRST[name]
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_one_parameter_writes_runtime_and_legacy_line(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "sysctl_one_parameter", "--apply")
    assert host.sysctls["vm.swappiness"] == 10
    legacy = host.remote_files[fleet.common.LEGACY_CONF].decode()
    assert legacy.strip() == "vm.swappiness = 10"
    set_cmd = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, SysctlSetCommand
    ))
    assert set_cmd.shell() == "sysctl -w vm.swappiness=10"
    install = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, SysctlFileInstallCommand
    ))
    assert install.dest == fleet.common.LEGACY_CONF
    upload = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, SysctlFileUploadCommand
    ))
    assert upload.dest == install.spool
    assert upload.dest.startswith("/tmp/reemote-sysctl-")
    reload_cmd = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, SysctlReloadCommand
    ))
    assert reload_cmd.shell() == "sysctl -p /etc/sysctl.conf"
    assert not [path for path in host.remote_files if path.startswith("/tmp/")]


async def test_network_profile_keeps_tuple_order(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["sysctl_network_profile"]
    await invoke(examples, fleet, "sysctl_network_profile", "--apply")
    written = host.remote_files[fleet.common.NETWORK_DROPIN].decode()
    lines = [line for line in written.splitlines() if line.strip()]
    assert lines == [f"{key} = {value}" for key, value in module.NETWORK_PROFILE]
    assert host.sysctls["net.core.somaxconn"] == 65535
    assert host.sysctls["net.ipv4.ip_local_port_range"] == [10240, 65535]


async def test_security_dropin_renders_header_and_sorted_keys(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    module = examples["sysctl_security_profile"]
    await invoke(examples, fleet, "sysctl_security_profile", "--apply")
    written = host.remote_files[fleet.common.SECURITY_DROPIN].decode()
    lines = written.splitlines()
    assert lines[0] == "# Managed by reemote"
    keys = [line.split(" = ")[0] for line in lines[1:] if line.strip()]
    assert keys == sorted(key for key, _value in module.HARDENING)
    # The comparison is on parsed assignments, so a comment edit never rewrites.
    host.remote_files[fleet.common.SECURITY_DROPIN] = (
        "# hand-added comment\n" + written
    ).encode()
    fleet.commands.clear()
    await invoke(examples, fleet, "sysctl_security_profile", "--apply")
    assert not fleet.commands


async def test_shared_dropin_converges_with_both_keys(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "sysctl_dropin_edit", "--apply")
    written = host.remote_files[fleet.common.FS_DROPIN].decode()
    assert "fs.inotify.max_user_watches = 524288" in written
    assert "fs.inotify.max_user_instances = 1024" in written
    assert host.sysctls["fs.inotify.max_user_watches"] == 524288


async def test_staged_write_defers_and_reload_is_stateless(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "sysctl_staged_apply", "--apply")
    # apply=False: the file landed, the running kernel never saw it.
    assert fleet.common.IO_DROPIN in host.remote_files
    assert "vm.dirty_ratio" not in host.sysctls
    assert not any(isinstance(cmd, SysctlDReloadCommand) for _n, cmd in fleet.commands)
    fleet.commands.clear()
    await invoke(examples, fleet, "sysctl_staged_apply", "--reload", "--apply")
    shells = [
        cmd.shell()
        for _name, cmd in fleet.commands
        if isinstance(cmd, SysctlDReloadCommand)
    ]
    assert shells == ["sysctl --system"]
    assert host.sysctls["vm.dirty_ratio"] == 40
    assert changed_entries(fleet.calls[-1][1][1])
    fleet.commands.clear()
    await invoke(examples, fleet, "sysctl_staged_apply", "--reload", "--apply")
    # The write converges; the stateless reload fires again, exactly once.
    reloads = [
        cmd for _name, cmd in fleet.commands if isinstance(cmd, SysctlDReloadCommand)
    ]
    assert len(reloads) == 1
    assert not any(isinstance(cmd, SysctlDFileUploadCommand) for _n, cmd in fleet.commands)


async def test_inspection_reports_drift_until_the_staged_file_is_applied(
    examples, fleet
):
    await invoke(examples, fleet, "sysctl_staged_apply", "--apply")
    fleet.commands.clear()
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "sysctl_inspect", "--check")
    assert exc.value.code == 1
    assert not fleet.commands
    await invoke(examples, fleet, "sysctl_staged_apply", "--reload", "--apply")
    fleet.commands.clear()
    result = await invoke(examples, fleet, "sysctl_inspect", "--check")
    assert examples["sysctl_inspect"].converged(result)
    assert fleet.common.IO_DROPIN in result["ubuntu"]["files"]
    assert result["ubuntu"]["managed"][fleet.common.IO_DROPIN]
    assert not result["ubuntu"]["drift"]
    assert not fleet.commands
    assert all(host.aclose.await_count for host in fleet.hosts.values())


async def test_inspection_normalises_tab_separated_runtime_values(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "sysctl_network_profile", "--apply")
    port_range = "net.ipv4.ip_local_port_range"
    # ``/proc`` prints multi-token values with tab separators while the drop-in
    # uses spaces; the drift comparison must see one value, not two.
    host.sysctls[port_range] = "10240\t65535"
    fleet.commands.clear()
    result = await invoke(examples, fleet, "sysctl_inspect", "--check")
    assert examples["sysctl_inspect"].converged(result)
    assert port_range not in result["ubuntu"]["drift"]
    assert not fleet.commands
    # The separator only, not the content: a genuinely different value still
    # drifts, tabs included.
    host.sysctls[port_range] = "10240\t65000"
    rows = await examples["sysctl_inspect"].collect([host])
    assert rows["ubuntu"]["drift"][port_range] == ("10240 65535", "10240\t65000")
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "sysctl_inspect", "--check")
    assert exc.value.code == 1


@pytest.mark.parametrize("family", ("RedHat", "Alpine"))
@pytest.mark.parametrize("name", tuple(EXPECTED_FIRST))
def test_requests_elevate_with_the_family_tool(examples, family, name):
    # No host is filtered out by family any more: the same deploy builds an
    # unguarded request that escalates with the tool that family ships.
    host = SimulatedHost(name=f"host-{family.lower()}", family=family)
    common = examples[NAMES[0]]
    requests = list(deploy_fn(examples, name)(host))
    assert requests
    expected = "" if name == "sysctl_hello" else common.BECOME_METHODS[family]
    for request in requests:
        assert request.when == ()
        assert escalation(request) == expected


@pytest.mark.parametrize("family", ("RedHat", "Alpine"))
async def test_write_example_converges_on_every_family(examples, family):
    # The widening is behavioural, not cosmetic: a RedHat or Alpine host now
    # takes the sysctl change rather than being skipped by a family guard.
    host = SimulatedHost(name=f"host-{family.lower()}", family=family)
    inventory = [{"host": host.name, "family": family, "connection": {}}]
    deploy = examples["sysctl_one_parameter"].deploy
    _plans, report, _hosts = await run(
        inventory, deploy, host_factory=lambda _entry: host
    )
    assert any(entry.changed for entry in report.log), family
    assert host.sysctls["vm.swappiness"] == 10
    _plans, second, _hosts = await run(
        inventory, deploy, host_factory=lambda _entry: host
    )
    assert not any(entry.changed for entry in second.log), family


@pytest.mark.parametrize("family", ("Ubuntu", "RedHat", "Alpine"))
async def test_staged_reload_reaches_every_family(examples, family):
    seen = []

    class Recording(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            seen.append(cmd)
            return super().execute_command(cmd, **kwargs)

    host = Recording(name=f"host-{family.lower()}", family=family)
    _plans, report, _hosts = await run(
        [{"host": host.name, "family": family, "connection": {}}],
        examples["sysctl_staged_apply"].build_deploy(reload_system=True),
        host_factory=lambda _entry: host,
    )
    assert any(isinstance(cmd, SysctlDReloadCommand) for cmd in seen), family
    assert any(entry.changed for entry in report.log), family


async def test_cleanup_removes_only_the_managed_state(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    for name in WRITE_EXAMPLES:
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "sysctl_cleanup", "--apply")
    d_removals = [
        cmd for _name, cmd in fleet.commands if isinstance(cmd, SysctlDFileRemoveCommand)
    ]
    assert sorted(cmd.path for cmd in d_removals) == sorted(
        examples["sysctl_cleanup"].SYSCTL_D_DROPINS
    )
    removal = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, SysctlFileRemoveCommand
    ))
    assert removal.shell() == f"rm -f {fleet.common.NETWORK_DROPIN}"
    # The legacy line is edited out through the same spool family, not rm'd.
    assert fleet.common.LEGACY_CONF in host.remote_files
    assert "vm.swappiness" not in host.remote_files[fleet.common.LEGACY_CONF].decode()
    for path in examples["sysctl_cleanup"].SYSCTL_D_DROPINS:
        assert path not in host.remote_files
    assert fleet.common.NETWORK_DROPIN not in host.remote_files
    fleet.commands.clear()
    await invoke(examples, fleet, "sysctl_cleanup", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    assert len(text_fences()) == 15
    out = await transcript(examples, fleet, "sysctl_hello")
    assert out == pick("== Preview ==", "Write a greeting", "Preview only")
    await invoke(examples, fleet, "sysctl_hello", "--apply")
    out = await transcript(examples, fleet, "sysctl_one_parameter")
    assert out == pick("Set vm.swappiness to 10  [changed", "Preview only")
    out = await transcript(examples, fleet, "sysctl_one_parameter", "--apply")
    assert pick("== Applied ==", "sudo sysctl -w vm.swappiness=10") in out
    out = await transcript(examples, fleet, "sysctl_one_parameter", "--apply")
    assert out == pick("already set to 10 at runtime")
    out = await transcript(examples, fleet, "sysctl_network_profile", "--apply")
    assert pick(
        "== Applied ==", "Apply the network tuning profile [changed"
    ) in out
    assert (
        host.remote_files[fleet.common.NETWORK_DROPIN].decode().strip()
        == pick("net.core.somaxconn = 65535").strip()
    )
    out = await transcript(examples, fleet, "sysctl_security_profile", "--apply")
    assert pick("== Applied ==", "security.conf && chmod 0644") in out
    assert (
        host.remote_files[fleet.common.SECURITY_DROPIN].decode().strip()
        == pick("# Managed by reemote\nkernel.dmesg_restrict").strip()
    )
    out = await transcript(examples, fleet, "sysctl_dropin_edit", "--apply")
    assert pick("== Applied ==", "Ensure fs.inotify.max_user_watches [changed") in out
    out = await transcript(examples, fleet, "sysctl_dropin_edit", "--apply")
    assert out == pick("already present in /etc/sysctl.d/99-reemote-fs.conf")
    out = await transcript(examples, fleet, "sysctl_staged_apply", "--apply")
    assert pick("== Applied ==", "Stage the VM writeback profile [changed") in out
    out = await transcript(examples, fleet, "sysctl_staged_apply", "--reload", "--apply")
    assert out == pick("sudo sysctl --system")
    out = await transcript(examples, fleet, "sysctl_inspect", "--check")
    assert out == pick("== ubuntu ==")
    out = await transcript(examples, fleet, "sysctl_cleanup", "--apply")
    assert pick("== Applied ==", "Remove 99-reemote-io.conf [changed") in out


async def test_documented_workflow_builds_the_config_and_converges(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await replay(examples, fleet, "initial-workflow")
    assert sorted(host.remote_files) == sorted(
        [
            fleet.common.LEGACY_CONF,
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


def test_module_namespaces_back_the_operations(examples):
    # The article's requests resolve against the real public API.
    assert sysctl.setting.__module__ == "reemote.modules.sysctl.sysctl"
    assert sysctl.conf.__module__ == "reemote.modules.sysctl.sysctl"
    assert sysctl_d.file.__module__ == "reemote.modules.sysctl_d.sysctl_d"
    assert sysctl_d.reload.__module__ == "reemote.modules.sysctl_d.sysctl_d"
    for name in ("sysctl_one_parameter", "sysctl_network_profile"):
        module = examples[name]
        assert module.deploy is not None


def test_article_links_sources_and_omits_upstream_credits():
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for target in (
        "https://linuxize.com/post/sysctl-command-in-linux/",
        "https://linux-audit.com/kernel/sysctl/",
        "https://blog.gnomeitsolutions.com/linux-sysctl-persistent-etc-sysctl-d/",
        "https://nhimg.org/linux-kernel-hardening-sysctl-guide",
        "https://linuxgd.medium.com/expert-guide-to-sysctl-performance-tuning-in-linux-658366c6fdeb",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/sysctl/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/sysctl.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/sysctl_d.md",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("oneuptime", "ansiblebyexample", "berton", "nawaz", "bobby"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
