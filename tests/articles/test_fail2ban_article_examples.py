# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline execution and prose/code parity for the Fail2ban article examples."""

import ast
import configparser
import importlib
import json
import re
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from reemote import Host, InventoryError, Result, run, validate_inventory
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parent.parent.parent
ARTICLE = ROOT / "docs/articles/fail2ban.md"
EXAMPLES = ROOT / "examples/articles/crowdsec"
NAMES = (
    "fail2ban_article_common",
    "fail2ban_hello",
    "fail2ban_install",
    "fail2ban_configure",
    "fail2ban_check_filters",
    "fail2ban_inspect",
    "fail2ban_bans",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
ADMIN = ("198.51.100.10/32", "2001:db8:1::/64")
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
    "persistent host state. The existing-container demonstration mentioned above "
    "belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); this article continues over SSH."
)


@pytest.fixture(scope="module")
def examples():
    saved = {name: sys.modules.pop(name, None) for name in NAMES}
    original_path = sys.path[:]
    sys.path.insert(0, str(EXAMPLES))
    try:
        yield {name: importlib.import_module(name) for name in NAMES}
    finally:
        sys.path[:] = original_path
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.fixture
def lab(examples, monkeypatch):
    inventory = [
        {"host": name, "family": "Ubuntu", "connection": {"address": "192.0.2.1"}}
        for name in ("one", "two")
    ]
    hosts = {entry["host"]: SimulatedHost.from_inventory(entry) for entry in inventory}
    calls = []
    common = examples["fail2ban_article_common"]
    for module in examples.values():
        monkeypatch.setattr(module, "INVENTORY", inventory)
    factory = types.SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(common, "Host", factory)
    monkeypatch.setattr(examples["fail2ban_inspect"], "Host", factory)

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, dry=dry, host_factory=lambda entry: hosts[entry["host"]]
        )
        calls.append((dry, result[1]))
        return result

    monkeypatch.setattr(common, "run", simulated_run)
    for host in hosts.values():
        for command in (
            "fail2ban-client -t",
            "fail2ban-client ping",
            "fail2ban-client status sshd",
            "test -r /var/log/nginx/error.log",
            "test -r /var/log/nginx/access.log",
            "test -r /var/log/myapp/auth.log",
        ):
            host.shell_results[f"sudo {command}"] = Result(
                exit_status=0, stdout="OK", stderr=""
            )
    return types.SimpleNamespace(hosts=hosts, calls=calls, common=common)


def section(text, heading):
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def read_ini(text):
    config = configparser.RawConfigParser()
    config.read_string(text)
    return config


def test_canonical_is_verbatim_and_bridge_is_immediate():
    text = ARTICLE.read_text()
    heading = "## Try the canonical example first"
    canonical = section((ROOT / "docs/articles/alpine.md").read_text(), heading)
    assert section(text, heading) == canonical + "\n" + BRIDGE + "\n"
    assert text.startswith(
        "# Fail2ban intrusion prevention for your servers in Python\n"
    )
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    intro = text.split(heading)[0]
    assert "Fail2ban is an open-source" in intro
    assert "Reemote is a pure-Python" in intro


async def test_canonical_executes_and_matches_inherited_transcript(monkeypatch, capsys):
    text = ARTICLE.read_text()
    tree = ast.parse(PYTHON_FENCE.findall(text)[0])
    tree.body.pop()  # Only the top-level asyncio.run(main()) entrypoint.
    module = types.ModuleType("fail2ban_article_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, dry=dry, host_factory=SimulatedHost.from_inventory
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
    transcript = re.findall(r"```text\n(.*?)\n```", text, re.DOTALL)[0]
    assert capsys.readouterr().out.strip() == transcript.strip()


def test_every_python_excerpt_matches_its_real_script():
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == 6
    for block in blocks[1:]:
        filename, function = block.splitlines()[0].removeprefix("# ").split(": ")
        tree = ast.parse((EXAMPLES / filename).read_text())
        actual = next(
            node for node in tree.body if getattr(node, "name", None) == function
        )
        assert ast.dump(ast.parse(block).body[0]) == ast.dump(actual)


def test_index_inventory_references_and_navigation(examples):
    text = ARTICLE.read_text()
    assert text.index("## Inventory for real Ubuntu hosts") < text.index(
        "## Runnable examples"
    )
    inventory = json.loads(re.findall(r"```json\n(.*?)\n```", text, re.DOTALL)[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.family == "Ubuntu"
    assert host.connection["address"] == "192.168.0.251"
    assert "known_hosts" not in host.connection
    for name in NAMES:
        assert f"examples/articles/crowdsec/{name}.py" in text
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("http:", "https:", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).is_file(), target
    for domain in (
        "cycle.io",
        "serverkueche.de",
        "akamai.com",
        "dev.to",
    ):
        assert domain in text
    for attribution in ("oneuptime", "neverkevic"):
        assert attribution.lower() not in text.lower(), attribution
    assert ("Fail2ban", "articles/fail2ban.md") in nav_entries()
    common = examples["fail2ban_article_common"]
    for name, module in examples.items():
        assert module.INVENTORY is common.INVENTORY, name


@pytest.mark.parametrize("name", NAMES[1:])
def test_script_launches_directly_with_help(name):
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_inventory_allows_empty_selection_and_rejects_containers(
    examples, tmp_path, monkeypatch
):
    common = examples["fail2ban_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    # An inventory with no Ubuntu host is a valid no-op, not an error.
    path.write_text("[]")
    assert common.load_inventory() == []
    path.write_text(
        json.dumps(
            [
                {"host": "u1", "family": "Ubuntu", "connection": {}},
                {"host": "r1", "family": "RedHat", "connection": {}},
                {"host": "a1", "family": "Alpine", "connection": {}},
            ]
        )
    )
    assert common.load_inventory() == [
        {"host": "u1", "family": "Ubuntu", "connection": {}}
    ]
    path.write_text(
        json.dumps(
            [
                {
                    "host": "demo",
                    "family": "Ubuntu",
                    "connection": {
                        "connector": "docker",
                        "docker_cmd": "podman",
                        "identifier": "ubuntu:24.04",
                    },
                }
            ]
        )
    )
    with pytest.raises(InventoryError, match="persistent Ubuntu SSH"):
        common.load_inventory()


@pytest.mark.parametrize(
    "name,count,elevated",
    [
        ("fail2ban_hello", 2, False),
        ("fail2ban_install", 1, True),
        ("fail2ban_configure", 3, True),
        ("fail2ban_check_filters", 2, True),
        ("fail2ban_bans", 1, True),
    ],
)
def test_requests_are_hashable_and_family_guarded(examples, name, count, elevated):
    requests = list(examples[name].deploy(SimulatedHost(name="one", family="Ubuntu")))
    assert len(requests) == count
    for request in requests:
        hash(request)
        assert request.sudo.elevates() is elevated
        assert request.when == (examples["fail2ban_article_common"].is_ubuntu,)
        assert request.when[0](Host(name="u", family="Ubuntu"))
        assert not request.when[0](Host(name="r", family="RedHat"))
        assert not request.when[0](Host(name="a", family="Alpine"))


@pytest.mark.parametrize(
    "name",
    [
        "fail2ban_hello",
        "fail2ban_install",
        "fail2ban_configure",
        "fail2ban_check_filters",
    ],
)
async def test_stateful_deploys_preview_without_mutation_and_converge(
    examples, lab, name
):
    deploy = examples[name].deploy
    await lab.common.execute(deploy)
    assert all(
        not host.remote_files and not host.apt_packages for host in lab.hosts.values()
    )
    first = await lab.common.execute(deploy, apply_changes=True)
    second = await lab.common.execute(deploy, apply_changes=True)
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert [dry for dry, _ in lab.calls] == [True, True, False, True, False]
    if name == "fail2ban_install":
        for host in lab.hosts.values():
            assert {
                "fail2ban",
                "python3-systemd",
                "nftables",
            } <= host.apt_packages.keys()
    if name == "fail2ban_configure":
        for host in lab.hosts.values():
            for path in (
                examples[name].JAIL_PATH,
                examples[name].APP_FILTER_PATH,
                examples[name].NGINX_FILTER_PATH,
            ):
                assert {
                    key: host.file_stats[path][key] for key in ("user", "group", "mode")
                } == {
                    "user": "root",
                    "group": "root",
                    "mode": 644,
                }


async def test_apt_refresh_is_explicitly_stateless(examples, lab):
    deploy = lambda host: examples["fail2ban_install"].deploy(host, refresh=True)
    await lab.common.execute(deploy, apply_changes=True)
    second = await lab.common.execute(deploy, apply_changes=True)
    assert [entry.changed for entry in second.log] == [True, True, False, False]


def test_ini_fences_match_renderer_and_filter(examples):
    blocks = re.findall(r"```ini\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)
    config = examples["fail2ban_configure"]
    rendered = read_ini(config.render_jails((ADMIN[0],)))
    documented = read_ini(blocks[0])
    assert dict(documented.defaults()) == dict(rendered.defaults())
    assert dict(documented["sshd"]) == dict(rendered["sshd"])
    assert blocks[1] + "\n" == config.APP_FILTER
    sample = re.findall(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert sample == examples["fail2ban_check_filters"].APP_LINES[0]


def test_optional_jails_and_incremental_policy_are_explicit(examples):
    render = examples["fail2ban_configure"].render_jails
    config = read_ini(render(ADMIN, 2222, True, "/var/log/myapp/auth.log", True))
    assert config["DEFAULT"]["ignoreip"] == "127.0.0.1/8 ::1 " + " ".join(ADMIN)
    assert config["sshd"]["port"] == "2222"
    assert config["sshd"]["backend"] == "systemd"
    assert "logpath" not in config["sshd"]
    assert config["DEFAULT"]["bantime.increment"] == "true"
    for jail in config.sections()[1:]:
        assert config[jail]["backend"] == "polling"
        assert config[jail]["enabled"] == "true"
    baseline = read_ini(render(ADMIN))
    assert all(baseline[jail]["enabled"] == "false" for jail in baseline.sections()[1:])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"admin_networks": ("not-an-address",)},
        {"ssh_port": 0},
        {"ssh_port": 65536},
        {"app_log": "relative.log"},
        {"app_log": "/var/log/../../etc/shadow"},
        {"app_log": "/var/log/app\n[sshd]"},
    ],
)
def test_renderer_rejects_invalid_input(examples, kwargs):
    with pytest.raises(ValueError):
        examples["fail2ban_configure"].render_jails(**kwargs)


def test_configuration_cli_requires_admin_source_to_apply_and_apply_to_reload(
    examples,
):
    parse = examples["fail2ban_configure"].parse_args
    bare = parse([])
    assert bare.apply is False and bare.admin_network == []
    with pytest.raises(SystemExit):
        parse(["--apply"])
    with pytest.raises(SystemExit):
        parse(["--admin-network", ADMIN[0], "--reload"])
    assert not parse(["--admin-network", ADMIN[0]]).apply
    assert parse(["--admin-network", ADMIN[0], "--apply", "--reload"]).reload


async def test_full_configuration_workflow_converges_and_limits_reload_hosts(
    examples, lab
):
    config = examples["fail2ban_configure"]
    await lab.common.execute(examples["fail2ban_install"].deploy, apply_changes=True)
    await config.configure(admin_networks=ADMIN)
    assert not any(host.remote_files for host in lab.hosts.values())
    for _ in range(2):
        await config.configure(admin_networks=ADMIN, apply_changes=True)
    applies = [report for dry, report in lab.calls if not dry]
    reloads = [
        entry
        for report in applies
        for entry in report.log
        if entry.name == "Reload changed jail policy"
    ]
    assert [entry.host for entry in reloads] == ["one", "two"]
    for host in lab.hosts.values():
        assert host.services["fail2ban.service"] == "active"
        assert "fail2ban.service" in host.enabled_services
        assert host.ran_shells.count("sudo fail2ban-client -t") == 2
    lab.calls.clear()
    lab.hosts["one"].remote_files[config.JAIL_PATH] = b"drift\n"
    await config.configure(admin_networks=ADMIN, apply_changes=True)
    reloads = [
        entry.host
        for dry, report in lab.calls
        if not dry
        for entry in report.log
        if entry.name == "Reload changed jail policy"
    ]
    assert reloads == ["one"]


async def test_invalid_configuration_blocks_activation_and_force_reload_recovers(
    examples, lab
):
    config = examples["fail2ban_configure"]
    for host in lab.hosts.values():
        host.services["fail2ban.service"] = "active"
    lab.hosts["one"].shell_results["sudo fail2ban-client -t"] = Result(
        exit_status=1, stdout="", stderr="bad configuration"
    )
    with pytest.raises(RuntimeError, match="bad configuration"):
        await config.configure(admin_networks=ADMIN, apply_changes=True)
    assert all(config.JAIL_PATH in host.remote_files for host in lab.hosts.values())
    assert len([report for dry, report in lab.calls if not dry]) == 1
    assert all(
        host.services["fail2ban.service"] == "active" for host in lab.hosts.values()
    )
    lab.hosts["one"].shell_results["sudo fail2ban-client -t"]["exit_status"] = 0
    lab.calls.clear()
    await config.configure(admin_networks=ADMIN, apply_changes=True, force_reload=True)
    applies = [report for dry, report in lab.calls if not dry]
    assert not any(entry.changed for entry in applies[0].log)
    assert len(applies[-1].log) == 2
    assert all(entry.name == "Reload changed jail policy" for entry in applies[-1].log)


async def test_optional_logs_preflight_before_any_write_and_disable_on_rerun(
    examples, lab
):
    config = examples["fail2ban_configure"]
    key = "sudo test -r /var/log/nginx/error.log"
    lab.hosts["one"].shell_results[key]["exit_status"] = 1
    with pytest.raises(RuntimeError, match="test -r"):
        await config.configure(admin_networks=ADMIN, nginx=True, apply_changes=True)
    assert not lab.calls
    lab.hosts["one"].shell_results[key]["exit_status"] = 0
    await config.configure(
        admin_networks=ADMIN,
        nginx=True,
        app_log="/var/log/myapp/auth.log",
        apply_changes=True,
    )
    await config.configure(admin_networks=ADMIN, apply_changes=True)
    for host in lab.hosts.values():
        policy = read_ini(host.remote_files[config.JAIL_PATH].decode())
        assert policy["nginx-http-auth"]["enabled"] == "false"
        assert policy["reemote-app"]["enabled"] == "false"
        assert "sudo test -r /var/log/myapp/auth.log" in host.ran_shells


async def test_action_failure_is_visible_and_closes_connections(
    examples, lab, monkeypatch
):
    closes = []
    for host in lab.hosts.values():
        close = AsyncMock(wraps=host.aclose)
        closes.append(close)
        monkeypatch.setattr(host, "aclose", close)
    lab.hosts["two"].shell_results["sudo fail2ban-client ping"] = Result(
        exit_status=127, stdout="", stderr="not found"
    )
    with pytest.raises(RuntimeError, match="two:.*not found"):
        await lab.common.checked_action("fail2ban-client ping")
    assert all(close.await_count == 1 for close in closes)


async def test_labelled_check_blames_the_seeding_script_not_the_missing_cli(
    examples, lab
):
    common = examples["fail2ban_article_common"]
    absent = Result(
        exit_status=127,
        stdout="",
        stderr="sudo: 'fail2ban-client': command not found",
    )
    for host in lab.hosts.values():
        host.shell_results["sudo fail2ban-client ping"] = absent
    # Without the label the raw symptom is the whole message, as before.
    with pytest.raises(RuntimeError, match="one: fail2ban-client ping: sudo:"):
        await common.checked_action("fail2ban-client ping")
    pattern = "one: fail2ban is not ready; run fail2ban_install.py --apply first"
    with pytest.raises(RuntimeError, match=pattern):
        await common.checked_action(
            "fail2ban-client ping", needs=common.INSTALL_STEP
        )
    # The dependant's own precheck carries the label through.
    with pytest.raises(RuntimeError, match=pattern):
        await examples["fail2ban_inspect"].inspect_hosts()


async def test_ban_unban_and_inspection_use_persistent_elevated_state(examples, lab):
    bans = examples["fail2ban_bans"]
    for host in lab.hosts.values():
        host.elevated_fail2ban_jails = ["sshd"]
    for banned in (True, False):
        deploy = lambda host, banned=banned: bans.deploy(host, banned)
        first = await lab.common.execute(deploy, apply_changes=True)
        second = await lab.common.execute(deploy, apply_changes=True)
        assert all(entry.changed for entry in first.log)
        assert not any(entry.changed for entry in second.log)
        rows = await examples["fail2ban_inspect"].inspect_hosts()
        assert [row["host"] for row in rows] == ["one", "two"]
        for row in rows:
            state = row["jails"]["sshd"]
            assert state["banned_ips"] == ([bans.TEST_IP] if banned else [])
            assert state["currently_banned"] == int(banned)
            assert state["total_banned"] == 1


async def test_inspection_closes_hosts_on_fact_failure(examples, lab, monkeypatch):
    module = examples["fail2ban_inspect"]
    closes = [AsyncMock() for _ in lab.hosts]
    for host, close in zip(lab.hosts.values(), closes):
        monkeypatch.setattr(host, "aclose", close)
    monkeypatch.setattr(
        module, "gather_fact", AsyncMock(side_effect=RuntimeError("bad fact"))
    )
    with pytest.raises(RuntimeError, match="bad fact"):
        await module.inspect_hosts()
    # Once for ping's action fan-out and once for the fact cleanup.
    assert all(close.await_count == 2 for close in closes)


@pytest.mark.parametrize("kind", ["APP", "NGINX"])
def test_filter_patterns_match_positive_and_negative_fixtures(examples, kind):
    config = examples["fail2ban_configure"]
    checks = examples["fail2ban_check_filters"]
    regex = read_ini(getattr(config, f"{kind}_FILTER"))["Definition"]["failregex"]
    regex = regex.replace("<HOST>", r"(?P<ip>[0-9a-fA-F:.]+)")
    results = []
    for line in getattr(checks, f"{kind}_LINES"):
        # Unit-test the regex after timestamp removal; the real-host script
        # independently checks Fail2ban's own date recognition and <HOST> parser.
        line = re.sub(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", "", line)
        line = re.sub(r"\d\d/Jan/\d{4}:\d\d:\d\d:\d\d \+0000", "", line)
        results.append(re.search(regex, line))
    assert [bool(match) for match in results] == [True, True, False, False]
    assert results[0].group("ip") == "192.0.2.123"


async def test_filter_check_asserts_real_tool_counts(examples, lab):
    config = examples["fail2ban_configure"]
    checks = examples["fail2ban_check_filters"]
    for host in lab.hosts.values():
        for filename, path in (
            ("app.log", config.APP_FILTER_PATH),
            ("nginx.log", config.NGINX_FILTER_PATH),
        ):
            command = f"sudo fail2ban-regex {checks.FIXTURE_DIR}/{filename} {path}"
            host.shell_results[command] = Result(
                exit_status=0,
                stderr="",
                stdout="Lines: 4 lines, 0 ignored, 2 matched, 2 missed\n",
            )
    await lab.common.execute(checks.deploy, apply_changes=True)
    await checks.verify()
    for host in lab.hosts.values():
        assert not host.elevated_fail2ban_banned_ips
        assert all(path.startswith(checks.FIXTURE_DIR) for path in host.remote_files)
    command = (
        f"sudo fail2ban-regex {checks.FIXTURE_DIR}/app.log {config.APP_FILTER_PATH}"
    )
    lab.hosts["one"].shell_results[command]["stdout"] = (
        "Lines: 4 lines, 0 ignored, 0 matched, 4 missed"
    )
    with pytest.raises(RuntimeError, match="unexpected filter results"):
        await checks.verify()
