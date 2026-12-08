# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the step_ca article.

The scripts are imported from ``examples/articles/step_ca`` and exercised
against ``SimulatedHost``; the canonical container fence is executed straight
from the article. No SSH connection, step binary or certificate authority is
involved.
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
    FactCache,
    Host,
    OpContext,
    OperationError,
    OperationRequest,
    apt,
    dnf,
    op,
    run,
    step_ca,
    validate_inventory,
)
from reemote.modules.apt.apt import AptInstallCommand
from reemote.modules.dnf.dnf import DnfInstallCommand
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.step_ca.step_ca import (
    StepCaInitCommand,
    StepDirectoryCommand,
    StepGroupAddCommand,
    StepInstallBinariesCommand,
    StepProvisionerAddCommand,
    StepServiceCommand,
    StepUnitInstallCommand,
    StepUserAddCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/step_ca.md"
EXAMPLES = ROOT / "examples/articles/step_ca"
NAMES = (
    "step_ca_article_common",
    "step_ca_hello",
    "step_ca_install",
    "step_ca_initialize",
    "step_ca_service",
    "step_ca_provisioners",
    "step_ca_inspect",
    "step_ca_standdown",
)
SCRIPT_NAMES = NAMES[1:]
MUTATING_NAMES = tuple(name for name in SCRIPT_NAMES if name != "step_ca_inspect")
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence "
    "against persistent host state."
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
    monkeypatch.setattr(examples["step_ca_inspect"], "Host", factory)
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


def seed_root_cert(fleet) -> None:
    """Record the root certificate a real ``step ca init`` leaves in the PKI."""
    common = fleet.common
    for host in fleet.hosts.values():
        host.step_certs[common.ROOT_CERT] = {
            "subject": "CN=Reemote Lab CA",
            "issuer": "CN=Reemote Lab CA",
            "not_after": "2036-12-06T12:00:00Z",
        }


async def invoke(examples, fleet, name, *args):
    argv = ["--inventory", str(fleet.path), *args]
    result = await examples[name].main(argv)
    if name == "step_ca_initialize" and "--apply" in args:
        seed_root_cert(fleet)
    return result


async def transcript(examples, fleet, name, *args) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        await invoke(examples, fleet, name, *args)
    return buffer.getvalue().strip()


def changed_entries(report) -> list:
    return [entry for entry in report.log if entry.changed]


async def materialize(host, request):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [command async for command in request.func(ctx, **request.kwargs)]
    return ctx, commands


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
        await invoke(examples, fleet, name, *argv)


def test_title_intro_and_verbatim_canonical_section():
    text = ARTICLE.read_text(encoding="utf-8")
    alpine = (ROOT / "docs/articles/alpine.md").read_text(encoding="utf-8")
    canonical = section(alpine, HEADING).strip()

    assert text.startswith("# Certification with Smallsteps step_ca in Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "step-ca" in intro and "Reemote is" in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    for earlier, later in (
        ("## How a private step-ca issues certificates", "## The Reemote step_ca module"),
        ("## The Reemote step_ca module", "## Building a lab CA in Python"),
        ("## Inventory for the step_ca host", "## Runnable examples for the"),
        ("## Runnable examples for the", "## Run the canonical pair"),
    ):
        assert text.index(earlier) < text.index(later)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert "Step CA: articles/step_ca.md" in (ROOT / "mkdocs.yml").read_text()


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
    module = types.ModuleType("step_ca_canonical")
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
    assert f"examples/articles/step_ca/{name}.py" in text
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
    assert [entry["host"] for entry in inventory] == ["ca01"]
    assert all(entry["family"] == "Ubuntu" for entry in inventory)
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    common = examples[NAMES[0]]
    assert common.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    path = tmp_path / "inventory.json"
    ubuntu = {"host": "ca01", "family": "Ubuntu", "connection": {"connector": "ssh"}}
    redhat = {"host": "ca02", "family": "RedHat", "connection": {"connector": "ssh"}}
    alpine = {"host": "ca03", "family": "Alpine", "connection": {"connector": "ssh"}}
    path.write_text(json.dumps([ubuntu, redhat, alpine]))
    # Both systemd families load; the OpenRC family is dropped, not failed on.
    assert [entry["host"] for entry in common.load_inventory(path)] == ["ca01", "ca02"]
    assert common.is_ubuntu_or_redhat(Host(name="h", family="Ubuntu"))
    assert common.is_ubuntu_or_redhat(Host(name="h", family="RedHat"))
    assert not common.is_ubuntu_or_redhat(Host(name="h", family="Alpine"))
    # One package operation per family keeps a single request name across the lab.
    assert common.package_manager(Host(name="h", family="Ubuntu")) is apt.packages
    assert common.package_manager(Host(name="h", family="RedHat")) is dnf.packages
    # An inventory with no supported host is a valid no-op, not an error.
    path.write_text(json.dumps([alpine]))
    assert common.load_inventory(path) == []
    docker = dict(redhat, connection={"connector": "docker", "identifier": "rockylinux:9"})
    path.write_text(json.dumps([docker]))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


EXPECTED_FIRST = {
    "step_ca_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "step_ca_install": (
        AptInstallCommand,
        StepGroupAddCommand,
        StepUserAddCommand,
        StepInstallBinariesCommand,
    ),
    "step_ca_initialize": (
        InstallSpoolCommand,
        InstallCommand,
        StepDirectoryCommand,
        StepDirectoryCommand,
        StepDirectoryCommand,
        StepCaInitCommand,
    ),
    "step_ca_service": (StepUnitInstallCommand, StepServiceCommand),
    "step_ca_provisioners": (StepProvisionerAddCommand, StepProvisionerAddCommand),
}


# Scripts that only reconcile an existing authority, so the test applies the
# initialization step to the fleet before previewing them.
PREREQS = {"step_ca_provisioners": ("step_ca_initialize",)}


@pytest.mark.parametrize("name", tuple(EXPECTED_FIRST))
async def test_deploys_preview_apply_and_converge(examples, fleet, name):
    module = examples[name]
    host = next(iter(fleet.hosts.values()))
    for prereq in PREREQS.get(name, ()):
        await invoke(examples, fleet, prereq, "--apply")
        fleet.commands.clear()
    baseline = dict(host.remote_files)
    requests = list(module.deploy(host))
    assert requests == list(module.deploy(host))
    for request in requests:
        assert isinstance(request, OperationRequest)
        hash(request)
        assert request.when == (fleet.common.is_ubuntu_or_redhat,)
        assert request.sudo.elevates() is (name != "step_ca_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert host.remote_files == baseline
    await invoke(examples, fleet, name, "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == EXPECTED_FIRST[name]
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_install_pins_both_release_archives(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "step_ca_install", "--apply")
    assert host.step_versions == {
        "step": fleet.common.STEP_VERSION,
        "step-ca": fleet.common.STEP_VERSION,
    }
    binaries = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, StepInstallBinariesCommand
    ))
    shell = binaries.shell()
    assert "sha256sum -c" in shell
    assert f"step_linux_{fleet.common.STEP_VERSION}_amd64.tar.gz" in shell
    assert f"step-ca_linux_{fleet.common.STEP_VERSION}_amd64.tar.gz" in shell
    assert host.os_users["step"]["shell"] == "/usr/sbin/nologin"
    assert "step" in host.os_groups


async def test_password_lands_private_and_init_is_once_only(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "step_ca_initialize", "--apply")
    password = fleet.common.PASSWORD_FILE
    assert host.remote_files[password] == fleet.common.DEMO_PASSWORD.encode()
    stats = host.file_stats[password]
    assert (stats["user"], stats["group"], str(stats["mode"])) == ("step", "step", "400")
    init = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, StepCaInitCommand
    ))
    shell = init.shell()
    assert "export STEPPATH=/etc/step-ca" in shell
    assert "--password-file=/etc/step-ca/secrets/password.txt" in shell
    assert fleet.common.DEMO_PASSWORD.strip() not in shell
    assert not [path for path in host.remote_files if path.startswith("/tmp/reemote-install-")]
    # The CA password never appears in any command line the deploy issued.
    assert all(fleet.common.DEMO_PASSWORD.strip() not in str(cmd) for _n, cmd in fleet.commands)
    config = json.loads(host.remote_files[fleet.common.CONFIG_PATH])
    assert config["provisioners"] == [{"type": "JWK", "name": "admin"}]
    assert (host.directory_stats["/etc/step-ca/config"]["mode"],
            host.directory_stats["/etc/step-ca/db"]["mode"]) == ("750", "700")


async def test_service_installs_hardened_unit_and_enables(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "step_ca_initialize", "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "step_ca_service", "--apply")
    unit = host.remote_files[fleet.common.UNIT_PATH]
    assert b"NoNewPrivileges=true" in unit
    assert b"ProtectSystem=strict" in unit
    assert b'ReadWritePaths="/etc/step-ca/db" "/etc/step-ca/certs"' in unit
    assert b"AmbientCapabilities" not in unit
    stats = host.file_stats[fleet.common.UNIT_PATH]
    assert (stats["user"], stats["group"], str(stats["mode"])) == ("root", "root", "644")
    assert host.services["step-ca.service"] == "active"
    assert "step-ca.service" in host.enabled_services
    service = next(cmd for _name, cmd in fleet.commands if isinstance(
        cmd, StepServiceCommand
    ))
    assert "systemctl daemon-reload" in service.shell()
    assert "systemctl restart step-ca.service" in service.shell()
    assert "systemctl enable step-ca.service" in service.shell()


async def test_provisioners_land_in_ca_json_and_conflicts_raise(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "step_ca_initialize", "--apply")
    await invoke(examples, fleet, "step_ca_provisioners", "--apply")
    config = json.loads(host.remote_files[fleet.common.CONFIG_PATH])
    names = [(p["name"], p["type"]) for p in config["provisioners"]]
    assert names == [("admin", "JWK"), ("internal", "ACME"), ("ci", "JWK")]
    add = [cmd for _name, cmd in fleet.commands if isinstance(
        cmd, StepProvisionerAddCommand
    )]
    assert [cmd.provisioner_name for cmd in add] == ["internal", "ci"]
    assert "--ca-url=https://localhost:9000" in add[0].shell()
    assert "--create" in add[1].shell()
    assert fleet.common.DEMO_PASSWORD.strip() not in add[1].shell()

    clash = op(
        step_ca.ensure_provisioner,
        name="Wrong type for an existing name",
        provisioner_name="ci",
        provisioner_type="ACME",
        ca_config=fleet.common.CONFIG_PATH,
        sudo=True,
    )
    with pytest.raises(OperationError, match="different type"):
        await materialize(host, clash)

    fresh = SimulatedHost(name="empty", family="Ubuntu")
    with pytest.raises(OperationError, match="initialized"):
        await materialize(fresh, clash)


async def test_inspection_reads_the_five_facts(examples, fleet):
    result = await invoke(examples, fleet, "step_ca_inspect")
    assert not fleet.commands
    row = result["ca01"]
    assert row["step_ca_version"] is None
    assert not row["initialized"]
    assert row["provisioners"] == ()
    assert row["root"] is None
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "step_ca_inspect", "--check")
    assert exc.value.code == 1
    for name in ("step_ca_hello", "step_ca_install", "step_ca_initialize"):
        await invoke(examples, fleet, name, "--apply")
    await invoke(examples, fleet, "step_ca_service", "--apply")
    await invoke(examples, fleet, "step_ca_provisioners", "--apply")
    fleet.commands.clear()
    result = await invoke(examples, fleet, "step_ca_inspect", "--check")
    assert examples["step_ca_inspect"].complete(result)
    row = result["ca01"]
    assert row["step_ca_version"] == fleet.common.STEP_VERSION
    assert row["provisioners"] == ("admin (JWK)", "internal (ACME)", "ci (JWK)")
    assert row["root"]["subject"] == "CN=Reemote Lab CA"
    assert all(host.aclose.await_count for host in fleet.hosts.values())
    assert not fleet.commands


async def test_standdown_stops_without_deleting(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    for name in MUTATING_NAMES[:5]:
        await invoke(examples, fleet, name, "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "step_ca_standdown", "--apply")
    assert [type(cmd) for _name, cmd in fleet.commands] == [StepServiceCommand]
    assert host.services["step-ca.service"] == "inactive"
    assert "step-ca.service" not in host.enabled_services
    fleet.commands.clear()
    await invoke(examples, fleet, "step_ca_standdown", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)
    for path in (fleet.common.CONFIG_PATH, fleet.common.PASSWORD_FILE, fleet.common.UNIT_PATH):
        assert path in host.remote_files


@pytest.mark.parametrize("name", MUTATING_NAMES)
async def test_off_family_hosts_are_not_mutated(examples, name):
    # Alpine boots OpenRC and has no systemd unit manager, so it stays excluded
    # from the supported families; its requests are skipped, never applied.
    host = SimulatedHost(name="off", family="Alpine")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "Alpine", "connection": {}}],
        examples[name].deploy,
        host_factory=lambda _entry: host,
    )
    assert not host.remote_files
    assert not host.file_stats
    assert not host.directory_stats
    assert not any(entry.changed for entry in report.log)


async def test_install_runs_on_redhat_through_dnf(examples):
    # A RedHat host is a supported family: the prerequisites install via dnf
    # (never apt) and the account and pinned binaries land exactly as on Ubuntu.
    common = examples[NAMES[0]]
    commands = []

    class RhHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append(cmd)
            return super().execute_command(cmd, **kwargs)

    host = RhHost(name="rh", family="RedHat")
    _plans, report, _hosts = await run(
        [{"host": "rh", "family": "RedHat", "connection": {}}],
        examples["step_ca_install"].deploy,
        host_factory=lambda _entry: host,
    )
    assert any(isinstance(cmd, DnfInstallCommand) for cmd in commands)
    assert not any(isinstance(cmd, AptInstallCommand) for cmd in commands)
    assert any(entry.changed for entry in report.log)
    assert "step" in host.os_groups
    assert host.os_users["step"]["shell"] == "/usr/sbin/nologin"
    assert host.step_versions == {
        "step": common.STEP_VERSION,
        "step-ca": common.STEP_VERSION,
    }


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(fences) == 10
    out = await transcript(examples, fleet, "step_ca_hello")
    assert out == fences[1]
    out = await transcript(examples, fleet, "step_ca_install", "--apply")
    assert out == fences[2]
    out = await transcript(examples, fleet, "step_ca_initialize", "--apply")
    assert out == fences[3]
    out = await transcript(examples, fleet, "step_ca_initialize", "--apply")
    assert out == fences[4]
    out = await transcript(examples, fleet, "step_ca_service", "--apply")
    assert out == fences[5]
    out = await transcript(examples, fleet, "step_ca_provisioners", "--apply")
    assert out == fences[6]
    out = await transcript(examples, fleet, "step_ca_inspect", "--check")
    assert out == fences[7]
    out = await transcript(examples, fleet, "step_ca_standdown", "--apply")
    assert out == fences[8]
    out = await transcript(examples, fleet, "step_ca_standdown", "--apply")
    assert out == fences[9]


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await replay(examples, fleet, "initial-workflow")
    assert sorted(host.remote_files) == sorted(
        [
            "/tmp/reemote-hello.txt",
            "/tmp/reemote-host.txt",
            fleet.common.PASSWORD_FILE,
            fleet.common.CONFIG_PATH,
            fleet.common.UNIT_PATH,
        ]
    )
    config = json.loads(host.remote_files[fleet.common.CONFIG_PATH])
    assert {p["name"] for p in config["provisioners"]} == {"admin", "internal", "ci"}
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
        "https://smallstep.com/docs/",
        "https://smallstep.com/docs/step-ca/getting-started/",
        "https://smallstep.com/blog/private-acme-server/",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/step_ca/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/step_ca.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/apt.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/files.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/systemd.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/examples.md",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("ansible", "medium", "certpulse", "roof maker", "maxey"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
