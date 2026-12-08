# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Exercise every iptables article example without contacting real hosts."""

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

from reemote import iptables, run, run_waves, validate_inventory
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/iptables.md"
EXAMPLES = ROOT / "examples/articles/iptables"
SCRIPTS = (
    "iptables_hello", "iptables_install", "iptables_baseline", "iptables_services",
    "iptables_rate_limit", "iptables_nat", "iptables_ipv6", "iptables_snapshot",
    "iptables_rendered", "iptables_inspect", "iptables_cleanup",
)
NAMES = ("iptables_article_common", *SCRIPTS)
CONFIGURE = SCRIPTS[:7] + ("iptables_rendered", "iptables_snapshot")
MUTATING = tuple(name for name in SCRIPTS if name != "iptables_inspect")
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu and RedHat hosts, so repeated runs demonstrate convergence "
    "against persistent host state. The existing-container demonstration mentioned "
    "above belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); this article uses "
    "SSH for that part of the workflow."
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
def fleet(examples, monkeypatch, tmp_path):
    inventory = json.loads(re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1])
    validate_inventory(inventory)
    commands = []

    class FleetHost(SimulatedHost):
        def remove_tree(self, src):
            # The base seam removes only the exact path, not its descendants.
            paths = set(self.remote_files) | self.existing_files | set(self.file_stats)
            paths |= set(self.directory_stats) | set(self.link_stats) | set(self.links)
            for path in paths | {src}:
                if path == src or path.startswith(src.rstrip("/") + "/"):
                    super().remove_tree(path)
            for snapshots in (self.iptables_persistence, self.ip6tables_persistence):
                for path in tuple(snapshots):
                    if path == src or path.startswith(src.rstrip("/") + "/"):
                        del snapshots[path]

        def execute_command(self, cmd, **kwargs):
            # The base simulator permits missing chains and deletion of nonempty
            # chains. Enforce these kernel constraints for the tutorial workflow.
            if isinstance(cmd, (iptables.IptablesRuleCommand, iptables.IptablesChainCommand,
                                iptables.IptablesFlushCommand)):
                chains = self.iptables_chains if cmd.version == 4 else self.ip6tables_chains
                rules = self.iptables_rules if cmd.version == 4 else self.ip6tables_rules
                if isinstance(cmd, iptables.IptablesRuleCommand):
                    assert cmd.chain in chains.get(cmd.table, {})
                elif isinstance(cmd, iptables.IptablesChainCommand) and not cmd.present:
                    assert not any(rule.get("chain") == cmd.chain or rule.get("jump") == cmd.chain
                                   for rule in rules.get(cmd.table, []))
            commands.append((self.name, cmd))
            return super().execute_command(cmd, **kwargs)

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for host in hosts.values():
        host.iptables_chains = {
            "filter": {"INPUT": "ACCEPT", "OUTPUT": "ACCEPT", "FORWARD": "DROP", "FOREIGN": "-"},
            "nat": {"PREROUTING": "ACCEPT", "POSTROUTING": "ACCEPT"},
        }
        host.iptables_rules = {"filter": [{"chain": "INPUT", "jump": "FOREIGN"}], "nat": []}
        host.ip6tables_chains = {"filter": {"INPUT": "ACCEPT", "OUTPUT": "ACCEPT", "FORWARD": "DROP"}}
        host.ip6tables_rules = {"filter": []}
        host.iptables_version = {"version": "1.8.9", "backend": "nf_tables"}
        host.ip6tables_version = {"version": "1.8.9", "backend": "nf_tables"}
        host.sysctls["net.ipv4.ip_forward"] = 0
        host.shell_results[f"sudo {examples['iptables_rendered'].VALIDATE}"] = {
            "exit_status": 0, "stdout": "", "stderr": "",
        }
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
    monkeypatch.setattr(examples["iptables_inspect"], "Host", factory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    return SimpleNamespace(hosts=hosts, commands=commands, calls=calls,
                           inventory=inventory, path=path, common=common)


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


async def apply(examples, fleet, name, *args):
    return await invoke(examples, fleet, name, "--apply", *args)


async def configure(examples, fleet):
    for name in CONFIGURE:
        await apply(examples, fleet, name)


def section(text, heading):
    return text.split(heading, 1)[1].split("\n## ", 1)[0].strip()


def state(host):
    return copy.deepcopy((host.iptables_chains, host.iptables_rules, host.ip6tables_chains,
                          host.ip6tables_rules, host.remote_files, host.sysctls))


def rule_comments(host, chain, *, version=4):
    store = host.iptables_rules if version == 4 else host.ip6tables_rules
    return [dict(rule.get("extras", ())).get("--comment")
            for rule in store["filter"] if rule.get("chain") == chain]


def test_article_contract_references_and_navigation():
    text = ARTICLE.read_text()
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    assert text.startswith("# Managing iptables with Python\n")
    intro = text.split("\n\n")[1]
    assert all(term in intro for term in ("iptables", "Reemote", "iptables module"))
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert section(text, HEADING) == section(alpine, HEADING) + "\n\n" + BRIDGE
    assert text.index("## Inventory") < text.index("## Runnable examples")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[1].startswith("References\n\n### iptables background")
    assert re.search(r"^\s+- iptables: articles/iptables\.md$",
                     (ROOT / "mkdocs.yml").read_text(), re.MULTILINE)
    for url in ("https://www.baeldung.com/linux/iptables-intro",
                "https://www.redhat.com/en/blog/iptables",
                "https://opensource.com/article/18/9/linux-iptables-firewalld"):
        assert url in text
    for forbidden in ("oneuptime", "ansiblebyexample", "Nawaz Dhandala", "Luca Berton"):
        assert forbidden not in text
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if "://" not in target and not target.startswith("#"):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target


def test_every_python_fence_is_a_complete_tested_script():
    text = ARTICLE.read_text()
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == len(SCRIPTS) + 1
    documented = {block.splitlines()[0].removeprefix("# ").removesuffix(".py"): block
                  for block in blocks[1:]}
    assert set(documented) == set(SCRIPTS)
    assert {path.stem for path in EXAMPLES.glob("*.py")} == set(NAMES)
    for name, block in documented.items():
        source = (EXAMPLES / f"{name}.py").read_text().rstrip()
        assert block == f"# {name}.py\n{source}"
        assert ast.dump(ast.parse(block)) == ast.dump(ast.parse(source))
        assert f"[`{name}.py`]" in text


async def test_canonical_fence_preview_apply_and_printed_transcript(monkeypatch, capsys):
    tree = ast.parse(PYTHON_FENCE.findall(ARTICLE.read_text())[0])
    tree.body = [node for node in tree.body if not (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and ast.unparse(node.value.func) == "asyncio.run"
    )]
    module = types.ModuleType("iptables_canonical")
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
def test_help_from_another_directory(name, tmp_path):
    assert name not in sys.stdlib_module_names
    result = subprocess.run([sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout


@pytest.mark.parametrize("families", [(), ("Ubuntu",), ("RedHat", "Alpine"),
                                     ("Ubuntu", "Alpine", "RedHat")])
def test_inventory_selection(examples, tmp_path, families):
    entries = [{"host": family, "family": family, "connection": {"address": "192.0.2.1"}}
               for family in families]
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries))
    assert examples[NAMES[0]].load_inventory(path) == [
        entry for entry in entries if entry["family"] in ("Ubuntu", "RedHat")
    ]


def test_container_inventory_is_rejected(examples, tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([{"host": "lab", "family": "Ubuntu", "connection": {
        "connector": "docker", "identifier": "ubuntu:24.04", "docker_cmd": "podman",
    }}]))
    with pytest.raises(ValueError, match="persistent SSH"):
        examples[NAMES[0]].load_inventory(path)


@pytest.mark.parametrize("name", SCRIPTS)
async def test_empty_inventory_is_a_noop(examples, fleet, name):
    fleet.path.write_text("[]")
    assert await invoke(examples, fleet, name) is None
    assert not fleet.calls and not fleet.commands
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


@pytest.mark.parametrize("name", SCRIPTS)
async def test_preview_never_mutates(examples, fleet, name):
    before = {host.name: state(host) for host in fleet.hosts.values()}
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert all(dry for dry, _ in fleet.calls)
    for host in fleet.hosts.values():
        assert state(host) == before[host.name]
        assert f"sudo {examples['iptables_rendered'].VALIDATE}" not in host.ran_shells


@pytest.mark.parametrize("name", CONFIGURE)
async def test_two_applies_converge(examples, fleet, name):
    first = await apply(examples, fleet, name)
    assert any(entry.changed for entry in first.merged().log)
    fleet.commands.clear()
    second = await apply(examples, fleet, name)
    assert not any(entry.changed for entry in second.merged().log)
    assert not fleet.commands


async def test_full_workflow_order_safety_and_cleanup(examples, fleet):
    before = {host.name: state(host) for host in fleet.hosts.values()}
    await configure(examples, fleet)
    common = fleet.common
    for host in fleet.hosts.values():
        assert rule_comments(host, common.INPUT_CHAIN) == [
            "rma:loopback", "rma:established", "rma:invalid", "rma:ping", "rma:ssh", "rma:web:80", "rma:web:443",
            "rma:postgres:192.0.2.10", "rma:postgres:192.0.2.11", "rma:postgres:192.0.2.12",
            "rma:postgres:drop", "rma:metrics", "rma:input-drop",
        ]
        assert rule_comments(host, common.RATE_CHAIN) == [
            "rma:ssh-exception", "rma:rate-established", "rma:ssh-limit", "rma:ssh-log", "rma:ssh-excess",
        ]
        assert len(rule_comments(host, common.IPV6_CHAIN, version=6)) == 13
        assert host.iptables_rules["filter"][0] == {"chain": "INPUT", "jump": "FOREIGN"}
        assert host.sysctls["net.ipv4.ip_forward"] == 0
        assert {r["jump"] for r in host.iptables_rules["nat"]} == {"DNAT", "REDIRECT", "MASQUERADE", "SNAT"}
    assert all(not isinstance(cmd, (iptables.IptablesPolicyCommand, iptables.IptablesRestoreCommand))
               for _, cmd in fleet.commands)
    assert all(cmd.chain.startswith("RMA_") for _, cmd in fleet.commands
               if isinstance(cmd, iptables.IptablesRuleCommand))
    await invoke(examples, fleet, "iptables_inspect", "--check-saved")
    fleet.commands.clear()
    await configure(examples, fleet)
    assert not fleet.commands
    await apply(examples, fleet, "iptables_cleanup")
    fleet.commands.clear()
    await apply(examples, fleet, "iptables_cleanup")
    assert not fleet.commands
    for host in fleet.hosts.values():
        assert state(host) == before[host.name]
    with pytest.raises(SystemExit, match="missing or drifted"):
        await invoke(examples, fleet, "iptables_inspect", "--check-saved")


async def test_rules_converge_against_independent_save_format_fixtures(examples, fleet):
    # Hand-authored save-format definitions, not the simulator's command echo.
    # In particular, protocol-only matches need not print a protocol extension.
    filter4 = """
-A RMA_INPUT -i lo -m comment --comment rma:loopback -j ACCEPT
-A RMA_INPUT -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment rma:established -j ACCEPT
-A RMA_INPUT -m conntrack --ctstate INVALID -m comment --comment rma:invalid -j DROP
-A RMA_INPUT -p icmp -m icmp --icmp-type 8 -m comment --comment rma:ping -j ACCEPT
-A RMA_INPUT -s 192.0.2.0/24 -p tcp -m tcp --dport 22 -m comment --comment rma:ssh -j ACCEPT
-A RMA_INPUT -p tcp -m tcp --dport 80 -m comment --comment rma:web:80 -j ACCEPT
-A RMA_INPUT -p tcp -m tcp --dport 443 -m comment --comment rma:web:443 -j ACCEPT
-A RMA_INPUT -s 192.0.2.10/32 -p tcp -m tcp --dport 5432 -m comment --comment rma:postgres:192.0.2.10 -j ACCEPT
-A RMA_INPUT -s 192.0.2.11/32 -p tcp -m tcp --dport 5432 -m comment --comment rma:postgres:192.0.2.11 -j ACCEPT
-A RMA_INPUT -s 192.0.2.12/32 -p tcp -m tcp --dport 5432 -m comment --comment rma:postgres:192.0.2.12 -j ACCEPT
-A RMA_INPUT -p tcp -m tcp --dport 5432 -m comment --comment rma:postgres:drop -j DROP
-A RMA_INPUT -s 198.51.100.5/32 -p tcp -m tcp --dport 9100 -m comment --comment rma:metrics -j ACCEPT
-A RMA_INPUT -m comment --comment rma:input-drop -j DROP
-A RMA_RATE -s 192.0.2.50/32 -p tcp -m tcp --dport 22 -m comment --comment rma:ssh-exception -j ACCEPT
-A RMA_RATE -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment rma:rate-established -j ACCEPT
-A RMA_RATE -p tcp -m tcp --dport 22 -m conntrack --ctstate NEW -m limit --limit 3/min --limit-burst 3 -m comment --comment rma:ssh-limit -j ACCEPT
-A RMA_RATE -p tcp -m tcp --dport 22 -m conntrack --ctstate NEW -m limit --limit 6/min --limit-burst 10 -m comment --comment rma:ssh-log -j LOG --log-prefix "RMA SSH: " --log-level 6
-A RMA_RATE -p tcp -m tcp --dport 22 -m conntrack --ctstate NEW -m comment --comment rma:ssh-excess -j DROP
-A RMA_FORWARD -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment rma:fwd-return -j ACCEPT
-A RMA_FORWARD -d 192.0.2.10/32 -p tcp -m tcp --dport 8080 -m conntrack --ctstate NEW -m comment --comment rma:fwd-http -j ACCEPT
"""
    nat4 = """
-A RMA_PREROUTING -d 203.0.113.10/32 -p tcp -m tcp --dport 80 -m comment --comment rma:dnat -j DNAT --to-destination 192.0.2.10:8080
-A RMA_PREROUTING -p tcp -m tcp --dport 18080 -m comment --comment rma:redirect -j REDIRECT --to-ports 8080
-A RMA_POSTROUTING -s 192.0.2.0/24 -o rma-wan0 -m comment --comment rma:masquerade -j MASQUERADE
-A RMA_POSTROUTING -s 198.51.100.0/24 -o rma-wan1 -m comment --comment rma:snat -j SNAT --to-source 203.0.113.20
"""
    filter6 = """
-A RMA_INPUT6 -i lo -m comment --comment rma:v6-loopback -j ACCEPT
-A RMA_INPUT6 -m conntrack --ctstate RELATED,ESTABLISHED -m comment --comment rma:v6-established -j ACCEPT
-A RMA_INPUT6 -s 2001:db8:1::/64 -p tcp -m tcp --dport 22 -m comment --comment rma:v6-ssh -j ACCEPT
"""
    for kind, number in (
        ("destination-unreachable", 1), ("packet-too-big", 2), ("time-exceeded", 3),
        ("parameter-problem", 4), ("echo-request", 128), ("echo-reply", 129),
        ("router-solicitation", 133), ("router-advertisement", 134),
        ("neighbour-solicitation", 135), ("neighbour-advertisement", 136),
    ):
        filter6 += (f"-A RMA_INPUT6 -p ipv6-icmp -m icmp6 --icmpv6-type {number} "
                    f"-m comment --comment rma:v6:{kind} -j ACCEPT\n")
    for host in fleet.hosts.values():
        for version, table, chain in fleet.common.CHAINS:
            chains = host.iptables_chains if version == 4 else host.ip6tables_chains
            chains[table][chain] = "-"
        host.iptables_rules["filter"].extend(iptables.IptablesRules.parse(filter4.splitlines()))
        host.iptables_rules["nat"] = iptables.IptablesRules.parse(nat4.splitlines())
        host.ip6tables_rules["filter"] = iptables.Ip6tablesRules.parse(filter6.splitlines())
    before = {host.name: state(host) for host in fleet.hosts.values()}
    for name in SCRIPTS[2:7]:
        await apply(examples, fleet, name)
    assert not fleet.commands
    assert all(state(host) == before[host.name] for host in fleet.hosts.values())


async def test_existing_old_rule_is_removed_but_foreign_rule_survives(examples, fleet):
    for host in fleet.hosts.values():
        host.iptables_chains["filter"][fleet.common.INPUT_CHAIN] = "-"
        host.iptables_rules["filter"].extend(iptables.IptablesRules.parse([
            '-A RMA_INPUT -p tcp -m tcp --dport 8080 -m comment --comment rma:old-app -j ACCEPT',
        ]))
    await apply(examples, fleet, "iptables_services")
    removed = [cmd for _, cmd in fleet.commands if isinstance(cmd, iptables.IptablesRuleCommand)
               and cmd.action == "-D"]
    assert len(removed) == len(fleet.hosts)
    for host in fleet.hosts.values():
        assert "rma:old-app" not in rule_comments(host, fleet.common.INPUT_CHAIN)
        assert host.iptables_rules["filter"][0] == {"chain": "INPUT", "jump": "FOREIGN"}


@pytest.mark.parametrize("flag", ["-j", "-g", "--goto"])
@pytest.mark.parametrize("version,table,chain", [(4, "filter", "RMA_INPUT"), (4, "nat", "RMA_PREROUTING"),
                                                (6, "filter", "RMA_INPUT6")])
async def test_referenced_chains_are_rejected_before_deploy(examples, fleet, flag, version, table, chain):
    host = next(iter(fleet.hosts.values()))
    store = host.iptables_rules if version == 4 else host.ip6tables_rules
    store[table].extend(iptables.IptablesRules.parse([f"-A INPUT {flag} {chain}"]))
    with pytest.raises(RuntimeError, match="lab chains are referenced"):
        await apply(examples, fleet, "iptables_cleanup")
    assert not fleet.calls and not fleet.commands
    for item in fleet.hosts.values():
        item.aclose.assert_awaited()


async def test_nat_forwarding_is_explicit_and_runtime_only(examples, fleet):
    await apply(examples, fleet, "iptables_nat", "--enable-forwarding")
    for host in fleet.hosts.values():
        assert host.sysctls["net.ipv4.ip_forward"] == 1
        assert not any("sysctl" in path for path in host.remote_files)
    fleet.commands.clear()
    await apply(examples, fleet, "iptables_nat", "--enable-forwarding")
    assert not fleet.commands


@pytest.mark.parametrize("args", [("--activate",), ("--activate", "--apply"),
                                  ("--activate", "--apply", "--ssh-source", "192.0.2.0/24")])
async def test_activation_requires_explicit_authorization(examples, fleet, args):
    with pytest.raises(SystemExit) as error:
        await invoke(examples, fleet, "iptables_rendered", *args)
    assert error.value.code == 2
    assert not fleet.calls and not fleet.commands
    for host in fleet.hosts.values():
        host.aclose.assert_not_awaited()


async def test_rendered_activation_replaces_only_filter_after_validation(examples, fleet):
    await apply(examples, fleet, "iptables_nat")
    nat = {host.name: copy.deepcopy(host.iptables_rules["nat"]) for host in fleet.hosts.values()}
    await apply(examples, fleet, "iptables_rendered", "--activate", "--ssh-source", "192.0.2.0/24",
                "--ssh-port", "2222", "--confirm-firewall-replacement")
    for host in fleet.hosts.values():
        assert host.iptables_chains["filter"] == {"INPUT": "DROP", "FORWARD": "DROP", "OUTPUT": "ACCEPT"}
        assert host.iptables_rules["nat"] == nat[host.name]
        assert host.ip6tables_chains["filter"]["INPUT"] == "ACCEPT"
        assert b"--dport 2222" in host.remote_files[fleet.common.CANDIDATE]
        assert f"sudo {examples['iptables_rendered'].VALIDATE}" in host.ran_shells
    restores = [cmd for _, cmd in fleet.commands if isinstance(cmd, iptables.IptablesRestoreCommand)]
    assert len(restores) == len(fleet.hosts)
    assert all(cmd.version == 4 and not cmd.noflush and cmd.wait == 5 for cmd in restores)


async def test_failed_validation_blocks_restoration(examples, fleet):
    for host in fleet.hosts.values():
        host.shell_results[f"sudo {examples['iptables_rendered'].VALIDATE}"] = {
            "exit_status": 2, "stdout": "", "stderr": "invalid rule",
        }
    with pytest.raises(RuntimeError, match="candidate validation failed"):
        await apply(examples, fleet, "iptables_rendered", "--activate", "--ssh-source", "192.0.2.0/24",
                    "--confirm-firewall-replacement")
    assert not any(isinstance(cmd, iptables.IptablesRestoreCommand) for _, cmd in fleet.commands)
    for host in fleet.hosts.values():
        assert host.iptables_chains["filter"]["INPUT"] == "ACCEPT"
        host.aclose.assert_awaited()


@pytest.mark.parametrize("source", ["not-a-network", "192.0.2.1/24", "2001:db8::/64", "192.0.2.0/24; id"])
def test_renderer_rejects_invalid_network_input(examples, source):
    with pytest.raises(ValueError):
        examples["iptables_rendered"].render_rules(source)


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_renderer_rejects_invalid_port(examples, port):
    with pytest.raises(ValueError, match="SSH port"):
        examples["iptables_rendered"].render_rules(ssh_port=port)


async def test_snapshot_drift_is_observable(examples, fleet):
    with pytest.raises(SystemExit):
        await invoke(examples, fleet, "iptables_inspect", "--check-saved")
    await apply(examples, fleet, "iptables_snapshot")
    await invoke(examples, fleet, "iptables_inspect", "--check-saved")
    await apply(examples, fleet, "iptables_baseline")
    with pytest.raises(SystemExit):
        await invoke(examples, fleet, "iptables_inspect", "--check-saved")
    await apply(examples, fleet, "iptables_snapshot")
    await invoke(examples, fleet, "iptables_inspect", "--check-saved")


async def test_inspection_closes_connections_on_read_error(examples, fleet, monkeypatch):
    inspector = examples["iptables_inspect"]
    monkeypatch.setattr(inspector, "gather_fact", AsyncMock(side_effect=RuntimeError("read failed")))
    with pytest.raises(RuntimeError, match="read failed"):
        await invoke(examples, fleet, "iptables_inspect")
    for host in fleet.hosts.values():
        host.aclose.assert_awaited_once()


@pytest.mark.parametrize("name", MUTATING)
@pytest.mark.parametrize("family", ["Alpine"])
async def test_deploys_guard_every_operation_on_other_families(examples, name, family):
    module = examples[name]
    deploy = module.build_deploy() if hasattr(module, "build_deploy") else module.deploy
    inventory = [{"host": "other", "family": family, "connection": {"address": "192.0.2.1"}}]
    host = SimulatedHost.from_inventory(inventory[0])
    before = state(host)
    report, _ = await run_waves(inventory, deploy, host_factory=lambda _: host)
    assert not any(entry.changed for entry in report.merged().log)
    assert state(host) == before
    assert not host.ran_shells


def test_documented_workflow_covers_every_script():
    text = ARTICLE.read_text()
    names = re.findall(r"uv run python examples/articles/iptables/(\w+)\.py", text)
    assert set(names) == set(SCRIPTS)
    workflow = re.search(r"<!-- initial-workflow -->\n```bash\n(.*?)\n```", text, re.DOTALL)[1]
    commands = [shlex.split(line) for line in workflow.splitlines()]
    assert [Path(command[3]).stem for command in commands] == [*CONFIGURE, "iptables_inspect"]
    assert all(command[4:] == ["--apply"] for command in commands[:-1])
    assert commands[-1][4:] == ["--check-saved"]


def test_validation_wraps_root_owned_redirect(examples):
    command = examples["iptables_rendered"].VALIDATE
    assert shlex.split(command) == ["sh", "-c", f"iptables-restore --test < {examples[NAMES[0]].CANDIDATE}"]
