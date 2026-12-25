# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the tailscale article.

The scripts are imported from ``examples/articles/tailscale`` and exercised against
``SimulatedHost``; the canonical container fence is executed straight from the
article. No SSH connection, tailscale/WireGuard binary or network change is
involved, and the auth key is supplied through the environment rather than any
file so no secret is written by the suite.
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
    OperationRequest,
    apt,
    dnf,
    run,
    validate_inventory,
)
from reemote.core import OperationError
from reemote.modules.apt.apt import AptInstallCommand
from reemote.modules.dnf.dnf import DnfInstallCommand
from reemote.modules.files.files import InstallCommand, InstallSpoolCommand
from reemote.modules.sysctl.sysctl import SysctlSetCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from reemote.modules.tailscale.tailscale import (
    TailscaleAuthenticateCommand,
    TailscaleAuthUploadCommand,
    TailscaleSetCommand,
)
from reemote.modules.wireguard.wireguard import (
    WireguardConfigInstallCommand,
    WireguardConfigUploadCommand,
    WireguardInstallCommand,
    WireguardKeypairCommand,
    WireguardServiceCommand,
)
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[2]
ARTICLE = ROOT / "docs/articles/tailscale.md"
EXAMPLES = ROOT / "examples/articles/tailscale"
NAMES = (
    "tailscale_article_common",
    "tailscale_hello",
    "tailscale_install",
    "tailscale_connect",
    "tailscale_subnet_router",
    "tailscale_inspect",
    "wireguard_tunnel",
)
SCRIPT_NAMES = NAMES[1:]
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence "
    "against persistent host state."
)
AUTH_KEY = "tskey-auth-0123456789abcdef"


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
    provisioned = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            return super().execute_command(cmd, **kwargs)

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        monkeypatch.setattr(host, "aclose", AsyncMock())
        # The article's host is one the tailscale provisioner has prepared, so the
        # CLI sits on its PATH: that is the presence ``tailscale_inspect`` probes.
        host.command_paths["tailscale"] = "/usr/bin/tailscale"

    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        calls.append((dry, result))
        return result

    async def provision(entries):
        # The module examples' provisioner stages and runs Tailscale's official
        # install script -- a network fetch and package install the offline suite
        # must avoid. What is under test here is that the rows ask for the pass,
        # so the recorder notes the host names it was handed.
        provisioned.append([entry["host"] for entry in entries])

    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "run", driver)
    monkeypatch.setattr(common, "provision_tailscale", provision)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(examples["tailscale_inspect"], "Host", factory)
    monkeypatch.setenv("TAILSCALE_AUTH_KEY", AUTH_KEY)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        calls=calls,
        provisioned=provisioned,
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


def seed_running(host: SimulatedHost) -> None:
    """Report the tailnet backend as Running on both the plain and elevated tiers."""
    for state in (host.tailscale_status, host.elevated_tailscale_status):
        state.update(
            backend_state="Running",
            online=True,
            self_dns_name="ubuntu.example.ts.net",
            tailscale_ips=["100.64.0.1", "fd7a:115c:a1e0::1"],
            current_tailnet="example.ts.net",
        )


def seed_fleet_view(host: SimulatedHost) -> None:
    """Give the host the joined, routing tailnet the article's transcript shows."""
    seed_running(host)
    for ips in (host.tailscale_ips, host.elevated_tailscale_ips):
        ips[:] = ["100.64.0.1", "fd7a:115c:a1e0::1"]
    for prefs in (host.tailscale_prefs, host.elevated_tailscale_prefs):
        prefs.update(
            advertise_routes=["192.0.2.0/24"],
            accept_routes=True,
            ssh_enabled=False,
        )
    host.tailscale_peer_count = 2
    host.elevated_tailscale_peer_count = 2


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
        "# How to Use Tailscale and Wireguard to configure VPNs in Python\n"
    )
    intro = text.split("\n## ", 1)[0]
    for phrase in ("WireGuard is", "Tailscale builds", "Reemote is"):
        assert phrase in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    for earlier, later in (
        ("## How Tailscale and WireGuard relate", "## The Reemote tailscale module"),
        ("## The Reemote tailscale module", "## The Reemote wireguard module"),
        ("## The Reemote wireguard module", "## Inventory for the"),
        ("## Inventory for the", "## Runnable examples for the"),
        ("## Runnable examples for the", "## Run the canonical pair"),
    ):
        assert text.index(earlier) < text.index(later)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert (
        "Tailscale and WireGuard",
        "articles/tailscale.md",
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
    module = types.ModuleType("tailscale_canonical")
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
    assert f"examples/articles/tailscale/{name}.py" in text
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
    alpine = {"host": "alp", "family": "Alpine", "connection": {"connector": "ssh"}}
    path.write_text(json.dumps([ubuntu, redhat, alpine]))
    # Both systemd families load; the OpenRC family is dropped, not failed on.
    assert [entry["host"] for entry in common.load_inventory(path)] == ["ubuntu", "rh"]
    assert common.is_ubuntu_or_redhat(Host(name="h", family="Ubuntu"))
    assert common.is_ubuntu_or_redhat(Host(name="h", family="RedHat"))
    assert not common.is_ubuntu_or_redhat(Host(name="h", family="Alpine"))
    # One package operation per family keeps a single request name across the fleet.
    assert common.package_manager(Host(name="h", family="Ubuntu")) is apt.packages
    assert common.package_manager(Host(name="h", family="RedHat")) is dnf.packages
    # An inventory with no supported host is a valid no-op, not an error.
    path.write_text(json.dumps([alpine]))
    assert common.load_inventory(path) == []
    docker = dict(
        ubuntu,
        connection={
            "connector": "docker",
            "identifier": "ubuntu:24.04",
            "docker_cmd": "podman",
        },
    )
    path.write_text(json.dumps([docker]))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


EXPECTED_FIRST = {
    "tailscale_hello": (
        InstallSpoolCommand,
        InstallCommand,
        InstallSpoolCommand,
        InstallCommand,
    ),
    "tailscale_install": (
        AptInstallCommand,
        SystemctlCommand,
        SystemctlCommand,
    ),
    "tailscale_connect": (
        TailscaleAuthUploadCommand,
        TailscaleAuthenticateCommand,
    ),
    "wireguard_tunnel": (
        WireguardInstallCommand,
        WireguardKeypairCommand,
        WireguardConfigUploadCommand,
        WireguardConfigInstallCommand,
        WireguardServiceCommand,
        WireguardServiceCommand,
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
        assert request.when == (fleet.common.is_ubuntu_or_redhat,)
        assert request.sudo.elevates() is (name != "tailscale_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert not host.remote_files
    await invoke(examples, fleet, name, "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == EXPECTED_FIRST[name]
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_auth_key_never_reaches_a_command_or_log(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "tailscale_connect", "--apply")
    uploads = [
        cmd
        for _name, cmd in fleet.commands
        if isinstance(cmd, TailscaleAuthUploadCommand)
    ]
    assert len(uploads) == 1
    assert uploads[0].dest.startswith("/tmp/reemote-tailscale-auth-")
    assert AUTH_KEY not in str(uploads[0])
    for _name, cmd in fleet.commands:
        assert AUTH_KEY not in str(cmd)
    report = fleet.calls[-1][1][1]
    assert AUTH_KEY not in str([entry.reason for entry in report.log])
    assert not [path for path in host.remote_files if path.startswith("/tmp/")]


async def test_subnet_router_needs_an_authenticated_node_and_converges(examples, fleet):
    module = examples["tailscale_subnet_router"]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert requests == list(module.deploy(host))
    for request in requests:
        assert request.when == (fleet.common.is_ubuntu_or_redhat,)
        assert request.sudo.elevates()
    seed_running(host)
    await invoke(examples, fleet, "tailscale_subnet_router", "--apply")
    assert tuple(type(cmd) for _, cmd in fleet.commands) == (
        TailscaleSetCommand,
        SysctlSetCommand,
        SysctlSetCommand,
    )
    set_command = next(
        cmd for _name, cmd in fleet.commands if isinstance(cmd, TailscaleSetCommand)
    )
    assert set_command.shell() == (
        "sudo tailscale set --advertise-routes=192.0.2.0/24 --accept-routes=true"
    ).removeprefix("sudo ")
    assert module.ADVERTISED_ROUTES == ("192.0.2.0/24",)
    fleet.commands.clear()
    await invoke(examples, fleet, "tailscale_subnet_router", "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


async def test_configure_node_refuses_an_unauthenticated_host(examples, fleet):
    # backend_state stays at its Stopped default; configure_node must not proceed.
    with pytest.raises(OperationError, match="authenticate the node"):
        await invoke(examples, fleet, "tailscale_subnet_router", "--apply")


CLI_ROWS = ("tailscale_connect", "tailscale_subnet_router")
SELF_CONTAINED_ROWS = ("tailscale_hello", "tailscale_install", "wireguard_tunnel")


@pytest.mark.parametrize("name", CLI_ROWS)
async def test_rows_running_the_cli_provision_ahead_of_the_preview(
    examples, fleet, name, capsys
):
    # The rows that shell out to ``tailscale`` ask for the client first, and the pass
    # lands before the preview -- which is the phase whose fact read is what fails on
    # a host with no binary.
    seed_running(next(iter(fleet.hosts.values())))
    await invoke(examples, fleet, name)
    assert fleet.provisioned == [[entry["host"] for entry in fleet.inventory]]
    assert [dry for dry, _ in fleet.calls] == [True]
    assert not fleet.commands
    # The pass is the one change a preview makes, so it is announced, not silent.
    assert capsys.readouterr().out.startswith(
        "== Provisioning tailscale (provision_tailscale.py) ==\n"
    )


@pytest.mark.parametrize("name", SELF_CONTAINED_ROWS)
async def test_rows_that_never_name_the_cli_ask_no_one_to_provision(examples, fleet, name):
    await invoke(examples, fleet, name)
    assert not fleet.provisioned


async def test_inspect_reports_a_host_with_no_client_as_skipped(examples, fleet, capsys):
    # The read-only row probes for the binary instead of installing it: a host the
    # tailscale teardown returned to its pre-provision state is named, not fatal.
    next(iter(fleet.hosts.values())).command_paths.clear()
    rows = await invoke(examples, fleet, "tailscale_inspect")
    assert rows == {}
    out = capsys.readouterr().out
    assert "== Skipped (no tailscale client): ubuntu ==" in out
    assert "No selected host carries the tailscale client; nothing to read." in out
    assert not fleet.commands


async def test_inspect_check_refuses_a_fleet_it_could_not_read(examples, fleet):
    # An empty table is not a ready tailnet: the gate exists to catch exactly that.
    next(iter(fleet.hosts.values())).command_paths.clear()
    with pytest.raises(SystemExit) as raised:
        await invoke(examples, fleet, "tailscale_inspect", "--check")
    assert raised.value.code == 1


async def test_inspect_reads_the_host_that_carries_the_client(examples, fleet, capsys):
    seed_fleet_view(next(iter(fleet.hosts.values())))
    rows = await invoke(examples, fleet, "tailscale_inspect")
    assert list(rows) == ["ubuntu"]
    assert rows["ubuntu"]["backend_state"] == "Running"
    assert "== Skipped" not in capsys.readouterr().out


async def test_wireguard_config_uploads_a_secret_free_template(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await invoke(examples, fleet, "wireguard_tunnel", "--apply")
    upload = next(
        cmd for _name, cmd in fleet.commands
        if isinstance(cmd, WireguardConfigUploadCommand)
    )
    assert "@REEMOTE_PRIVATE_KEY@" in upload.content
    install = next(
        cmd for _name, cmd in fleet.commands
        if isinstance(cmd, WireguardConfigInstallCommand)
    )
    assert install.dest == fleet.common.WG_CONFIG
    assert host.remote_files[fleet.common.WG_CONFIG] is not None
    assert "@REEMOTE_PRIVATE_KEY@" not in host.remote_files[
        fleet.common.WG_CONFIG
    ].decode()
    assert not any(
        path.startswith("/tmp/reemote-wireguard-") for path in host.remote_files
    )


@pytest.mark.parametrize(
    "name",
    ("tailscale_hello", "tailscale_install", "tailscale_connect", "wireguard_tunnel"),
)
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
    assert not any(entry.changed for entry in report.log)


async def test_install_runs_on_redhat_through_dnf(examples):
    # RedHat is a supported family: the package installs through dnf, never apt,
    # and the systemd daemon request is issued exactly as it is on Ubuntu.
    commands = []

    class RhHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append(cmd)
            return super().execute_command(cmd, **kwargs)

    host = RhHost(name="rh", family="RedHat")
    _plans, report, _hosts = await run(
        [{"host": "rh", "family": "RedHat", "connection": {}}],
        examples["tailscale_install"].deploy,
        host_factory=lambda _entry: host,
    )
    assert any(isinstance(cmd, DnfInstallCommand) for cmd in commands)
    assert not any(isinstance(cmd, AptInstallCommand) for cmd in commands)
    assert any(isinstance(cmd, SystemctlCommand) for cmd in commands)
    assert any(entry.changed for entry in report.log)


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(fences) == 14
    out = await transcript(examples, fleet, "tailscale_hello")
    assert out == fences[1]
    out = await transcript(examples, fleet, "tailscale_install")
    assert out == fences[2]
    out = await transcript(examples, fleet, "tailscale_install", "--apply")
    assert fences[3] in out
    out = await transcript(examples, fleet, "tailscale_install", "--apply")
    assert out == fences[4]
    out = await transcript(examples, fleet, "tailscale_connect")
    assert out == fences[5]
    out = await transcript(examples, fleet, "tailscale_connect", "--apply")
    assert fences[6] in out
    out = await transcript(examples, fleet, "tailscale_connect", "--apply")
    assert out == fences[7]
    out = await transcript(examples, fleet, "tailscale_subnet_router", "--apply")
    assert fences[8] in out
    out = await transcript(examples, fleet, "tailscale_subnet_router", "--apply")
    assert out == fences[9]
    out = await transcript(examples, fleet, "wireguard_tunnel")
    assert out == fences[10]
    out = await transcript(examples, fleet, "wireguard_tunnel", "--apply")
    assert fences[11] in out
    out = await transcript(examples, fleet, "wireguard_tunnel", "--apply")
    assert out == fences[12]
    seed_fleet_view(next(iter(fleet.hosts.values())))
    out = await transcript(examples, fleet, "tailscale_inspect", "--check")
    assert out == fences[13]


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    host = next(iter(fleet.hosts.values()))
    await replay(examples, fleet, "initial-workflow")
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
        "https://tailscale.com/blog/how-tailscale-works",
        "https://tailscale.com/docs/concepts/wireguard",
        "https://tailscale.com/compare/wireguard",
        "https://contabo.com/blog/wireguard-vs-tailscale/",
        "https://www.kunalganglani.com/blog/tailscale-vs-wireguard",
        "https://www.vpnsmith.com/en/blog/tailscale-vs-wireguard",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/tailscale/",
        "https://reemote.org/modules/tailscale/",
        "https://reemote.org/modules/wireguard/",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("ansible", "nicholas synovic", "oneuptime", "geerling"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
