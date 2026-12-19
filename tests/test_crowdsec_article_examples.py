# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline execution, stateful workflow and shell tests for the CrowdSec article."""

import ast
import base64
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

import pytest

from reemote import Host, Shell, run, run_waves, validate_inventory
from reemote.modules.dnf.dnf import DnfInstallCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples/articles/crowdsec"
ARTICLE = ROOT / "docs/articles/crowdsec.md"
NAMES = (
    "crowdsec_article_common",
    "crowdsec_hello",
    "crowdsec_provision",
    "crowdsec_tunnel",
    "crowdsec_hub",
    "crowdsec_agents",
    "crowdsec_bouncers",
    "crowdsec_decisions",
    "crowdsec_inspect",
    "crowdsec_deprovision",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)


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


def build_fleet(examples, entries, monkeypatch, tmp_path):
    """Wire the article's scripts to simulated hosts for one fleet roster."""
    common = examples["crowdsec_article_common"]
    commands = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            return super().execute_command(cmd, **kwargs)

        def generate_wireguard_keypair(self, interface, key_dir):
            # The general simulator uses identical interface-derived keys and hex
            # public keys. Give this multi-host test realistic, distinct shapes.
            super().generate_wireguard_keypair(interface, key_dir)
            private = base64.b64encode(hashlib.sha256(self.name.encode()).digest())
            self.remote_files[f"{key_dir}/{interface}.key"] = private + b"\n"
            self.wireguard_public_keys[interface] = base64.b64encode(
                hashlib.sha256(private).digest()
            ).decode()

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in entries}
    hub = hosts[common.hub_entry(entries)["host"]]
    reports = []
    actions = []
    enrollments = []
    validations = []
    failures = set()
    closes = []
    for host in hosts.values():
        host.elevated_crowdsec_collections["example/keep"] = {"name": "example/keep"}

        async def close(name=host.name):
            closes.append(name)

        monkeypatch.setattr(host, "aclose", close)

    async def driver(entries, deploy, *, dry=False):
        result = await run_waves(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        reports.append((dry, result[0]))
        return result

    async def shell(host, command, *, sudo=False, **_kwargs):
        assert sudo, command
        actions.append((host.name, command))
        result = {"exit_status": 0, "stdout": "", "stderr": ""}
        if any(marker in command for marker in failures):
            return {
                "exit_status": 19,
                "stdout": "private-failure-output",
                "stderr": "private-failure-output",
            }
        if "cscli lapi register" in command:
            assert hub.services.get("crowdsec.service") == "active"
            assert common.INTERFACE in host.wireguard_interfaces
            if common.CREDENTIALS not in host.remote_files:
                enrollments.append(host.name)
                # Model the write as the existence marker and metadata the
                # elevated umask actually produces, so a later fact-based read
                # -- the teardown's removal among them -- sees the file.
                host.remote_files[common.CREDENTIALS] = b"password: secret-on-target\n"
                host.existing_files.add(common.CREDENTIALS)
                host.file_stats[common.CREDENTIALS] = {
                    "mode": 600,
                    "user": "root",
                    "group": "root",
                }
                hub.elevated_crowdsec_machines[f"reemote-{host.name}"] = {
                    "machineId": f"reemote-{host.name}",
                    "ipAddress": host.extra["wg_address"].split("/")[0],
                    "isValidated": False,
                }
        elif command.startswith("cscli machines validate "):
            name = shlex.split(command)[-1]
            validations.append(name)
            hub.elevated_crowdsec_machines[name]["isValidated"] = True
        elif command == "crowdsec -t":
            assert common.ACQUIS in host.remote_files
            assert common.INTERFACE in host.wireguard_interfaces
            if host.extra["crowdsec_role"] == "spoke":
                assert common.CREDENTIALS in host.remote_files
                assert hub.elevated_crowdsec_machines[f"reemote-{host.name}"][
                    "isValidated"
                ]
        elif command == "cscli lapi status":
            assert host.services.get("crowdsec.service") == "active"
        elif "grep -Fxq" in command:
            if examples["crowdsec_bouncers"].OVERRIDE not in host.remote_files:
                result["exit_status"] = 1
        else:
            pytest.fail(f"unmodelled article action: {command}")
        return result

    monkeypatch.setattr(common, "run_waves", driver)
    monkeypatch.setattr(Shell, "process", shell)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(examples["crowdsec_tunnel"], "Host", factory)
    monkeypatch.setattr(examples["crowdsec_inspect"], "Host", factory)
    inventory_path = tmp_path / "fleet.json"
    inventory_path.write_text(json.dumps(entries))
    key_path = tmp_path / "public.asc"
    key_path.write_text(
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\noffline-public-key-fixture\n"
    )
    return SimpleNamespace(
        hosts=hosts,
        hub=hub,
        reports=reports,
        commands=commands,
        actions=actions,
        enrollments=enrollments,
        validations=validations,
        failures=failures,
        closes=closes,
        inventory=entries,
        inventory_path=inventory_path,
        key_path=key_path,
        common=common,
    )


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    return build_fleet(examples, inventory, monkeypatch, tmp_path)


@pytest.fixture
def redhat_fleet(examples, inventory, monkeypatch, tmp_path):
    """The same two-host fleet, re-rostered as the other supported family."""
    entries = [{**entry, "family": "RedHat"} for entry in inventory]
    return build_fleet(examples, entries, monkeypatch, tmp_path)


def workflow(marker):
    tail = ARTICLE.read_text().split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    return [shlex.split(line) for line in block.splitlines() if line.strip()]


def script_and_argv(command: list[str]) -> tuple[str, list[str]]:
    """The example's module name and its argv, split out of a documented run.

    The article spells each run as ``uv run python <script> ...``, so the script is
    whatever follows the ``python`` token rather than a fixed position.
    """
    script_at = command.index("python") + 1
    return Path(command[script_at]).stem, command[script_at + 1 :]


async def replay(examples, fleet, marker):
    for command in workflow(marker):
        name, argv = script_and_argv(command)
        argv[argv.index("--inventory") + 1] = str(fleet.inventory_path)
        if "--repo-key" in argv:
            argv[argv.index("--repo-key") + 1] = str(fleet.key_path)
        await examples[name].main(argv)


def test_canonical_section_verbatim_and_structure():
    heading = "## Try the canonical example first"
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    canonical = alpine.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    article = ARTICLE.read_text()
    section = article.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    bridge = (
        "Unlike the throwaway-container quickstart, the following examples target "
        "persistent Ubuntu and RedHat hosts over SSH. They reuse host state, so reruns "
        "demonstrate convergence; applying them changes real networking and security "
        "services."
    )
    assert section == canonical + "\n\n" + bridge
    assert article.startswith(
        "# Implement Wireguard and Crowdsec security for your servers in Python\n"
    )
    assert article.index("## Inventory") < article.index("## Runnable example index")
    assert article.rsplit("\n## ", 1)[-1].startswith("Implementation summary")
    assert ("CrowdSec and WireGuard", "articles/crowdsec.md") in nav_entries()


async def test_canonical_fence_executes_preview_then_apply(monkeypatch, capsys):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == 1
    tree = ast.parse(blocks[0])
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    module = types.ModuleType("crowdsec_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    runs = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        runs.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _ in runs] == [True, False]
    assert all(not host.remote_files for host in runs[0][1][2])
    for host in runs[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert (
            host.remote_files["/tmp/reemote-host.txt"]
            == f"written on {host.name}\n".encode()
        )
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


@pytest.mark.parametrize("name", NAMES[1:])
def test_each_script_is_indexed_and_direct_cli_help_works(name, tmp_path):
    article = ARTICLE.read_text()
    assert f"[`{name}.py`]" in article
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout


def test_article_relative_links_and_references():
    text = ARTICLE.read_text()
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for domain in (
        "lumadock.com",
        "docs.crowdsec.net",
        "academy.crowdsec.net",
        "wireguard.com",
        "jasoneckert.github.io",
        "netmaker.io",
        "kums.medium.com",
    ):
        assert domain in text
    for attribution in (
        "b.aklein.me",
        "oneuptime",
        "dev.to",
        "tangramvision",
        "colan.pro",
    ):
        assert attribution not in text, attribution


def test_inventory_validates_and_loading_is_explicit(examples, inventory, tmp_path):
    validate_inventory(inventory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    common = examples["crowdsec_article_common"]
    assert common.load_inventory(path) == inventory
    assert common.lapi_url(common.hub_entry(inventory)) == "http://10.77.0.1:8080/"
    for entry in inventory:
        host = Host.from_inventory(entry)
        assert host.family == "Ubuntu"
        assert host.extra["crowdsec_role"] == entry["crowdsec_role"]
        assert host.extra["wg_address"] == entry["wg_address"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("family", "Alpine"),
        ("connector", "docker"),
        ("wg_address", "127.0.0.1/32"),
        ("wg_address", "10.77.0.2/24"),
        ("wg_address", "10.77.0.1/32"),
        ("crowdsec_role", "hub"),
        ("crowdsec_role", "unknown"),
        ("host", "bad;command"),
    ],
)
def test_invalid_inventory_rejected(examples, inventory, tmp_path, field, value):
    entry = inventory[1]
    if field == "connector":
        entry["connection"][field] = value
    else:
        entry[field] = value
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError):
        examples["crowdsec_article_common"].load_inventory(path)


async def test_documented_workflow_then_rerun_converges(examples, fleet, capsys):
    await replay(examples, fleet, "crowdsec-initial-workflow")
    assert len(fleet.enrollments) == len(fleet.inventory) - 1
    assert fleet.validations == [f"reemote-{name}" for name in fleet.enrollments]
    snapshots = {
        name: copy.deepcopy(host.remote_files) for name, host in fleet.hosts.items()
    }
    fleet.reports.clear()
    await replay(examples, fleet, "crowdsec-rerun-workflow")
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )
    assert {name: host.remote_files for name, host in fleet.hosts.items()} == snapshots
    assert len(fleet.enrollments) == len(fleet.inventory) - 1
    assert len(fleet.validations) == len(fleet.inventory) - 1
    output = capsys.readouterr().out
    assert "secret-on-target" not in output
    for host in fleet.hosts.values():
        config_path = f"/etc/wireguard/{fleet.common.INTERFACE}.conf"
        key_path = config_path.replace(".conf", ".key")
        private = host.remote_files[key_path].strip()
        assert private.decode() not in output
        assert b"PrivateKey = " + private in host.remote_files[config_path]
        assert "example/keep" in host.elevated_crowdsec_collections
        assert not host.wireguard_ip_forward
        assert host.services["crowdsec.service"] == "active"
        assert b"0.0.0.0/0" not in host.remote_files[config_path]


async def test_preview_never_mutates_or_executes_actions(examples, fleet):
    args = ["--inventory", str(fleet.inventory_path)]
    for name in (
        "crowdsec_hello",
        "crowdsec_hub",
        "crowdsec_agents",
        "crowdsec_bouncers",
        "crowdsec_decisions",
        "crowdsec_deprovision",
    ):
        await examples[name].main(args)
    await examples["crowdsec_provision"].main(
        [*args, "--repo-key", str(fleet.key_path)]
    )
    assert not fleet.actions
    assert all(not host.remote_files for host in fleet.hosts.values())
    assert all(dry for dry, _report in fleet.reports)


async def test_tunnel_missing_public_key_closes_hosts_without_apply(examples, fleet):
    with pytest.raises(ValueError, match="apply the provisioner first"):
        await examples["crowdsec_tunnel"].main(
            ["--inventory", str(fleet.inventory_path), "--apply"]
        )
    assert not fleet.reports
    assert set(fleet.closes) == set(fleet.hosts)


async def test_duplicate_public_keys_refused(examples, fleet):
    for host in fleet.hosts.values():
        host.wireguard_public_keys[fleet.common.INTERFACE] = base64.b64encode(
            b"x" * 32
        ).decode()
    with pytest.raises(ValueError, match="share a WireGuard identity"):
        await examples["crowdsec_tunnel"].public_keys(fleet.inventory)


async def test_validation_failure_stops_before_restart_and_hides_output(
    examples, fleet, capsys
):
    await replay(examples, fleet, "crowdsec-initial-workflow")
    fleet.hub.remote_files["/etc/crowdsec/config.yaml.local"] = b"drift"
    fleet.failures.add("crowdsec -t")
    fleet.commands.clear()
    previous = len(fleet.actions)
    with pytest.raises(RuntimeError, match="configuration validation failed"):
        await examples["crowdsec_hub"].main(
            ["--inventory", str(fleet.inventory_path), "--apply"]
        )
    assert not any(
        command == "cscli lapi status" for _host, command in fleet.actions[previous:]
    )
    assert not any(isinstance(cmd, SystemctlCommand) for _name, cmd in fleet.commands)
    assert "private-failure-output" not in capsys.readouterr().out


async def test_registration_failure_aborts_later_agent_phases(examples, fleet, capsys):
    fleet.failures.add("cscli lapi register")
    with pytest.raises(RuntimeError, match="Registration on security-spoke failed"):
        await examples["crowdsec_agents"].main(
            ["--inventory", str(fleet.inventory_path), "--apply"]
        )
    assert not fleet.commands
    assert not fleet.validations
    assert all(not host.remote_files for host in fleet.hosts.values())
    assert "private-failure-output" not in capsys.readouterr().out


@pytest.mark.parametrize("name", ["crowdsec_tunnel", "crowdsec_inspect"])
async def test_fact_failure_closes_all_hosts(examples, fleet, monkeypatch, name):
    async def fail(*_args, **_kwargs):
        raise RuntimeError("offline read failure")

    monkeypatch.setattr(examples[name], "gather_fact", fail)
    with pytest.raises(RuntimeError, match="offline read failure"):
        await examples[name].main(["--inventory", str(fleet.inventory_path)])
    assert sorted(fleet.closes) == sorted(fleet.hosts)
    assert not fleet.commands


async def test_tunnel_preview_preserves_existing_state(examples, fleet):
    await replay(examples, fleet, "crowdsec-initial-workflow")
    snapshots = {
        name: copy.deepcopy(host.remote_files) for name, host in fleet.hosts.items()
    }
    fleet.commands.clear()
    fleet.actions.clear()
    await examples["crowdsec_tunnel"].main(["--inventory", str(fleet.inventory_path)])
    assert not fleet.commands
    assert not fleet.actions
    assert {name: host.remote_files for name, host in fleet.hosts.items()} == snapshots


async def test_machine_source_ip_mismatch_never_validates(examples, fleet):
    hub = fleet.hub
    for entry in fleet.inventory[1:]:
        hub.elevated_crowdsec_machines[f"reemote-{entry['host']}"] = {
            "ipAddress": "10.77.0.99"
        }
    with pytest.raises(ValueError, match="pinned WireGuard IP"):
        await run_waves(
            [fleet.inventory[0]],
            lambda host: examples["crowdsec_agents"].validation(
                host, fleet.inventory[1:]
            ),
            host_factory=lambda _entry: hub,
        )
    assert not fleet.validations


async def test_bouncer_requires_ack_and_provisioned_secret(examples, fleet):
    args = ["--inventory", str(fleet.inventory_path), "--apply"]
    with pytest.raises(SystemExit) as error:
        await examples["crowdsec_bouncers"].main(args)
    assert error.value.code == 2
    # The first host passes; the second fails. No host may start installing.
    fleet.hub.remote_files[examples["crowdsec_bouncers"].OVERRIDE] = b"external key"
    with pytest.raises(RuntimeError, match="Bouncer secret preflight"):
        await examples["crowdsec_bouncers"].main([*args, "--ack-firewall"])
    assert not fleet.commands
    assert all(
        "crowdsec-firewall-bouncer.service" not in host.services
        for host in fleet.hosts.values()
    )


async def test_bouncer_and_decision_lifecycle(examples, fleet):
    await replay(examples, fleet, "crowdsec-initial-workflow")
    bouncers = examples["crowdsec_bouncers"]
    for host in fleet.hosts.values():
        host.remote_files[bouncers.OVERRIDE] = (
            b"api_key: externally-provisioned-fixture\n"
        )
    args = ["--inventory", str(fleet.inventory_path), "--apply"]
    await bouncers.main([*args, "--ack-firewall"])
    fleet.reports.clear()
    await bouncers.main([*args, "--ack-firewall"])
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )
    fleet.commands.clear()
    await bouncers.main([*args, "--ack-firewall", "--reload-secrets"])
    assert {
        name
        for name, cmd in fleet.commands
        if isinstance(cmd, SystemctlCommand)
        and cmd.action == "restart"
        and cmd.unit == "crowdsec-firewall-bouncer.service"
    } == set(fleet.hosts)
    decisions = examples["crowdsec_decisions"]
    await decisions.main(args)
    assert any(
        row["value"] == decisions.TEST_IP
        for row in fleet.hub.elevated_crowdsec_decisions
    )
    fleet.reports.clear()
    await decisions.main(args)
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )
    await decisions.main([*args, "--remove"])
    assert not fleet.hub.elevated_crowdsec_decisions


@pytest.mark.parametrize(("family", "emits"), [("Alpine", False), ("RedHat", True)])
def test_family_gate_in_the_deploy_factories(examples, inventory, family, emits):
    """Every factory guards on the loader's two supported families, and nothing else.

    The host here keeps the article's ``crowdsec`` tag, so the guard is asked about
    the family alone: a tagless host would short-circuit on tags and prove nothing.
    """
    common = examples["crowdsec_article_common"]
    hub = common.hub_entry(inventory)
    host = Host.from_inventory({**inventory[1], "family": family})
    deploys = [
        examples["crowdsec_provision"].build_deploy(inventory, b"public"),
        examples["crowdsec_tunnel"].build_deploy(
            inventory, {entry["host"]: "AAA=" for entry in inventory}
        ),
        examples["crowdsec_bouncers"].build_deploy(hub, False),
        examples["crowdsec_deprovision"].deploy,
        lambda host: common.detection_config(host, hub),
        lambda host: examples["crowdsec_agents"].registration(host, hub),
    ]
    # ``next`` rather than ``list``: past the first request each body waits on a
    # checkpoint or action result that only the wave driver can hand back.
    assert [next(deploy(host), None) is not None for deploy in deploys] == (
        [emits] * len(deploys)
    )


def test_both_supported_families_are_selected(examples, inventory, tmp_path):
    """A mixed Ubuntu/RedHat fleet loads whole; an Alpine entry is refused."""
    common = examples["crowdsec_article_common"]
    mixed = [inventory[0], {**inventory[1], "family": "RedHat"}]
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps(mixed))
    assert common.load_inventory(path) == mixed
    for family in common.SUPPORTED_FAMILIES:
        host = Host.from_inventory({**inventory[1], "family": family})
        assert common.eligible(host), family
        assert common.acquis_text(family)
    assert not common.eligible(
        Host.from_inventory({**inventory[1], "family": "Alpine"})
    )


async def test_redhat_fleet_installs_with_dnf_and_converges(
    examples, redhat_fleet, capsys
):
    """The documented workflow on the other supported family, end to end."""
    await replay(examples, redhat_fleet, "crowdsec-initial-workflow")
    fleet = redhat_fleet
    provision = examples["crowdsec_provision"]
    assert len(fleet.enrollments) == len(fleet.inventory) - 1
    for host in fleet.hosts.values():
        repo = host.remote_files[f"/etc/yum.repos.d/{provision.REPO_NAME}.repo"]
        for url in (provision.REPO_KEY_URL, *provision.PACKAGE_KEY_URLS):
            assert url.encode() in repo, url
        assert b"repo_gpgcheck = 1" in repo or b"repo_gpgcheck=1" in repo
        # The deb half of the dispatch is never reached: no keyring, no sources.
        assert provision.KEYRING not in host.remote_files
        assert not any(
            path.startswith("/etc/apt/sources.list.d/") for path in host.remote_files
        )
        assert b"_SYSTEMD_UNIT=sshd.service" in host.remote_files[fleet.common.ACQUIS]
        assert provision.EPEL_PACKAGES[0] in host.packages
    # Enterprise Linux ships wireguard-tools from EPEL, and one dnf transaction
    # cannot see a repository file that same transaction installs: the enable has
    # to be its own earlier request.
    installs = [
        cmd.packages
        for _name, cmd in fleet.commands
        if isinstance(cmd, DnfInstallCommand)
    ]
    enabled = next(i for i, names in enumerate(installs) if "epel-release" in names)
    tools = next(i for i, names in enumerate(installs) if "wireguard-tools" in names)
    assert enabled < tools
    output = capsys.readouterr().out
    assert "secret-on-target" not in output
    fleet.reports.clear()
    await replay(examples, fleet, "crowdsec-rerun-workflow")
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )


async def test_deprovision_uninstalls_the_article_and_keeps_the_rest(
    examples, fleet
):
    """The teardown inverts the provisioner on Ubuntu, then converges on rerun."""
    await replay(examples, fleet, "crowdsec-initial-workflow")
    bouncers = examples["crowdsec_bouncers"]
    for host in fleet.hosts.values():
        host.remote_files[bouncers.OVERRIDE] = (
            b"api_key: externally-provisioned-fixture\n"
        )
    args = ["--inventory", str(fleet.inventory_path), "--apply"]
    await bouncers.main([*args, "--ack-firewall"])
    provision = examples["crowdsec_provision"]
    deprovision = examples["crowdsec_deprovision"]
    fleet.reports.clear()
    await deprovision.main(args)
    for host in fleet.hosts.values():
        assert (
            f"/etc/apt/sources.list.d/{provision.REPO_NAME}.list"
            not in host.remote_files
        )
        assert provision.KEYRING not in host.remote_files
        assert "crowdsec" not in host.apt_packages
        assert bouncers.ENFORCEMENT[1] not in host.apt_packages
        for path in deprovision.OWNED_FILES:
            assert path not in host.remote_files, path
        assert fleet.common.ACQUIS_DIR not in host.directory_stats
        assert host.services["crowdsec.service"] == "inactive"
        assert "crowdsec.service" not in host.enabled_services
        # What the article does not own outlives it: the general-purpose tools,
        # the distribution's own firewall backend, the running tunnel, and the
        # bouncer key this suite was never given.
        assert "wireguard-tools" in host.apt_packages
        assert bouncers.ENFORCEMENT[0] in host.apt_packages
        assert bouncers.OVERRIDE in host.remote_files
        config_path = f"/etc/wireguard/{fleet.common.INTERFACE}.conf"
        assert config_path in host.remote_files
        assert fleet.common.INTERFACE in host.wireguard_interfaces
    # Removing what is already gone has to stay silent, and the wave-3 daemon
    # reload is requested only after a real unit-file removal.
    fleet.reports.clear()
    await deprovision.main(args)
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )


async def test_deprovision_on_redhat_removes_the_repo_and_keeps_epel(
    examples, redhat_fleet
):
    """The dnf leg drops the ``.repo`` file but leaves EPEL enabled."""
    await replay(examples, redhat_fleet, "crowdsec-initial-workflow")
    fleet = redhat_fleet
    provision = examples["crowdsec_provision"]
    deprovision = examples["crowdsec_deprovision"]
    args = ["--inventory", str(fleet.inventory_path), "--apply"]
    await deprovision.main(args)
    for host in fleet.hosts.values():
        assert (
            f"/etc/yum.repos.d/{provision.REPO_NAME}.repo" not in host.remote_files
        )
        assert "crowdsec" not in host.packages
        assert deprovision.REMOVED_PACKAGES[1] not in host.packages
        # ``epel-release`` is the distribution's own repository package: this
        # article only ever installed it, and removing it would take the whole
        # EPEL catalogue with it.
        assert provision.EPEL_PACKAGES[0] in host.packages
        assert "wireguard-tools" in host.packages
    fleet.reports.clear()
    await deprovision.main(args)
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )


async def test_deprovision_of_an_untouched_fleet_changes_nothing(examples, fleet):
    """Each removal reads its own state, so a never-provisioned host plans nothing."""
    await examples["crowdsec_deprovision"].main(
        ["--inventory", str(fleet.inventory_path), "--apply"]
    )
    assert all(not host.remote_files for host in fleet.hosts.values())
    assert all(
        not entry.changed
        for dry, report in fleet.reports
        if not dry
        for entry in report.merged().log
    )


def test_unsupported_family_is_rejected_by_the_loader(examples, inventory, tmp_path):
    """Alpine never reaches a deploy body: the loader refuses the entry."""
    path = tmp_path / "alpine.json"
    path.write_text(json.dumps([*inventory[:1], {**inventory[1], "family": "Alpine"}]))
    with pytest.raises(ValueError, match="Ubuntu or RedHat"):
        examples["crowdsec_article_common"].load_inventory(path)


@pytest.fixture
def native_tools(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = {
        "cscli": '#!/bin/sh\n[ "${REJECT:-0}" = 0 ] || exit 23\nwhile [ "$#" -gt 0 ]; do if [ "$1" = --file ]; then shift; file=$1; fi; shift; done\nprintf "password: target-only\\n" > "$file"\nprintf "called\\n" >> "$CALLS"\n',
        "chown": "#!/bin/sh\nexit 0\n",
        "stat": '#!/bin/sh\nprintf "%s\\n" "${METADATA:-0:0:600}"\n',
    }
    for name, content in scripts.items():
        path = bin_dir / name
        path.write_text(content)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    calls = tmp_path / "calls"
    monkeypatch.setenv("CALLS", str(calls))
    return calls


def test_registration_shell_quotes_preserves_credentials_and_fails_safely(
    examples, native_tools, tmp_path, monkeypatch
):
    path = tmp_path / "credentials with ' quote.yaml"
    command = examples["crowdsec_agents"].registration_command(
        "safe-host", "http://10.77.0.1:8080/", str(path)
    )
    for _ in range(2):
        result = subprocess.run(
            ["sh", "-c", command], capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr
        assert not result.stdout
    assert native_tools.read_text().splitlines() == ["called"]
    assert path.read_text() == "password: target-only\n"
    assert path.stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("METADATA", "0:0:644")
    assert (
        subprocess.run(
            ["sh", "-c", command], capture_output=True, check=False
        ).returncode
        != 0
    )
    monkeypatch.setenv("REJECT", "1")
    failed_path = tmp_path / "failed.yaml"
    failed = examples["crowdsec_agents"].registration_command(
        "safe-host", "http://10.77.0.1:8080/", str(failed_path)
    )
    assert (
        subprocess.run(
            ["sh", "-c", failed], capture_output=True, check=False
        ).returncode
        == 23
    )
    assert not failed_path.exists()
    link = tmp_path / "link.yaml"
    link.symlink_to(path)
    linked = examples["crowdsec_agents"].registration_command(
        "safe-host", "http://10.77.0.1:8080/", str(link)
    )
    assert (
        subprocess.run(
            ["sh", "-c", linked], capture_output=True, check=False
        ).returncode
        != 0
    )
    assert path.read_text() == "password: target-only\n"
    for existing in (tmp_path / "empty.yaml", tmp_path / "directory.yaml"):
        if existing.name == "empty.yaml":
            existing.touch()
        else:
            existing.mkdir()
        invalid = examples["crowdsec_agents"].registration_command(
            "safe-host", "http://10.77.0.1:8080/", str(existing)
        )
        assert (
            subprocess.run(
                ["sh", "-c", invalid], capture_output=True, check=False
            ).returncode
            != 0
        )
    assert native_tools.read_text().splitlines() == ["called"]


def test_bouncer_preflight_shell_checks_url_key_and_metadata(
    examples, native_tools, tmp_path, monkeypatch
):
    path = tmp_path / "bouncer ' config.yaml.local"
    url = "http://10.77.0.1:8080/"
    command = examples["crowdsec_bouncers"].preflight_command(url, str(path))
    assert (
        subprocess.run(
            ["sh", "-c", command], capture_output=True, check=False
        ).returncode
        != 0
    )
    path.write_text(f"api_url: {url}\napi_key: {'a' * 32}\n")
    assert (
        subprocess.run(
            ["sh", "-c", command], capture_output=True, check=False
        ).returncode
        == 0
    )
    monkeypatch.setenv("METADATA", "1000:1000:600")
    assert (
        subprocess.run(
            ["sh", "-c", command], capture_output=True, check=False
        ).returncode
        != 0
    )
    monkeypatch.setenv("METADATA", "0:0:600")
    path.write_text("api_url: http://public.example/\napi_key: placeholder\n")
    assert (
        subprocess.run(
            ["sh", "-c", command], capture_output=True, check=False
        ).returncode
        != 0
    )
