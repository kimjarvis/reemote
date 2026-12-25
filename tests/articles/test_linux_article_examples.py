# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example and configuration block in linux.md.

The scripts are imported from ``examples/articles/linux`` and exercised against
SimulatedHost values. The canonical container fence is executed directly from the
article. No Docker, Podman, SSH, SOPS, or network connection is opened.
"""

import ast
import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

from reemote import (
    ApplyReport,
    Host,
    HostConnectionError,
    OperationRequest,
    Shell,
    WaitForConnection,
    apk,
    apt,
    dnf,
    files,
    run,
    server,
    systemd,
    validate_inventory,
)
from reemote.drivers import LogEntry
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "linux"
ARTICLE = REPO_ROOT / "docs" / "articles" / "linux.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
YAML_FENCE = re.compile(r"```yaml\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "app_secrets",
    "caddy",
    "commands",
    "conditional",
    "deploy",
    "facts",
    "hello",
    "inventory_data",
    "linux_article_common",
    "packages",
    "reboot",
    "smtp",
)


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]

@pytest.fixture(scope="module")
def examples():
    """Load by path under unique names; Alpine also owns a bare ``hello``."""
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        modules = {}
        for name in EXAMPLE_NAMES:
            path = EXAMPLE_DIR / f"{name}.py"
            spec = importlib.util.spec_from_file_location(
                f"linux_article_{name}", path
            )
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            modules[name] = module
        return modules
    finally:
        sys.path.remove(str(EXAMPLE_DIR))


@pytest.fixture
def host() -> SimulatedHost:
    return SimulatedHost(name="ubuntu", family="Ubuntu")


def drain(factory, host: Host, **kwargs) -> list[OperationRequest]:
    requests = list(factory(host, **kwargs))
    assert requests, f"{factory.__name__} built no requests"
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def names(requests: list[OperationRequest]) -> set[str]:
    return {request.name for request in requests}


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"linux.md:{name}")
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    ast.fix_missing_locations(tree)
    module = types.ModuleType(name)
    module.__file__ = str(ARTICLE)
    exec(compile(tree, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def test_canonical_section_is_copied_verbatim_from_alpine():
    heading = "## Try the canonical example first"
    linux = ARTICLE.read_text(encoding="utf-8")
    alpine = ALPINE_ARTICLE.read_text(encoding="utf-8")

    assert section(linux, heading).strip() == section(alpine, heading).strip()
    assert "## Installing Reemote" not in linux
    assert "## A Docker Base Example" not in linux
    assert not Path(REPO_ROOT / "design" / "articles" / "linuxmagazine.md").exists()


async def test_canonical_example_runs_dry_then_apply_with_lockstep_output(
    monkeypatch, capsys
):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "linux_canonical_hello")
    real_run = module.run
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await real_run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()

    assert [dry for dry, _result in calls] == [True, False]
    dry_hosts = calls[0][1][2]
    assert [host.name for host in dry_hosts] == ["demo0", "demo1"]
    assert all(not host.remote_files for host in dry_hosts)
    for host in calls[1][1][2]:
        assert host.remote_files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
            "/tmp/reemote-host.txt": f"written on {host.name}\n".encode(),
        }

    output = capsys.readouterr().out
    assert output.strip() == TEXT_FENCE.findall(ARTICLE.read_text())[0].strip()
    dry_lines = [
        line for line in output.split("== Applied ==", 1)[0].splitlines()
        if line.startswith(("demo0:", "demo1:"))
    ]
    assert [line.split(":", 1)[0] for line in dry_lines] == [
        "demo0", "demo0", "demo1", "demo1"
    ]


def test_all_python_fences_parse_and_every_script_is_indexed():
    text = ARTICLE.read_text(encoding="utf-8")
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == 4
    for index, block in enumerate(blocks):
        ast.parse(block, filename=f"linux.md:python-{index}")

    for path in EXAMPLE_DIR.glob("*.py"):
        if path.name == "linux_article_common.py":
            continue
        assert f"[`{path.name}`]" in text, path.name
        assert f"examples/articles/linux/{path.name}" in text, path.name
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
            for node in tree.body
        ) or path.name in {"inventory_data.py", "app_secrets.py", "linux_article_common.py"}


def test_configuration_fences_parse_and_inventory_validates():
    text = ARTICLE.read_text(encoding="utf-8")
    inventory = json.loads(JSON_FENCE.findall(text)[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.family == "Ubuntu"
    assert host.name == "ubuntu"

    secrets = json.loads(JSON_FENCE.findall(text)[1])
    assert set(secrets) == {"smtp_user", "smtp_password"}
    rules = yaml.safe_load(YAML_FENCE.findall(text)[0])
    assert rules["creation_rules"][0]["age"].startswith("age1")


def escalation(request: OperationRequest) -> str:
    """The escalation tool a request asks for, or ``""`` when it asks for none."""
    return next(
        (tool for tool in ("doas", "sudo", "su") if getattr(request, tool).elevates()),
        "",
    )


def test_every_script_shares_the_common_inventory_binding(examples):
    # The scripts import one shared INVENTORY object; the repository file's
    # host entries are not this suite's concern. The common alias below is
    # loaded separately by the fixture, so compare the scripts to each other.
    shared = [
        module.INVENTORY
        for name, module in examples.items()
        if name not in {"inventory_data", "app_secrets", "linux_article_common"}
    ]
    assert shared
    assert all(inventory is shared[0] for inventory in shared)


def test_linux_inventory_loader_keeps_all_families_and_requires_ssh(
    examples, tmp_path, monkeypatch
):
    common = examples["linux_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    roster = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ]
    path.write_text(json.dumps(roster), encoding="utf-8")
    assert common._load_inventory() == roster
    path.write_text(
        json.dumps(
            [
                {
                    "host": "container",
                    "family": "Ubuntu",
                    "connection": {
                        "connector": "docker",
                        "docker_cmd": "docker",
                        "identifier": "ubuntu:24.04",
                    },
                }
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="persistent SSH hosts"):
        common._load_inventory()


def test_privilege_kwargs_picks_the_family_escalation_tool(examples):
    common = examples["linux_article_common"]
    assert common.privilege_kwargs("Ubuntu") == {"sudo": True}
    assert common.privilege_kwargs("RedHat") == {"sudo": True}
    assert common.privilege_kwargs("Alpine") == {"doas": True}
    # An unknown family falls back to the sudo spelling.
    assert common.privilege_kwargs("Debian") == {"sudo": True}


async def test_hello_remains_unprivileged_and_converges(examples, host):
    requests = drain(examples["hello"].deploy, host)
    assert len(requests) == 2
    assert all(not request.sudo.elevates() for request in requests)
    assert all(request.kwargs["dest"].startswith("/tmp/") for request in requests)

    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, report, hosts = await run(
        inventory, examples["hello"].deploy, host_factory=lambda _: host
    )
    assert all(entry.changed for entry in report.log)
    _, report, _ = await run(
        inventory, examples["hello"].deploy, host_factory=lambda _: host
    )
    assert all(not entry.changed for entry in report.log)
    assert hosts == [host]


async def test_common_execute_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["linux_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append((inventory, deploy, dry))
        return ([], None if dry else report, [])

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(
        common, "format_log", lambda result, **kwargs: "log"
    )

    def empty_deploy(host):
        yield from ()

    assert await common.execute(empty_deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute(empty_deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]
    assert common.parse_apply_flag("test", []) is False
    assert common.parse_apply_flag("test", ["--apply"]) is True


async def test_commands_gather_each_shell_action_and_print_results(
    examples, monkeypatch, capsys
):
    module = examples["commands"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    hosts = [SimulatedHost.from_inventory(entry) for entry in module.INVENTORY]
    for host in hosts:
        host.shell_results = {
            command: {"exit_status": 0, "stdout": f"output for {command}\n", "stderr": ""}
            for command in module.COMMANDS
        }
    monkeypatch.setattr(module, "Host", types.SimpleNamespace(from_inventory=lambda e: hosts[0]))

    await module.main()
    assert all(set(host.ran_shells) == set(module.COMMANDS) for host in hosts[:1])
    output = capsys.readouterr().out
    for command in module.COMMANDS:
        assert f"$ {command}" in output
        assert f"output for {command}" in output


def test_reboot_requires_two_explicit_flags(examples):
    parse_args = examples["reboot"].parse_args
    defaults = parse_args([])
    assert defaults.apply is False
    assert defaults.confirm_reboot is False
    enabled = parse_args(["--apply", "--confirm-reboot"])
    assert enabled.apply is True
    assert enabled.confirm_reboot is True


async def test_reboot_preview_never_sends_the_reboot_action(
    examples, monkeypatch, capsys
):
    module = examples["reboot"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    hosts = [SimulatedHost.from_inventory(entry) for entry in module.INVENTORY]
    hosts[0].shell_results["cat /proc/sys/kernel/random/boot_id"] = {
        "exit_status": 0, "stdout": "old-boot\n", "stderr": ""
    }
    monkeypatch.setattr(module, "Host", types.SimpleNamespace(from_inventory=lambda e: hosts[0]))
    monkeypatch.setattr(sys, "argv", ["reboot.py"])

    await module.main()
    assert "reboot" not in hosts[0].ran_shells
    assert "Preview only" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", ["reboot.py", "--apply"])
    with pytest.raises(SystemExit, match="--confirm-reboot"):
        await module.main()
    assert "reboot" not in hosts[0].ran_shells


async def test_reboot_waits_for_connection_and_retries_until_new_boot(
    examples, monkeypatch, capsys
):
    module = examples["reboot"]
    hosts = [SimulatedHost(name="ubuntu")]
    old = {"ubuntu": "old-boot"}
    calls = []

    async def fake_gather(selected, action, **kwargs):
        calls.append((action, kwargs))
        if len(calls) == 1:
            raise HostConnectionError([("ubuntu", "host", OSError("down"))])
        if len(calls) == 2:
            return {"ubuntu": {"exit_status": 0, "stdout": "old-boot\nup 1 day\n", "stderr": ""}}
        return {"ubuntu": {"exit_status": 0, "stdout": "new-boot\nup 2 min\n", "stderr": ""}}

    async def fake_sleep(seconds):
        assert seconds == 5

    monkeypatch.setattr(module, "gather_action", fake_gather)
    monkeypatch.setattr(module.asyncio, "sleep", fake_sleep)
    await module.wait_for_new_boot(hosts, old)

    assert calls[0][0] is Shell
    assert "boot_id" in calls[0][1]["command"]
    assert "ubuntu: up 2 min" in capsys.readouterr().out


async def test_reboot_main_runs_wait_after_expected_disconnect(
    examples, monkeypatch
):
    module = examples["reboot"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    host = SimulatedHost.from_inventory(module.INVENTORY[0])
    host.shell_results["cat /proc/sys/kernel/random/boot_id"] = {
        "exit_status": 0, "stdout": "old-boot\n", "stderr": ""
    }
    monkeypatch.setattr(module, "Host", types.SimpleNamespace(from_inventory=lambda e: host))
    monkeypatch.setattr(sys, "argv", ["reboot.py", "--apply", "--confirm-reboot"])
    calls = []

    async def fake_gather(selected, action, **kwargs):
        calls.append(action)
        if action is Shell and kwargs.get("command") == "reboot":
            raise HostConnectionError([("ubuntu", "host", OSError("reboot"))])
        if action is Shell:
            return {"ubuntu": {"exit_status": 0, "stdout": "old-boot\n", "stderr": ""}}
        return {"ubuntu": None}

    async def fake_wait(hosts, old_boot_ids):
        assert old_boot_ids == {"ubuntu": "old-boot"}

    monkeypatch.setattr(module, "gather_action", fake_gather)
    monkeypatch.setattr(module, "wait_for_new_boot", fake_wait)
    await module.main()
    assert calls == [Shell, Shell, WaitForConnection]


@pytest.mark.parametrize(
    ("family", "operation", "tool"),
    (
        ("Ubuntu", apt.packages, "sudo"),
        ("RedHat", dnf.packages, "sudo"),
        ("Alpine", apk.packages, "doas"),
    ),
)
def test_package_selection_uses_static_family(examples, family, operation, tool):
    module = examples["packages"]
    host = SimulatedHost(name="host", family=family)
    request = drain(module.install_packages, host)[0]
    assert request.func is operation
    assert request.kwargs["packages"] == ("tmux", "vim")
    assert escalation(request) == tool


@pytest.mark.parametrize(
    ("family", "tool"), (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas"))
)
def test_mutating_requests_escalate_with_the_family_tool(examples, family, tool):
    host = SimulatedHost(name="host", family=family, extra={"packages": ("tmux",)})
    deploy = examples["deploy"].deploy(host)
    assert escalation(next(deploy)) == tool
    caddy = examples["caddy"].build_caddy({host.name: ":80 {}"})(host)
    assert [escalation(request) for request in caddy] == [tool, tool]
    smtp = examples["smtp"].build_deploy(host, secrets={"smtp_user": "u", "smtp_password": "p"})
    assert [escalation(request) for request in smtp] == [tool, tool]


def test_host_family_supports_published_014_extra_fallback(examples):
    module = examples["packages"]
    assert module.host_family(SimulatedHost(name="host", family="Ubuntu")) == "Ubuntu"
    assert module.host_family(
        types.SimpleNamespace(family=None, extra={"family": "Alpine"})
    ) == "Alpine"


async def test_packages_converge_on_the_second_simulated_run(examples):
    module = examples["packages"]
    inventory = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    _, first, _ = await run(
        inventory, module.install_packages, host_factory=lambda _: host
    )
    assert any(entry.changed for entry in first.log)
    assert host.apt_packages["tmux"]
    assert host.apt_packages["vim"]
    _, second, _ = await run(
        inventory, module.install_packages, host_factory=lambda _: host
    )
    assert all(not entry.changed for entry in second.log)


async def test_facts_gather_typed_values_and_close_hosts(
    examples, monkeypatch, capsys
):
    module = examples["facts"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    host = SimulatedHost.from_inventory(module.INVENTORY[0])
    host.shell_results[module.REBOOT_REQUIRED_COMMAND] = {
        "exit_status": 0, "stdout": "yes\n", "stderr": ""
    }
    monkeypatch.setattr(module, "Host", types.SimpleNamespace(from_inventory=lambda e: host))
    gathered = []

    async def fake_gather_fact(hosts, fact, *args):
        gathered.append((fact, args))
        if fact is apt.DebPackage:
            return {host.name: {"version": "9.1"}}
        if fact is server.KernelVersion:
            return {host.name: "6.8.0"}
        return {host.name: "Ubuntu"}

    monkeypatch.setattr(module, "gather_fact", fake_gather_fact)
    await module.main()
    assert gathered == [
        (apt.DebPackage, ("vim",)),
        (server.KernelVersion, ()),
        (server.LinuxName, ()),
    ]
    output = capsys.readouterr().out
    assert "ubuntu: Ubuntu, kernel 6.8.0, vim 9.1" in output
    assert "reboot required: yes" in output


async def test_facts_gather_the_package_fact_per_family(examples, monkeypatch):
    module = examples["facts"]
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "r", "family": "RedHat", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
    ]
    hosts = [SimulatedHost.from_inventory(entry) for entry in inventory]
    calls = []

    async def fake_gather_fact(selected, fact, *args):
        calls.append((tuple(host.name for host in selected), fact, args))
        return {host.name: {"version": "9.1"} for host in selected}

    monkeypatch.setattr(module, "gather_fact", fake_gather_fact)
    versions = await module.gather_vim_versions(hosts)

    # One package-fact call per family group, and the family's own fact class.
    assert sorted(calls) == sorted(
        [
            (("u",), apt.DebPackage, ("vim",)),
            (("r",), dnf.RpmPackage, ("vim",)),
            (("a",), apk.ApkPackage, ("vim",)),
        ]
    )
    assert set(versions) == {"u", "r", "a"}


def test_inventory_data_preserves_tuples_and_tag_precedence(examples):
    module = examples["inventory_data"]
    for inventory in (module.INVENTORY, module.TAG_INVENTORY, module.WEBSERVERS):
        validate_inventory(inventory)
        for entry in inventory:
            assert entry["family"] == "Ubuntu"
            assert entry["connection"]["address"] == entry["host"]

    assert module.INVENTORY[1]["packages"] == ("tmux",)
    assert module.TAG_INVENTORY[0]["packages"] == ("tmux", "vim")
    assert module.TAG_INVENTORY[1]["packages"] == ("tmux",)
    assert module.TAG_INVENTORY[-1]["packages"] == ("git",)
    assert module.WEBSERVERS[0]["welcome_message"] == "Hello world!"


def test_deploy_guards_and_host_package_requests_are_hashable(examples):
    module = examples["deploy"]
    host = SimulatedHost(
        name="server",
        family="Ubuntu",
        tags=["servers"],
        extra={"packages": ("tmux",)},
    )
    assert module.is_server(host)
    guarded = drain(module.server_packages, host)[0]
    assert guarded.when == (module.is_server,)
    assert not module.is_server(SimulatedHost(name="pc", family="Ubuntu"))
    request = drain(module.host_packages, host)[0]
    assert request.kwargs["packages"] == ("tmux",)
    assert request.func is apt.packages
    assert request.sudo.elevates()


def test_caddy_rendering_quotes_messages_and_builds_both_requests(examples, host):
    module = examples["caddy"]
    rendered = module.render_caddyfile('hello "world"\n')
    assert 'respond "hello \\"world\\"\\n"' in rendered
    requests = drain(module.build_caddy({host.name: rendered}), host)
    assert [request.func for request in requests] == [apt.packages, files.install]
    assert requests[1].kwargs["content"] == rendered
    assert requests[1].kwargs["dest"] == "/etc/caddy/Caddyfile"
    assert all(request.sudo.elevates() for request in requests)


def test_caddy_restart_only_targets_frozen_changed_hosts(examples, host):
    module = examples["caddy"]
    restart = module.build_restart(frozenset({host.name}), daemon_reload=True)
    request = drain(restart, host)[0]
    assert request.func is systemd.service
    assert request.kwargs["service"] == "caddy"
    assert request.kwargs["restarted"] is True
    assert request.kwargs["daemon_reload"] is True
    assert list(module.build_restart(frozenset())(host)) == []


async def test_caddy_main_reads_change_outcome_between_complete_runs(
    examples, monkeypatch
):
    module = examples["caddy"]
    report = ApplyReport([
        LogEntry(host="ubuntu", name="Write Caddyfile", changed=True, reason="test"),
        LogEntry(host="ubuntu", name="Other", changed=True, reason="test"),
    ])
    calls = []

    async def fake_execute(deploy, *, apply_changes):
        calls.append(("execute", apply_changes))
        return report if apply_changes else None

    async def fake_run(inventory, deploy):
        calls.append(("restart", list(deploy(SimulatedHost(name="ubuntu", family="Ubuntu")))))
        return {}, ApplyReport(), []

    monkeypatch.setattr(module, "parse_apply_flag", lambda doc: True)
    monkeypatch.setattr(module, "execute", fake_execute)
    monkeypatch.setattr(module, "run", fake_run)
    await module.main()
    assert calls[0] == ("execute", True)
    assert calls[1][0] == "restart"
    assert [request.name for request in calls[1][1]] == ["Restart Caddy"]


def test_conditional_factory_and_change_barrier_use_frozen_sets(examples, host):
    module = examples["conditional"]
    deploy = module.build_debian_deploy(frozenset({host.name}))
    request = drain(deploy, host)[0]
    assert request.func is apt.packages
    assert request.kwargs["packages"] == ("build-essential",)
    assert list(module.build_debian_deploy(frozenset())(host)) == []

    report = ApplyReport([
        LogEntry(host="ubuntu", name="Write Caddyfile", changed=True, reason="test"),
        LogEntry(host="other", name="Unrelated", changed=True, reason="test"),
        LogEntry(host="third", name="Write Caddyfile", changed=False, reason="test"),
    ])
    assert module.changed_from_report(
        report, frozenset({"Write Caddyfile"})
    ) == frozenset({"ubuntu"})


async def test_conditional_main_gathers_facts_before_building_the_deploy(
    examples, monkeypatch
):
    module = examples["conditional"]
    monkeypatch.setattr(module, "INVENTORY", STAND_IN_INVENTORY)
    host = SimulatedHost.from_inventory(module.INVENTORY[0])
    monkeypatch.setattr(module, "Host", types.SimpleNamespace(from_inventory=lambda e: host))
    calls = []

    async def fake_gather_fact(hosts, fact):
        assert fact is server.LinuxName
        calls.append("fact")
        return {host.name: "Ubuntu"}

    async def fake_execute(deploy, *, apply_changes):
        calls.append("execute")
        assert apply_changes is False
        assert len(drain(deploy, host)) == 1

    monkeypatch.setattr(module, "gather_fact", fake_gather_fact)
    monkeypatch.setattr(module, "execute", fake_execute)
    monkeypatch.setattr(module, "parse_apply_flag", lambda doc: False)
    await module.main()
    assert calls == ["fact", "execute"]


def test_sops_loader_invokes_the_control_side_decrypt_command(examples, monkeypatch):
    module = examples["app_secrets"]
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout='{"smtp_user":"u","smtp_password":"p"}')

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    secrets = module.load_secrets(Path("/tmp/encrypted.json"))
    assert secrets == {"smtp_user": "u", "smtp_password": "p"}
    assert calls[0][0] == [
        "sops", "--decrypt", "--output-type", "json", "/tmp/encrypted.json"
    ]
    assert calls[0][1] == {
        "check": True, "capture_output": True, "text": True
    }


def test_smtp_requests_install_and_protect_secret_content(examples, host):
    module = examples["smtp"]
    secrets = {"smtp_user": "u", "smtp_password": "p"}
    requests = drain(module.build_deploy, host, secrets=secrets)
    assert [request.func for request in requests] == [files.install, files.file]
    assert requests[0].kwargs["content"] == "SMTP_USER=u\nSMTP_PASSWORD=p\n"
    assert requests[0].kwargs["mode"] == "0600"
    assert requests[1].kwargs["mode"] == "0600"
    assert all(request.sudo.elevates() for request in requests)


async def test_smtp_converges_and_repairs_permissions_without_logging_secrets(
    examples, capsys
):
    module = examples["smtp"]
    secrets = {"smtp_user": "private-user", "smtp_password": "private-password"}
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    deploy = lambda host: module.build_deploy(host, secrets)

    _, first, _ = await run(inventory, deploy, host_factory=lambda _: host)
    assert [entry.changed for entry in first.log] == [True, False]
    assert host.remote_files["/etc/reemote-smtp.env"] == (
        b"SMTP_USER=private-user\nSMTP_PASSWORD=private-password\n"
    )
    assert host.file_stats["/etc/reemote-smtp.env"]["mode"] == 600

    host.file_stats["/etc/reemote-smtp.env"]["mode"] = 644
    _, second, _ = await run(inventory, deploy, host_factory=lambda _: host)
    assert [entry.changed for entry in second.log] == [False, True]
    assert host.file_stats["/etc/reemote-smtp.env"]["mode"] == 600
    _, third, _ = await run(inventory, deploy, host_factory=lambda _: host)
    assert all(not entry.changed for entry in third.log)
    assert "private-password" not in capsys.readouterr().out


def test_article_index_follows_inventory_and_nav_links_linux():
    text = ARTICLE.read_text(encoding="utf-8")
    assert text.index("## Creating an Inventory File") < text.index(
        "## Runnable examples for every inventory host"
    )
    index = section(text, "## Runnable examples for every inventory host")
    assert "git clone https://github.com/kimjarvis/reemote.git" in index
    assert "--apply" in index
    assert "--confirm-reboot" in index
    assert ("Configuration Management", "articles/linux.md") in nav_entries()
