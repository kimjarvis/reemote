# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and fence in the nftables article.

The scripts are imported from ``examples/articles/nftables`` and exercised against
``SimulatedHost``; the canonical container fence is executed straight from the
article. No SSH connection, ``nft`` binary or firewall change is involved.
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
    CommandError,
    Host,
    OperationRequest,
    files,
    nftables,
    run,
    validate_inventory,
)
from reemote.modules.apt.apt import AptInstallCommand
from reemote.modules.dnf.dnf import DnfInstallCommand
from reemote.modules.files.files import (
    FileCommand,
    InstallCommand,
    InstallSpoolCommand,
    InstallValidateCommand,
)
from reemote.modules.nftables.nftables import (
    NftablesChainCommand,
    NftablesElementsCommand,
    NftablesRuleCommand,
    NftablesRulesetCommand,
    NftablesSetCommand,
    NftablesTableCommand,
)
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/nftables.md"
EXAMPLES = ROOT / "examples/articles/nftables"
NAMES = (
    "nftables_article_common",
    "nftables_hello",
    "nftables_baseline",
    "nftables_ports",
    "nftables_sets",
    "nftables_logging",
    "nftables_ruleset",
    "nftables_inspect",
    "nftables_cleanup",
)
SCRIPT_NAMES = NAMES[1:]
DEPLOY_NAMES = ("nftables_hello", "nftables_baseline", "nftables_ports", "nftables_sets")
CONVERGED_NAMES = (*DEPLOY_NAMES, "nftables_logging")
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the examples below reuse the same "
    "two firewall hosts, so repeated runs demonstrate convergence against "
    "persistent host state."
)
NFT_COMMANDS = (
    NftablesTableCommand,
    NftablesChainCommand,
    NftablesSetCommand,
    NftablesElementsCommand,
    NftablesRuleCommand,
    NftablesRulesetCommand,
)
MUTATING_COMMANDS = (
    *NFT_COMMANDS,
    InstallCommand,
    InstallSpoolCommand,
    InstallValidateCommand,
    FileCommand,
)
OWNED_RULE = re.compile(
    r"^  (?:inet|ip|ip6) \S+ \S+ handle \d+ \[reemote:\S+\] \S.*$"
)
# What ``nft -f /etc/nftables/reemote-lab.nft`` loads on a real host: the family, the
# table, the base chain and the binding the article's document declares for each.
DOCUMENT_OBJECTS = (
    ("inet", "reemote_atomic", "input", "filter", "input", 0, "accept"),
    ("ip", "reemote_nat", "postrouting", "nat", "postrouting", 100, "accept"),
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
            result = super().execute_command(cmd, **kwargs)
            emulate_ruleset_load(self, cmd)
            return result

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
    monkeypatch.setattr(examples["nftables_inspect"], "Host", factory)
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


def sent(fleet, kinds=MUTATING_COMMANDS) -> list:
    return [cmd for _name, cmd in fleet.commands if isinstance(cmd, kinds)]


def changed_entries(report) -> list:
    return [entry for entry in report.log if entry.changed]


def last_report(fleet):
    """The report of the most recent apply run, which is always the last one.

    ``execute`` provisions first, previews second and applies last, and the article's
    scripts return nothing, so the run driver's log is where the report is recorded.
    """
    dry, result = fleet.calls[-1]
    assert not dry
    return result[1]


def entries_by_name(report) -> dict:
    return {entry.name: entry for entry in report.log}


def seed_foreign_state(host: SimulatedHost) -> None:
    """Give the simulated host the objects this article must never touch."""
    host.nftables_ruleset["tables"][("inet", "firewalld")] = {
        "family": "inet",
        "name": "firewalld",
        "handle": 7,
    }
    host.nftables_ruleset["chains"][("inet", "firewalld", "input")] = {
        "family": "inet",
        "table": "firewalld",
        "name": "input",
        "handle": 8,
        "type": "filter",
        "hook": "input",
        "priority": 0,
        "policy": "drop",
    }
    host.nftables_ruleset["rules"].append(
        {
            "family": "inet",
            "table": "firewalld",
            "chain": "input",
            "handle": 70,
            "comment": "someone-else",
            "expr": [{"comment": "someone-else"}],
            "_requested": 'ip protocol icmp accept comment "someone-else"',
        }
    )


def seed_lookalike_rule(host: SimulatedHost) -> None:
    """Add an unmanaged rule inside the managed chain, with text this article writes."""
    host.nftables_ruleset["rules"].append(
        {
            "family": "inet",
            "table": "reemote_lab",
            "chain": "input",
            "handle": 71,
            "comment": "someone-else",
            "expr": [{"comment": "someone-else"}],
            "_requested": 'iifname "lo" accept comment "someone-else"',
        }
    )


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


def test_title_intro_and_verbatim_canonical_section():
    text = ARTICLE.read_text(encoding="utf-8")
    alpine = (ROOT / "docs/articles/alpine.md").read_text(encoding="utf-8")
    canonical = section(alpine, HEADING).strip()

    assert text.startswith("# Firewall handling using nftables in Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "nftables is the packet-filtering framework" in intro
    assert "Reemote is a pure-Python configuration-management library" in intro
    assert "[nftables module](https://github.com/kimjarvis/reemote/blob/main/docs/modules/nftables.md)" in intro
    assert section(text, HEADING).strip() == f"{canonical}\n\n{BRIDGE}"
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    for earlier, later in (
        ("## How nftables filters traffic", "## The Reemote nftables module"),
        ("## The Reemote nftables module", "## From per-host recipes to a deploy"),
        ("## From per-host recipes", "## Inventory for the firewall hosts"),
        ("## Inventory for the firewall hosts", "## Runnable examples for the"),
        ("## Runnable examples for the", "## Run the canonical pair on a real host"),
        ("## Take the firewall back down", "## Test the examples, then check"),
        ("## Test the examples, then check", "## Implementation summary"),
    ):
        assert text.index(earlier) < text.index(later)
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    assert "- nftables: articles/nftables.md" in ROOT.joinpath("mkdocs.yml").read_text()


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
    module = types.ModuleType("nftables_canonical")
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
    assert f"examples/articles/nftables/{name}.py" in text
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


def test_inventory_selection_supports_both_families(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert [entry["host"] for entry in inventory] == ["ubuntu24", "web1"]
    assert [entry["family"] for entry in inventory] == ["Ubuntu", "RedHat"]
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    common = examples[NAMES[0]]
    path = tmp_path / "inventory.json"
    alpine = {"host": "abox", "family": "Alpine", "connection": {}}
    path.write_text(json.dumps([*inventory, alpine]))
    assert common.load_inventory(path) == inventory
    # A container is not a firewall host: the examples would fail on its kernel.
    docker = {"host": "dbox", "family": "Ubuntu", "connection": {"connector": "docker"}}
    path.write_text(json.dumps([*inventory, docker]))
    with pytest.raises(ValueError):
        common.load_inventory(path)
    assert all(common.is_nftables_host(Host(name="h", family=family)) for family in
               ("Ubuntu", "RedHat"))
    assert not common.is_nftables_host(Host(name="h", family="Alpine"))
    assert common.owned("loopback") == "reemote:loopback"
    assert common.NFTABLES_PACKAGES == ("nftables",)


async def test_an_inventory_without_a_firewall_host_is_a_noop(examples, tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([{"host": "abox", "family": "Alpine", "connection": {}}]))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        report = await examples["nftables_baseline"].main(["--inventory", str(path)])
    assert report is None
    assert "No nftables hosts in the inventory" in buffer.getvalue()


async def test_provisioning_installs_nft_before_the_first_read(examples, fleet):
    out = await transcript(examples, fleet, "nftables_hello")
    assert out == (
        "== Preview ==\n"
        "ubuntu24: Write a greeting         [changed: content /tmp/reemote-hello.txt "
        "is absent, will install]\n"
        "ubuntu24: Record the host name     [changed: content /tmp/reemote-host.txt "
        "is absent, will install]\n"
        "web1: Write a greeting         [changed: content /tmp/reemote-hello.txt "
        "is absent, will install]\n"
        "web1: Record the host name     [changed: content /tmp/reemote-host.txt "
        "is absent, will install]\n"
        "Preview only; pass --apply to change the hosts."
    )
    # Provisioning applies even in preview, because the fact read needs ``nft``.
    assert [(name, type(cmd).__name__) for name, cmd in fleet.commands] == [
        ("ubuntu24", "AptInstallCommand"),
        ("web1", "DnfInstallCommand"),
    ]
    assert isinstance(fleet.commands[0][1], AptInstallCommand)
    assert isinstance(fleet.commands[1][1], DnfInstallCommand)
    assert not sent(fleet, NFT_COMMANDS)
    fleet.commands.clear()
    await transcript(examples, fleet, "nftables_hello")
    assert not fleet.commands


def test_baseline_requests_the_container_then_the_four_rules(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    requests = list(examples["nftables_baseline"].deploy(host))
    assert all(isinstance(request, OperationRequest) for request in requests)
    assert [request.func for request in requests[:2]] == [
        nftables.table,
        nftables.chain,
    ]
    assert all(request.func is nftables.rule for request in requests[2:])
    for request in requests:
        assert request.sudo.elevates()
        assert request.when == (examples[NAMES[0]].is_nftables_host,)
    chain = requests[1].kwargs
    assert (chain["chain_name"], chain["hook"], chain["priority"], chain["policy"]) == (
        "input",
        "input",
        "filter",
        "accept",
    )
    comments = [request.kwargs["comment"] for request in requests[2:]]
    assert comments == [
        "reemote:loopback",
        "reemote:returning",
        "reemote:invalid",
        "reemote:icmp",
    ]
    assert all("position" not in request.kwargs for request in requests[2:])


def test_ports_orders_the_chain_and_retires_one_rule(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    requests = list(examples["nftables_ports"].deploy(host))
    assert [request.name for request in requests] == [
        "Create the lab table",
        "Create the services chain",
        "Route new connections to the service chain",
        "Allow ssh",
        "Allow http",
        "Allow https",
        "Block docnet before the allows",
        "Retire telnet",
    ]
    positions = {
        request.name: request.kwargs.get("position", "append") for request in requests
    }
    assert positions["Route new connections to the service chain"] == "insert"
    assert positions["Block docnet before the allows"] == "insert"
    retired = requests[-1].kwargs
    assert retired["present"] is False
    assert retired["comment"] == "reemote:allow-telnet"
    services = [request for request in requests if request.kwargs.get("chain") == "services"]
    assert [request.kwargs["comment"] for request in services] == [
        "reemote:allow-ssh",
        "reemote:allow-http",
        "reemote:allow-https",
        "reemote:block-docnet",
        "reemote:allow-telnet",
    ]


def test_sets_split_the_definition_from_the_membership(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    requests = list(examples["nftables_sets"].deploy(host))
    assert [request.func for request in requests] == [
        nftables.table,
        nftables.chain,
        nftables.set,
        nftables.set_elements,
        nftables.rule,
    ]
    definition = requests[2].kwargs
    assert (definition["set_name"], definition["set_type"], definition["flags"]) == (
        "docnets",
        "ipv4_addr",
        ("interval",),
    )
    membership = requests[3].kwargs
    assert membership["elements"] == ("192.0.2.0/24", "198.51.100.0/24")
    assert membership["exclusive"] is True
    assert requests[4].kwargs["rule"] == "ip saddr @docnets counter drop"


def test_logging_states_the_limit_before_the_log(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    requests = list(examples["nftables_logging"].deploy(host))
    assert [request.name for request in requests] == [
        "Create the lab table",
        "Bind the input chain",
        "Create the log chain",
        "Rate-limit the log line",
        "Drop what the log chain saw",
        "Reach the log chain from input",
    ]
    limit = requests[3].kwargs
    assert limit["rule"].startswith("limit rate 5/minute burst 10 packets log")
    assert limit["rule"].endswith("counter")
    assert limit["position"] == "insert"
    assert limit["comment"] == "reemote:log-limit"
    assert requests[4].kwargs["rule"] == "counter drop"
    assert requests[5].kwargs["rule"] == 'iifname "lab0" jump log_drop'


def test_ruleset_document_is_reloadable_and_never_flushes(examples, fleet):
    document = examples["nftables_ruleset"].render_ruleset()
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert document.rstrip("\n") == fences[10]
    lowered = document.lower()
    assert "flush ruleset" not in lowered
    assert document.count("destroy table") == 2
    assert "table inet reemote_atomic {" in document
    assert "table ip reemote_nat {" in document
    for line in document.splitlines():
        if "comment" in line and not line.lstrip().startswith("#"):
            assert line.rstrip().endswith('"'), line
    requests = list(examples["nftables_ruleset"].deploy(fleet.hosts["ubuntu24"]))
    assert len(requests) == 1
    assert requests[0].kwargs["dest"] == fleet.common.RULESET_PATH
    assert requests[0].kwargs["validate"] == "nft -c -f {spool}"
    assert requests[0].kwargs["content"] == document


def test_ruleset_reload_only_visits_the_notified_hosts(examples, fleet):
    module = examples["nftables_ruleset"]
    notified = frozenset({"ubuntu24"})
    assert [
        request.name
        for host in fleet.hosts.values()
        for request in module.reload(host, notified)
    ] == ["Load the managed ruleset"]
    assert list(module.reload(fleet.hosts["web1"], notified)) == []


def test_cleanup_removes_every_managed_table_and_the_document(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    requests = list(examples["nftables_cleanup"].deploy(host))
    assert [request.func for request in requests] == [
        nftables.table,
        nftables.table,
        nftables.table,
        files.file,
    ]
    assert [request.kwargs.get("table_name") for request in requests[:3]] == [
        fleet.common.LAB_TABLE,
        fleet.common.ATOMIC_TABLE,
        fleet.common.NAT_TABLE,
    ]
    assert [request.kwargs.get("family") for request in requests[:3]] == [
        "inet",
        "inet",
        "ip",
    ]
    assert all(request.kwargs["present"] is False for request in requests)
    assert requests[3].kwargs["path"] == fleet.common.RULESET_PATH


def emulate_ruleset_load(host: SimulatedHost, cmd) -> None:
    """Stand in for the one command the simulator cannot interpret.

    ``apply_nftables_ruleset`` only honours ``flush``, because the simulator does not
    parse nft syntax. Seeding the tables and base chains the article's document
    declares is what lets ``--check`` and the teardown be replayed offline at all.
    """
    if not isinstance(cmd, NftablesRulesetCommand) or cmd.validate:
        return
    for family, table, chain, kind, hook, priority, policy in DOCUMENT_OBJECTS:
        host.nftables_ruleset["tables"].setdefault(
            (family, table), {"family": family, "name": table, "handle": 1}
        )
        host.nftables_ruleset["chains"].setdefault(
            (family, table, chain),
            {
                "family": family,
                "table": table,
                "name": chain,
                "handle": 2,
                "type": kind,
                "hook": hook,
                "priority": priority,
                "prio": priority,
                "policy": policy,
            },
        )


async def test_baseline_writes_then_converges(examples, fleet):
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    tables = sent(fleet, (NftablesTableCommand,))
    assert len(tables) == 2 and all(cmd.present for cmd in tables)
    assert len(sent(fleet, (NftablesChainCommand,))) == 2
    rules = sent(fleet, (NftablesRuleCommand,))
    assert len(rules) == 8
    assert {rule.comment for rule in rules} == {
        "reemote:loopback",
        "reemote:returning",
        "reemote:invalid",
        "reemote:icmp",
    }
    assert all(rule.action == "add" for rule in rules)
    assert all(rule.family == "inet" and rule.table == "reemote_lab" for rule in rules)
    host = fleet.hosts["ubuntu24"]
    assert ("inet", "reemote_lab", "input") in host.nftables_ruleset["chains"]
    fleet.commands.clear()
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    assert not fleet.commands
    assert not changed_entries(last_report(fleet))


@pytest.mark.parametrize(
    "name", ("nftables_ports", "nftables_sets", "nftables_logging")
)
async def test_each_layer_converges_on_the_second_pass(examples, fleet, name):
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    await invoke(examples, fleet, name, "--apply")
    assert sent(fleet, (NftablesRuleCommand,))
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not changed_entries(last_report(fleet))


async def test_a_rewritten_log_rule_still_reads_as_unchanged(examples, fleet):
    """The nft read-back of a limited log rule must not thrash.

    nft fills a burst in and drops its own log defaults, so the stored rule is
    replaced with the expression list ``nft -j`` really prints and the deploy has
    to agree that nothing changed.
    """
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    await invoke(examples, fleet, "nftables_logging", "--apply")
    for host in fleet.hosts.values():
        stored = host.nftables_ruleset["rules"]
        stored[:] = [
            rule
            for rule in stored
            if rule["expr"] != [{"comment": "reemote:log-limit"}]
        ] + [
            {
                "family": "inet",
                "table": "reemote_lab",
                "chain": "log_drop",
                "handle": 900,
                "comment": "reemote:log-limit",
                "expr": [
                    {"limit": {"rate": 5, "burst": 10, "per": "minute"}},
                    {"log": {"prefix": "reemote-lab: "}},
                    {"counter": {"packets": 0, "bytes": 0}},
                ],
            }
        ]
    fleet.commands.clear()
    await invoke(examples, fleet, "nftables_logging", "--apply")
    assert not sent(fleet, (NftablesRuleCommand,))
    assert not changed_entries(last_report(fleet))


async def test_an_edited_rule_is_replaced_in_place(examples, fleet):
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    # Drift the rule the way an operator would: same comment, different verdict.
    drifted = 0
    for host in fleet.hosts.values():
        for rule in host.nftables_ruleset["rules"]:
            if rule["expr"] == [{"comment": "reemote:icmp"}]:
                rule["_requested"] = 'ip protocol icmp drop comment "reemote:icmp"'
                drifted += 1
    assert drifted == 2
    fleet.commands.clear()
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    changed = changed_entries(last_report(fleet))
    assert [entry.name for entry in changed] == ["Baseline icmp"] * 2
    replacements = sent(fleet, (NftablesRuleCommand,))
    assert len(replacements) == 2
    assert {rule.action for rule in replacements} == {"replace"}
    assert all(
        rule.rule == 'ip protocol icmp accept comment "reemote:icmp"'
        for rule in replacements
    )


async def test_the_layers_stack_in_one_shared_table(examples, fleet):
    for name in ("nftables_baseline", "nftables_ports", "nftables_sets", "nftables_logging"):
        await invoke(examples, fleet, name, "--apply")
    host = fleet.hosts["ubuntu24"]
    assert sorted(key[2] for key in host.nftables_ruleset["chains"]) == [
        "input",
        "log_drop",
        "services",
    ]
    assert ("inet", "reemote_lab", "docnets") in host.nftables_ruleset["sets"]
    record = host.nftables_ruleset["sets"][("inet", "reemote_lab", "docnets")]
    assert record["elements"] == ["192.0.2.0/24", "198.51.100.0/24"]
    comments = {rule["expr"][0]["comment"] for rule in host.nftables_ruleset["rules"]}
    assert {
        "reemote:loopback",
        "reemote:services",
        "reemote:allow-https",
        "reemote:docnets",
        "reemote:log-drop",
    } <= comments


async def test_rotating_the_set_changes_only_membership(examples, fleet):
    module = examples["nftables_sets"]
    await invoke(examples, fleet, "nftables_sets", "--apply")
    fleet.commands.clear()
    with_patched = ("192.0.2.0/24", "203.0.113.0/24")
    module.WANTED = with_patched
    try:
        await invoke(examples, fleet, "nftables_sets", "--apply")
    finally:
        module.WANTED = ("192.0.2.0/24", "198.51.100.0/24")
    sets = sent(fleet, (NftablesSetCommand,))
    rules = sent(fleet, (NftablesRuleCommand,))
    assert not sets and not rules
    elements = sent(fleet, (NftablesElementsCommand,))
    assert len(elements) == 2
    assert sorted(elements[0].add) == ["203.0.113.0/24"]
    assert sorted(elements[0].delete) == ["198.51.100.0/24"]
    host = fleet.hosts["ubuntu24"]
    assert host.nftables_ruleset["sets"][("inet", "reemote_lab", "docnets")][
        "elements"
    ] == ["192.0.2.0/24", "203.0.113.0/24"]


async def test_ruleset_installs_once_and_then_loads_nothing(examples, fleet):
    await invoke(examples, fleet, "nftables_ruleset", "--apply")
    loads = sent(fleet, (NftablesRulesetCommand,))
    # Two hosts, and each load is preceded by its own ``nft -c`` validation pass.
    assert [cmd.src for cmd in loads] == [fleet.common.RULESET_PATH] * 4
    assert [(cmd.validate, cmd.flush) for cmd in loads] == [
        (True, False),
        (False, False),
    ] * 2
    installs = sent(fleet, (InstallCommand,))
    assert len(installs) == 2
    validations = sent(fleet, (InstallValidateCommand,))
    assert {cmd.validate for cmd in validations} == {"nft -c -f {spool}"}
    assert {cmd.dest for cmd in validations} == {fleet.common.RULESET_PATH}
    for host in fleet.hosts.values():
        assert host.remote_files[fleet.common.RULESET_PATH] == (
            examples["nftables_ruleset"].render_ruleset().encode()
        )
    fleet.commands.clear()
    out = await transcript(examples, fleet, "nftables_ruleset", "--apply")
    assert not fleet.commands
    assert out.endswith("Ruleset document unchanged; nothing to load.")


async def test_a_rejected_document_leaves_the_installed_one(examples, fleet):
    module = examples["nftables_ruleset"]
    await invoke(examples, fleet, "nftables_ruleset", "--apply")
    spool = next(
        cmd.spool for _name, cmd in fleet.commands if isinstance(cmd, InstallValidateCommand)
    )
    installed = {
        name: dict(host.remote_files) for name, host in fleet.hosts.items()
    }
    for host in fleet.hosts.values():
        host.fail_validate.add(spool)
    module.SERVICES = (22, 80, 443, 8080)
    try:
        with pytest.raises(CommandError):
            await invoke(examples, fleet, "nftables_ruleset", "--apply")
    finally:
        module.SERVICES = (22, 80, 443)
    for name, host in fleet.hosts.items():
        assert host.remote_files[fleet.common.RULESET_PATH] == installed[name][
            fleet.common.RULESET_PATH
        ]
        assert b"8080" not in host.remote_files[fleet.common.RULESET_PATH]


async def test_inspection_is_read_only_and_reports_the_fleet(examples, fleet):
    rows = await invoke(examples, fleet, "nftables_inspect")
    assert sorted(rows) == ["ubuntu24", "web1"]
    assert not sent(fleet)
    row = rows["ubuntu24"]
    assert not row["tables"]
    assert not examples["nftables_inspect"].managed_are_present(row)
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    await invoke(examples, fleet, "nftables_sets", "--apply")
    fleet.commands.clear()
    rows = await invoke(examples, fleet, "nftables_inspect")
    assert not fleet.commands
    row = rows["ubuntu24"]
    assert ("inet", "reemote_lab") in row["tables"]
    assert ("inet", "reemote_lab", "input") in row["chains"]
    assert ("inet", "reemote_lab", "docnets") in row["sets"]
    comments = {rule["expr"][0]["comment"] for rule in row["rules"]}
    assert {"reemote:loopback", "reemote:docnets"} <= comments
    assert not examples["nftables_inspect"].managed_are_present(row)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), pytest.raises(SystemExit) as excinfo:
        await invoke(examples, fleet, "nftables_inspect", "--check")
    assert excinfo.value.code == 1
    assert "incomplete on: ubuntu24, web1" in buffer.getvalue()


async def test_inspection_passes_once_the_document_is_loaded(examples, fleet):
    for name in ("nftables_baseline", "nftables_ports", "nftables_sets", "nftables_logging"):
        await invoke(examples, fleet, name, "--apply")
    await invoke(examples, fleet, "nftables_ruleset", "--apply")
    fleet.commands.clear()
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        rows = await invoke(examples, fleet, "nftables_inspect", "--check")
    assert "incomplete" not in buffer.getvalue()
    assert buffer.getvalue().endswith("every managed table is loaded and hooked\n")
    assert all(
        examples["nftables_inspect"].managed_are_present(row) for row in rows.values()
    )
    assert not fleet.commands
    for host in fleet.hosts.values():
        assert host.aclose.await_count


def test_verdict_and_counter_helpers_read_real_nft_json(examples):
    module = examples["nftables_inspect"]
    limited = {
        "expr": [
            {"limit": {"rate": 5, "burst": 10, "per": "minute"}},
            {"log": {"prefix": "reemote-lab: "}},
            {"counter": {"packets": 3, "bytes": 120}},
        ]
    }
    assert module.verdict_of(limited) == "no verdict"
    assert module.counted_by(limited) == (3, 120)
    assert module.counted_by({"expr": [{"accept": None}]}) is None
    assert module.verdict_of({"expr": [{"accept": None}]}) == "accept"
    assert module.verdict_of({"expr": [{"drop": None}]}) == "drop"
    assert module.verdict_of({"expr": [{"masquerade": None}]}) == "masquerade"
    assert module.verdict_of({"expr": [{"jump": {"target": "services"}}]}) == (
        "jump services"
    )
    assert module.verdict_of(
        {"expr": [{"ip": {"saddr": "192.0.2.0/24"}}, {"goto": {"target": "log_drop"}}]}
    ) == "goto log_drop"


async def test_cleanup_removes_the_tables_and_converges(examples, fleet):
    for name in ("nftables_baseline", "nftables_sets", "nftables_logging"):
        await invoke(examples, fleet, name, "--apply")
    await invoke(examples, fleet, "nftables_ruleset", "--apply")
    host = fleet.hosts["ubuntu24"]
    fleet.commands.clear()
    await invoke(examples, fleet, "nftables_cleanup", "--apply")
    removals = sent(fleet, (NftablesTableCommand,))
    # Lockstep means the two hosts alternate per request, so compare the multiset.
    assert sorted((cmd.family, cmd.table) for cmd in removals) == sorted(
        [
            ("inet", "reemote_lab"),
            ("inet", "reemote_atomic"),
            ("ip", "reemote_nat"),
        ]
        * 2
    )
    assert all(not cmd.present for cmd in removals)
    assert not any(key[1].startswith("reemote_") for key in host.nftables_ruleset["tables"])
    assert not any(rule["table"].startswith("reemote_") for rule in host.nftables_ruleset["rules"])
    assert fleet.common.RULESET_PATH not in host.remote_files
    fleet.commands.clear()
    await invoke(examples, fleet, "nftables_cleanup", "--apply")
    assert not fleet.commands
    assert not changed_entries(last_report(fleet))


async def test_foreign_objects_are_never_touched(examples, fleet):
    for host in fleet.hosts.values():
        seed_foreign_state(host)
    for name in ("nftables_baseline", "nftables_sets", "nftables_cleanup"):
        await invoke(examples, fleet, name, "--apply")
    text = " ".join(
        cmd.shell() for _name, cmd in fleet.commands if hasattr(cmd, "shell")
    )
    assert "firewalld" not in text
    assert "someone-else" not in text
    for host in fleet.hosts.values():
        assert ("inet", "firewalld") in host.nftables_ruleset["tables"]
        assert ("inet", "firewalld", "input") in host.nftables_ruleset["chains"]
        assert any(
            rule.get("comment") == "someone-else" for rule in host.nftables_ruleset["rules"]
        )


async def test_a_foreign_rule_with_the_same_text_is_not_adopted(examples, fleet):
    host = fleet.hosts["ubuntu24"]
    seed_foreign_state(host)
    seed_lookalike_rule(host)
    await invoke(examples, fleet, "nftables_baseline", "--apply")
    loopback = [
        rule
        for rule in host.nftables_ruleset["rules"]
        if rule["expr"] == [{"comment": "reemote:loopback"}]
    ]
    assert len(loopback) == 1
    assert any(rule.get("comment") == "someone-else" for rule in host.nftables_ruleset["rules"])


@pytest.mark.parametrize("name", (*CONVERGED_NAMES, "nftables_cleanup"))
async def test_off_family_hosts_are_not_mutated(examples, name):
    host = SimulatedHost(name="off", family="Alpine")
    _plans, report, _hosts = await run(
        [{"host": "off", "family": "Alpine", "connection": {}}],
        examples[name].deploy,
        host_factory=lambda _entry: host,
    )
    assert not host.remote_files
    assert not host.nftables_ruleset["tables"]
    assert not any(entry.changed for entry in report.log)
    assert all(entry.skipped for entry in report.log)


async def test_article_transcripts_reproduce_the_simulated_runs(examples, fleet):
    fences = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(fences) == 17
    assert "table inet web {" in fences[1]
    assert (
        "iifname \"lo\" accept" in section(ARTICLE.read_text(encoding="utf-8"),
                                           "## How nftables filters traffic")
    )
    assert await transcript(examples, fleet, "nftables_hello") == fences[2]
    assert await transcript(examples, fleet, "nftables_baseline") == fences[3]
    assert await transcript(examples, fleet, "nftables_baseline", "--apply") == fences[4]
    assert sent(fleet)
    assert await transcript(examples, fleet, "nftables_baseline", "--apply") == fences[5]
    assert await transcript(examples, fleet, "nftables_ports", "--apply") == fences[6]
    assert await transcript(examples, fleet, "nftables_sets", "--apply") == fences[7]
    assert await transcript(examples, fleet, "nftables_logging", "--apply") == fences[8]
    # The second logging pass is the live capture, which only shows the applied half.
    assert fences[9] in await transcript(examples, fleet, "nftables_logging", "--apply")
    assert examples["nftables_ruleset"].render_ruleset().rstrip("\n") == fences[10]
    assert fences[11] in await transcript(examples, fleet, "nftables_ruleset", "--apply")
    assert await transcript(examples, fleet, "nftables_ruleset", "--apply") == fences[12]
    out = await transcript(examples, fleet, "nftables_inspect", "--check")
    assert out.splitlines()[-1] == fences[14]
    assert await transcript(examples, fleet, "nftables_cleanup", "--apply") == fences[15]
    assert await transcript(examples, fleet, "nftables_cleanup", "--apply") == fences[16]


def test_the_live_inspection_fence_is_shaped_like_the_script_output():
    fence = TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[13]
    lines = fence.splitlines()
    assert lines[0] == "== ubuntu24 =="
    assert lines[1] == "tables: 11 total, 8 not managed here"
    assert "  inet reemote_lab  [managed]" in lines
    assert "  inet reemote_atomic  [managed]" in lines
    assert "  ip reemote_nat  [managed]" in lines
    assert sum(1 for line in lines if " [other]" in line) == 8
    assert sum(1 for line in lines if " [managed]" in line) == 3
    owned = [line for line in lines if OWNED_RULE.match(line)]
    assert len(owned) == 21
    assert "tables: 11 total, 8 not managed here" in fence
    assert '  ip reemote_nat postrouting handle 2 [reemote:masquerade] masquerade' in fence
    assert fence.splitlines()[-1] == (
        '  ip reemote_nat postrouting handle 2 [reemote:masquerade] masquerade'
    )


async def test_documented_workflow_builds_the_lab_and_converges(examples, fleet):
    await replay(examples, fleet, "initial-workflow")
    for host in fleet.hosts.values():
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert ("inet", "reemote_lab") in host.nftables_ruleset["tables"]
        assert ("inet", "reemote_atomic") in host.nftables_ruleset["tables"]
        assert ("ip", "reemote_nat") in host.nftables_ruleset["tables"]
        assert ("inet", "reemote_lab", "docnets") in host.nftables_ruleset["sets"]
        assert fleet.common.RULESET_PATH in host.remote_files
    saved = {
        name: (
            copy.deepcopy(host.remote_files),
            copy.deepcopy(host.nftables_ruleset),
        )
        for name, host in fleet.hosts.items()
    }
    fleet.commands.clear()
    before = len(fleet.calls)
    await replay(examples, fleet, "converged-workflow")
    assert not fleet.commands
    applied = [result for dry, result in fleet.calls[before:] if not dry]
    assert applied
    for _plans, report, _hosts in applied:
        assert not any(entry.changed for entry in report.log)
    for name, host in fleet.hosts.items():
        assert saved[name] == (host.remote_files, host.nftables_ruleset)


def test_article_links_sources_and_omits_upstream_credits():
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for target in (
        "https://linux-audit.com/networking/nftables/nftables-beginners-guide-to-traffic-filtering/",
        "https://medium.com/@yadallest/getting-started-with-nftables-the-modern-linux-firewall-86295774a1b7",
        "https://www.akamai.com/cloud/guides/how-to-use-nftables",
        "https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/8/html/configuring_and_managing_networking/getting-started-with-nftables_configuring-and-managing-networking",
        "https://wiki.nftables.org/wiki-nftables/index.php/Main_Page",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/nftables/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/nftables.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/firewalld.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/ufw.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/apt.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/dnf.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md",
        "https://github.com/kimjarvis/reemote/blob/main/docs/examples.md",
    ):
        assert target in text
    lowered = text.lower()
    for credit in ("zar3bski", "r4ven", "note.com", "tsysk", "oneuptime", "geerling"):
        assert credit not in lowered
    for name in NAMES:
        assert f"{name}.py" in text
    for footer in (
        "Reemote documentation: <https://reemote.org/>",
        "Install: `pip install reemote` (Python 3.13+)",
        "License: EPL-2.0",
    ):
        assert footer in text
