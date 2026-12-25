# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example in the pam_u2f article."""

import ast
import asyncio
import importlib
import json
import re
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from reemote import Host, OperationRequest, changed_hosts, run, validate_inventory
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "pam_u2f"
ARTICLE = REPO_ROOT / "docs" / "articles" / "pam_u2f.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
BASH_FENCE = re.compile(r"```bash\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)

EXAMPLE_NAMES = (
    "pam_u2f_article_common",
    "install_u2f",
    "configure_global",
    "sync_mappings",
    "enable_sudo",
    "enable_sshd",
    "exempt_accounts",
    "restart_sshd",
    "inspect_u2f",
    "rollback",
    "deploy_2fa",
)

# A plausible Ubuntu PAM stack, matching the shape the pam_u2f module's own
# tests seed for enable_pam_u2f_service (the file must already exist).
PAM_STACK = "@include common-auth\n@include common-account\n@include common-session\n"
SSHD_CONFIG = "# override me\n"


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]

@pytest.fixture(scope="module")
def examples():
    """Import the real sibling scripts without reusing another article's modules."""
    saved = {name: sys.modules.get(name) for name in EXAMPLE_NAMES}
    for name in EXAMPLE_NAMES:
        sys.modules.pop(name, None)
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        return {name: importlib.import_module(name) for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.fixture(params=("Ubuntu", "RedHat", "Alpine"))
def host(request) -> SimulatedHost:
    return SimulatedHost(name=f"host-{request.param.lower()}", family=request.param)


@pytest.fixture
def ubuntu_host() -> SimulatedHost:
    return SimulatedHost(name="ubuntu", family="Ubuntu")


def escalation(request) -> str:
    """The escalation tool a built request carries, in privilege_kwargs order."""
    return next(
        (tool for tool in ("doas", "sudo", "su") if getattr(request, tool).elevates()),
        "",
    )


def drain(factory, host: Host, **kwargs) -> list[OperationRequest]:
    requests = list(factory(host, **kwargs))
    assert requests, f"{factory.__name__} built no requests"
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def entry_names(report) -> list[str]:
    return [entry.name for entry in report.log]


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def bash_block_containing(text: str, marker: str) -> str:
    matches = [block for block in BASH_FENCE.findall(text) if marker in block]
    assert len(matches) == 1, marker
    return matches[0]


def python_commands(block: str) -> list[str]:
    return [line for line in block.splitlines() if line.startswith("uv run python ")]


def script_stem(command: str) -> str:
    """The script name a documented ``uv run python <path>`` command points at."""
    return Path(command.partition(" python ")[2].split()[0]).stem


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"pam_u2f.md:{name}")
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


async def apply(host: SimulatedHost, deploy, **kwargs):
    inventory = [{"host": host.name, "family": host.family, "connection": {}}]
    _, report, _ = await run(
        inventory, deploy, host_factory=lambda _entry: host, **kwargs
    )
    assert report is not None
    return report


def seed_file(host: SimulatedHost, path: str, content: str, mode: int) -> None:
    host.remote_files[path] = content.encode()
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": mode,
        "size": len(content.encode()),
    }


def test_canonical_section_is_copied_verbatim_from_alpine():
    heading = "## Try the canonical example first"
    bridge = (
        "Unlike the throwaway-container quickstart, the migration examples below reuse "
        "the same Ubuntu, RedHat and Alpine hosts, so repeated runs demonstrate "
        "convergence against persistent host state."
    )
    text = ARTICLE.read_text(encoding="utf-8")
    canonical = section(ALPINE_ARTICLE.read_text(encoding="utf-8"), heading).strip()
    copied = section(text, heading).strip()

    assert copied == f"{canonical}\n\n{bridge}"
    assert text.startswith("# How to use Python to set up two factor authentication\n")
    opening = text.split("## Try the canonical example first", 1)[0]
    assert "`pam_u2f` is Yubico's PAM module" in opening
    assert "Reemote is a pure-Python" in opening


async def test_canonical_example_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "pam_u2f_canonical_hello")
    real_run = module.run

    async def simulated_run(inventory, deploy, *, dry=False):
        return await real_run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()

    output = capsys.readouterr().out
    assert "demo0: Write a greeting" in output
    assert "demo1: Record the host name" in output
    assert "== Dry run ==" in output
    assert "== Applied ==" in output


def test_every_article_python_fence_matches_its_runnable_example(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(blocks) == len(EXAMPLE_NAMES)
    for block in blocks:
        ast.parse(block, filename="pam_u2f.md")

    text = ARTICLE.read_text(encoding="utf-8")
    for name in tuple(examples):
        if name == "pam_u2f_article_common":
            continue
        source = (EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8").strip()
        matching = [
            block.split("\n", 1)[1] for block in blocks if block.startswith(f"# {name}.py\n")
        ]
        assert matching == [source], name
        assert f"[`{name}.py`]" in text, name
        assert f"examples/articles/pam_u2f/{name}.py" in text, name
        tree = ast.parse(source)
        assert any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
            for node in tree.body
        ), name


def test_example_names_do_not_shadow_standard_library_modules(examples):
    for name in examples:
        assert name not in sys.stdlib_module_names, name


# The two PAM rows carry the article's per-host ``when`` guard; no other request does.
GUARDED_REQUESTS = {
    "Require U2F for sudo": "can_protect_sudo",
    "Require U2F for sshd": "can_protect_sshd",
}


@pytest.fixture(autouse=True)
def unfilled_guard_snapshots(examples):
    """Start each test with the PAM probe unanswered.

    ``SERVICE_FILES``/``MODULE`` are module-level snapshots a live run fills over
    SSH before planning, so tests have to begin with them empty -- the offline state
    where every guard refuses -- and mark the hosts they mean to protect.
    """
    common = examples["pam_u2f_article_common"]
    common.SERVICE_FILES.clear()
    common.MODULE.clear()
    yield


def mark_ready(examples, host: SimulatedHost, *services: str, module: bool = True) -> None:
    """Record what ``capture_services`` would have probed, without opening SSH."""
    common = examples["pam_u2f_article_common"]
    for service in services:
        common.SERVICE_FILES.setdefault(service, {})[host.name] = True
    if module:
        common.MODULE[host.name] = True


def test_real_host_cli_examples_start_without_connecting(examples):
    for name in EXAMPLE_NAMES:
        if name in {"pam_u2f_article_common", "inspect_u2f"}:
            continue
        completed = subprocess.run(
            [sys.executable, str(EXAMPLE_DIR / f"{name}.py"), "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert "usage:" in completed.stdout


def test_article_inventory_validates_and_loads_every_host(examples):
    inventory = json.loads(JSON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.name == "ubuntu"
    assert host.family == "Ubuntu"

    common = examples["pam_u2f_article_common"]
    # The loader keeps every family -- every script shares the common roster.
    for name, module in examples.items():
        if hasattr(module, "INVENTORY"):
            assert module.INVENTORY is common.INVENTORY, name
    assert common.BECOME_METHODS == {
        "Ubuntu": "sudo",
        "RedHat": "sudo",
        "Alpine": "doas",
    }


def test_pam_u2f_inventory_loader_keeps_every_family(
    examples, tmp_path, monkeypatch
):
    common = examples["pam_u2f_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    roster = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ]
    path.write_text(json.dumps(roster), encoding="utf-8")
    assert common._load_inventory() == roster
    # An inventory with no hosts is a valid no-op the runners short-circuit.
    path.write_text("[]", encoding="utf-8")
    assert common._load_inventory() == []


@pytest.mark.parametrize(
    "example_name",
    [
        "install_u2f",
        "configure_global",
        "sync_mappings",
        "enable_sudo",
        "enable_sshd",
        "exempt_accounts",
        "rollback",
        "deploy_2fa",
    ],
)
def test_deploys_build_hashable_family_escalating_requests(examples, host, example_name):
    requests = drain(examples[example_name].deploy, host)
    common = examples["pam_u2f_article_common"]
    for request in requests:
        guard = GUARDED_REQUESTS.get(request.name)
        if guard is None:
            assert request.when == (), (example_name, request.name)
        else:
            assert request.when == (getattr(common, guard),), (example_name, request.name)
    assert all(
        escalation(request) == common.BECOME_METHODS[host.family] for request in requests
    )


def test_install_builds_a_single_request(examples, host):
    requests = drain(examples["install_u2f"].deploy, host)
    assert len(requests) == 1
    assert requests[0].name == "Install pam-u2f"


async def test_install_converges(examples, host):
    first = await apply(host, examples["install_u2f"].deploy)
    second = await apply(host, examples["install_u2f"].deploy)
    assert entry_names(first) == ["Install pam-u2f"]
    assert first.log[0].changed
    assert not second.log[0].changed
    assert host.pam_u2f_installed is True


async def test_configure_global_converges(examples, host):
    first = await apply(host, examples["configure_global"].deploy)
    second = await apply(host, examples["configure_global"].deploy)
    assert first.log[0].changed
    assert not second.log[0].changed
    content = host.remote_files["/etc/security/pam_u2f.conf"].decode()
    for name, value in examples["configure_global"].SETTINGS:
        assert f"{name} = {value}" in content
    assert host.file_stats["/etc/security/pam_u2f.conf"]["mode"] == 644


async def test_sync_mappings_converges(examples, host):
    first = await apply(host, examples["sync_mappings"].deploy)
    second = await apply(host, examples["sync_mappings"].deploy)
    assert first.log[0].changed
    assert not second.log[0].changed
    path = examples["sync_mappings"].AUTHFILE
    assert path in host.remote_files
    assert host.file_stats[path]["mode"] == 600
    for user, entries in examples["sync_mappings"].MAPPINGS:
        assert f"{user}:{':'.join(entries)}".encode() in host.remote_files[path]


async def test_enable_sudo_converges(examples, host):
    seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)
    mark_ready(examples, host, "sudo")
    first = await apply(host, examples["enable_sudo"].deploy)
    second = await apply(host, examples["enable_sudo"].deploy)
    assert first.log[0].changed
    assert not second.log[0].changed
    text = host.remote_files["/etc/pam.d/sudo"].decode()
    assert text == PAM_STACK + examples["enable_sudo"].SUDO_RULE + "\n"


async def test_enable_sshd_converges(examples, host):
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK, 644)
    seed_file(host, examples["enable_sshd"].SSHD_CONFIG_PATH, SSHD_CONFIG, 644)
    mark_ready(examples, host, "sshd")

    first = await apply(host, examples["enable_sshd"].deploy)
    second = await apply(host, examples["enable_sshd"].deploy)
    assert entry_names(first) == [
        "Require U2F for sshd",
        "Require key plus second factor in sshd",
    ]
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert (
        host.remote_files["/etc/pam.d/sshd"].decode()
        == PAM_STACK + examples["enable_sshd"].SSHD_RULE + "\n"
    )
    sshd_config = host.remote_files[examples["enable_sshd"].SSHD_CONFIG_PATH].decode()
    assert "AuthenticationMethods publickey,keyboard-interactive" in sshd_config
    assert "KbdInteractiveAuthentication yes" in sshd_config


def test_set_ssh_option_replaces_active_and_commented_directives(examples):
    module = examples["enable_sshd"]
    text = module.set_ssh_option(
        "#AuthenticationMethods publickey\n", "AuthenticationMethods", "publickey,keyboard-interactive"
    )
    assert text == "AuthenticationMethods publickey,keyboard-interactive\n"
    text = module.set_ssh_option(
        "KbdInteractiveAuthentication no\n", "KbdInteractiveAuthentication", "yes"
    )
    assert text == "KbdInteractiveAuthentication yes\n"
    text = module.set_ssh_option(None, "AuthenticationMethods", "publickey")
    assert text == "AuthenticationMethods publickey\n"


def test_skip_exempt_group_inserts_before_the_rule_and_is_idempotent(examples):
    sshd = examples["enable_sshd"]
    exempt = examples["exempt_accounts"]
    with_rule = PAM_STACK + sshd.SSHD_RULE + "\n"
    once = exempt.skip_exempt_group(with_rule)
    lines = once.splitlines()
    assert lines[-2] == exempt.SKIP_LINE
    assert lines[-1] == sshd.SSHD_RULE
    twice = exempt.skip_exempt_group(once)
    assert twice == once
    without_rule = exempt.skip_exempt_group(PAM_STACK)
    assert without_rule == PAM_STACK


async def test_exempt_accounts_converges_after_sshd_rule_is_in_place(examples, host):
    sshd = examples["enable_sshd"]
    exempt = examples["exempt_accounts"]
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK + sshd.SSHD_RULE + "\n", 644)

    first = await apply(host, exempt.deploy)
    second = await apply(host, exempt.deploy)
    assert entry_names(first) == [
        "Ensure the U2F exempt group",
        f"Add {exempt.EXEMPT_SERVICE_ACCOUNT} to {exempt.EXEMPT_GROUP}",
        "Skip the second factor for exempt accounts",
    ]
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert exempt.EXEMPT_GROUP in host.os_groups
    assert exempt.EXEMPT_GROUP in host.os_users[exempt.EXEMPT_SERVICE_ACCOUNT]["groups"]
    text = host.remote_files["/etc/pam.d/sshd"].decode()
    assert text.splitlines()[-2] == exempt.SKIP_LINE
    assert text.splitlines()[-1] == sshd.SSHD_RULE


async def test_restart_sshd_uses_changed_hosts_and_only_restarts_changed(
    examples, ubuntu_host
):
    host = ubuntu_host
    sshd = examples["enable_sshd"]
    restart = examples["restart_sshd"]
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK, 644)
    seed_file(host, sshd.SSHD_CONFIG_PATH, SSHD_CONFIG, 644)
    mark_ready(examples, host, "sshd")

    first = await apply(host, sshd.deploy)
    notified = changed_hosts(first, restart.CHANGED_NAMES)
    assert notified == frozenset({host.name})

    # Converge the second factor, so a fresh run reports no changes to notify.
    await apply(host, sshd.deploy)
    unchanged = await apply(host, sshd.deploy)
    assert changed_hosts(unchanged, restart.CHANGED_NAMES) == frozenset()

    restarted = await apply(host, lambda _host: restart.restart(_host, notified))
    assert entry_names(restarted) == ["Restart sshd"]

    not_restarted = await apply(host, lambda _host: restart.restart(_host, frozenset()))
    assert not_restarted.log == []


def test_restart_sshd_defines_both_runs(examples):
    source = (EXAMPLE_DIR / "restart_sshd.py").read_text(encoding="utf-8")
    # The probe has to precede the preview, or the guard reads an empty snapshot.
    assert source.index('capture_services(("sshd",))') < source.index(
        "await run(INVENTORY, enable_sshd_deploy, dry=True)"
    )
    assert "await run(INVENTORY, enable_sshd_deploy)" in source
    assert "await run(INVENTORY, lambda host: restart(host, notified))" in source


def test_the_pam_rows_probe_the_services_they_guard(examples):
    # Each row names exactly the services whose requests carry a guard, so no row
    # pays for a probe it cannot use and none plans against an unfilled snapshot.
    expected = {
        "enable_sudo.py": 'protects=("sudo",)',
        "enable_sshd.py": 'protects=("sshd",)',
        "deploy_2fa.py": 'protects=("sudo", "sshd")',
    }
    for name, marker in expected.items():
        source = (EXAMPLE_DIR / name).read_text(encoding="utf-8")
        assert marker in source, name
    for name in ("install_u2f.py", "configure_global.py", "sync_mappings.py"):
        source = (EXAMPLE_DIR / name).read_text(encoding="utf-8")
        assert "protects=" not in source, name


async def test_deploy_2fa_composes_every_request_and_converges(examples, host):
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK, 644)
    seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)
    seed_file(host, examples["enable_sshd"].SSHD_CONFIG_PATH, SSHD_CONFIG, 644)
    mark_ready(examples, host, "sudo", "sshd")

    first = await apply(host, examples["deploy_2fa"].deploy)
    second = await apply(host, examples["deploy_2fa"].deploy)
    assert len(first.log) == 9
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)


async def test_rollback_strips_the_article_rules_and_restores_sshd_options(
    examples, host
):
    sshd = examples["enable_sshd"]
    sudo = examples["enable_sudo"]
    exempt = examples["exempt_accounts"]
    rollback = examples["rollback"]

    deployed_sshd_pam = exempt.skip_exempt_group(PAM_STACK + sshd.SSHD_RULE + "\n")
    deployed_sudo_pam = PAM_STACK + sudo.SUDO_RULE + "\n"
    deployed_sshd_config = sshd.require_key_and_second_factor(SSHD_CONFIG)
    seed_file(host, exempt.PAM_SSHD_PATH, deployed_sshd_pam, 644)
    seed_file(host, rollback.PAM_SSHD_PATH, deployed_sshd_pam, 644)
    seed_file(host, rollback.PAM_SUDO_PATH, deployed_sudo_pam, 644)
    seed_file(host, sshd.SSHD_CONFIG_PATH, deployed_sshd_config, 644)

    first = await apply(host, rollback.deploy)
    second = await apply(host, rollback.deploy)
    assert entry_names(first) == [
        "Strip U2F rule from sshd PAM stack",
        "Strip U2F rule from sudo PAM stack",
        "Restore sshd authentication options",
    ]
    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert host.remote_files[exempt.PAM_SSHD_PATH].decode() == PAM_STACK
    assert host.remote_files[rollback.PAM_SUDO_PATH].decode() == PAM_STACK
    sshd_config = host.remote_files[sshd.SSHD_CONFIG_PATH].decode()
    assert "AuthenticationMethods publickey\n" in sshd_config
    assert "KbdInteractiveAuthentication no\n" in sshd_config


def test_documented_order_matches_the_deploy_sequence(examples):
    text = ARTICLE.read_text(encoding="utf-8")
    block = bash_block_containing(text, "install_u2f.py --apply")
    commands = python_commands(block)
    assert [script_stem(command) for command in commands] == [
        "install_u2f",
        "configure_global",
        "sync_mappings",
        "enable_sudo",
        "enable_sshd",
        "exempt_accounts",
        "inspect_u2f",
    ]
    assert all("--apply" in command for command in commands[:-1])
    assert "--apply" not in commands[-1]


async def test_documented_order_replays_converged_state_without_changes(examples, host):
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK, 644)
    seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)
    seed_file(host, examples["enable_sshd"].SSHD_CONFIG_PATH, SSHD_CONFIG, 644)
    mark_ready(examples, host, "sudo", "sshd")

    factories = (
        examples["install_u2f"].deploy,
        examples["configure_global"].deploy,
        examples["sync_mappings"].deploy,
        examples["enable_sudo"].deploy,
        examples["enable_sshd"].deploy,
        examples["exempt_accounts"].deploy,
    )
    for factory in factories:
        await apply(host, factory)

    before_files = dict(host.remote_files)
    before_stats = {path: dict(info) for path, info in host.file_stats.items() if isinstance(info, dict)}
    before_groups = list(host.os_groups)
    before_users = {user: dict(info) for user, info in host.os_users.items()}

    for factory in factories:
        report = await apply(host, factory)
        assert not any(entry.changed for entry in report.log), factory

    assert host.remote_files == before_files
    assert {
        path: dict(info) for path, info in host.file_stats.items() if isinstance(info, dict)
    } == before_stats
    assert host.os_groups == before_groups
    assert {user: dict(info) for user, info in host.os_users.items()} == before_users


def test_converged_deploy_plans_no_changes(examples, host):
    async def scenario():
        await apply(host, examples["install_u2f"].deploy)
        inventory = [{"host": host.name, "family": host.family, "connection": {}}]
        plans, report, _ = await run(
            inventory, examples["install_u2f"].deploy, dry=True, host_factory=lambda _entry: host
        )
        assert report is None
        assert all(not planned.changed for planned in plans[host.name])

    asyncio.run(scenario())


async def test_widened_examples_run_on_every_supported_family(examples):
    # The Ubuntu-only ``when`` guard is gone: a RedHat and an Alpine host now
    # converge the same PAM requests rather than skipping them outright. The
    # per-host snapshot guard stays orthogonal -- it refuses only a host whose
    # service file or module is missing, which this inventory does not have.
    for family in ("RedHat", "Alpine"):
        host = SimulatedHost(name=f"host-{family.lower()}", family=family)
        seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)
        mark_ready(examples, host, "sudo")
        first = await apply(host, examples["enable_sudo"].deploy)
        assert first.log[0].changed, family
        second = await apply(host, examples["enable_sudo"].deploy)
        assert not second.log[0].changed, family


async def test_a_host_the_probe_refuses_is_skipped_not_failed(examples, host):
    """The library's missing-stack raise becomes a planned skip behind ``when=``."""
    common = examples["pam_u2f_article_common"]
    sudo = examples["enable_sudo"]
    seed_file(host, "/etc/pam.d/sudo", PAM_STACK, 644)

    # Nothing probed -- the offline state -- so the guard reads the host as unready.
    assert common.can_protect_sudo(host) is False
    unprobed = await apply(host, sudo.deploy)
    assert unprobed.log[0].skipped is True
    assert not unprobed.log[0].changed
    assert host.remote_files["/etc/pam.d/sudo"].decode() == PAM_STACK

    # The stack exists but pam_u2f.so does not: the rule would deny sudo, so still
    # skipped, and the untouched file is the whole point of the guard.
    mark_ready(examples, host, "sudo", module=False)
    assert common.can_protect_sudo(host) is False
    assert (await apply(host, sudo.deploy)).log[0].skipped is True
    assert host.remote_files["/etc/pam.d/sudo"].decode() == PAM_STACK

    # Both snapshots answer, and the row behaves like the converging test above.
    mark_ready(examples, host, "sudo")
    assert common.can_protect_sudo(host) is True
    first = await apply(host, sudo.deploy)
    assert first.log[0].changed and not first.log[0].skipped
    assert not (await apply(host, sudo.deploy)).log[0].changed
    assert (
        host.remote_files["/etc/pam.d/sudo"].decode()
        == PAM_STACK + sudo.SUDO_RULE + "\n"
    )


async def test_the_sshd_guard_covers_only_the_pam_request(examples, host):
    """Editing sshd_config needs neither the service file nor the module."""
    common = examples["pam_u2f_article_common"]
    sshd = examples["enable_sshd"]
    seed_file(host, "/etc/pam.d/sshd", PAM_STACK, 644)
    seed_file(host, sshd.SSHD_CONFIG_PATH, SSHD_CONFIG, 644)

    report = await apply(host, sshd.deploy)
    assert entry_names(report) == [
        "Require U2F for sshd",
        "Require key plus second factor in sshd",
    ]
    assert report.log[0].skipped is True
    assert report.log[1].skipped is False and report.log[1].changed
    sshd_config = host.remote_files[sshd.SSHD_CONFIG_PATH].decode()
    assert "AuthenticationMethods publickey,keyboard-interactive" in sshd_config
    assert host.remote_files["/etc/pam.d/sshd"].decode() == PAM_STACK
    assert common.can_protect_sshd(host) is False


async def test_capture_services_fills_the_snapshots_and_closes(
    examples, monkeypatch, capsys
):
    from reemote import FileExists, PamU2fInstalled

    common = examples["pam_u2f_article_common"]
    probed = SimulatedHost(name="ubuntu", family="Ubuntu")
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    monkeypatch.setattr(
        common, "Host", SimpleNamespace(from_inventory=lambda _entry: probed)
    )

    async def fake_gather(hosts, request, *args, **kwargs):
        if request is PamU2fInstalled:
            return {host.name: True for host in hosts}
        assert request is FileExists
        # Only the sudo stack exists, the state an Alpine host is really in.
        return {host.name: args[0] == "/etc/pam.d/sudo" for host in hosts}

    monkeypatch.setattr(common, "gather_fact", fake_gather)
    aclose = AsyncMock(wraps=probed.aclose)
    monkeypatch.setattr(probed, "aclose", aclose)

    await common.capture_services(("sudo", "sshd"))

    assert aclose.await_count == 1
    assert common.can_protect_sudo(probed) is True
    assert common.can_protect_sshd(probed) is False
    output = capsys.readouterr().out
    assert '"module": true' in output
    assert "== Skipped (no /etc/pam.d/sshd): ubuntu ==" in output
    assert "== Skipped (no pam_u2f.so)" not in output


def test_restart_sshd_skips_the_openrc_alpine_hosts(examples):
    common = examples["pam_u2f_article_common"]
    alpine = SimulatedHost(name="alpine", family="Alpine")
    (request,) = drain(
        examples["restart_sshd"].restart, alpine, notified=frozenset({alpine.name})
    )
    assert request.when == (common.is_systemd_host,)
    assert common.is_systemd_host(alpine) is False
    assert common.is_systemd_host(SimulatedHost(name="alma", family="RedHat")) is True


async def test_inspect_gathers_facts_and_closes_connections(examples, monkeypatch, capsys):
    from reemote import PamServiceU2fRule, PamU2fConfig, PamU2fInstalled, PamU2fMappings

    inspected = SimulatedHost(name="ubuntu", family="Ubuntu", pam_u2f_installed=True)
    monkeypatch.setattr(examples["inspect_u2f"], "INVENTORY", STAND_IN_INVENTORY)
    monkeypatch.setattr(
        examples["inspect_u2f"],
        "Host",
        SimpleNamespace(from_inventory=lambda _entry: inspected),
    )

    async def fake_gather(hosts, request, *args, **kwargs):
        if request is PamU2fInstalled:
            return {host.name: getattr(host, "pam_u2f_installed", False) for host in hosts}
        if request is PamU2fConfig:
            return {host.name: {"cue": ""} for host in hosts}
        if request is PamU2fMappings:
            return {host.name: {"alice": ["key,handle,1,"]} for host in hosts}
        assert request is PamServiceU2fRule
        return {host.name: args[0] == "sshd" for host in hosts}

    monkeypatch.setattr(examples["inspect_u2f"], "gather_fact", fake_gather)
    aclose = AsyncMock(wraps=inspected.aclose)
    monkeypatch.setattr(inspected, "aclose", aclose)

    await examples["inspect_u2f"].main()

    output = capsys.readouterr().out
    assert "installed: True" in output
    assert '"cue": ""' in output
    assert '"alice"' in output
    assert "rule sshd: True" in output
    assert "rule sudo: False" in output
    assert aclose.await_count == 1


def test_article_links_point_to_existing_docs_paths():
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\]\((\.\./[^)]+\.md)\)", text):
        assert (ARTICLE.parent / target).resolve().exists(), target


def test_article_describes_the_module():
    text = ARTICLE.read_text(encoding="utf-8")
    assert "[pam_u2f module reference](https://reemote.org/modules/pam_u2f/)" in text
    assert "https://github.com/kimjarvis/reemote/tree/main/examples/articles/pam_u2f/" in text
    for row in (
        "install_pam_u2f",
        "configure_pam_u2f",
        "sync_u2f_mappings",
        "enable_pam_u2f_service",
    ):
        assert row in text
    assert "changed_hosts" in text


def test_article_ends_with_a_summary_and_references():
    text = ARTICLE.read_text(encoding="utf-8")
    assert "## Implementation summary" in text
    assert "## References" in text
    assert "### Reemote" in text
    assert "https://developers.yubico.com/pam-u2f/" in text


def test_article_has_no_ansible_references():
    text = ARTICLE.read_text(encoding="utf-8")
    lowered = text.lower()
    for phrase in ("pip install ansible", "ansible.builtin", "community.general", "ansible-playbook"):
        assert phrase not in lowered
    assert "Ansible" not in text  # the article is standalone Python documentation


def test_article_is_in_zensical_navigation():
    assert ("PAM U2F", "articles/pam_u2f.md") in nav_entries()
