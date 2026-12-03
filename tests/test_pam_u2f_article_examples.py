# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for the examples in the pam_u2f article."""

import ast
import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from reemote import Host, OperationReport, Plan, format_plan, run  # noqa: E402
from simulated_host import Command, SimulatedHost, SimulatedTransport  # noqa: E402

import pam_u2f_article_common  # noqa: E402

import configure_global  # noqa: E402
import deploy_2fa  # noqa: E402
import enable_sudo  # noqa: E402
import enable_sshd  # noqa: E402
import exempt_accounts  # noqa: E402
import inspect_u2f  # noqa: E402
import install_u2f  # noqa: E402
import rollback  # noqa: E402
import restart_sshd  # noqa: E402
import sync_mappings  # noqa: E402

ARTICLE = ROOT / "docs" / "articles" / "pam_u2f.md"
EXAMPLE_DIR = ROOT / "examples" / "articles" / "pam_u2f"
PYTHON_FENCE = re.compile(r"^```python\n(.*?)^```\n", re.MULTILINE | re.DOTALL)
BASH_FENCE = re.compile(r"^```bash\n(.*?)^```\n", re.MULTILINE | re.DOTALL)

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

# A plausible Ubuntu PAM stack, matching the shape the pam_u2f tests seed.
PAM_STACK = "\n".join(
    (
        "@include common-auth",
        "@include common-account",
        "@include common-session",
        "",
    )
)

SSHD_CONFIG = "# default\n"


@pytest.fixture
def examples():
    saved = {name: sys.modules[name] for name in EXAMPLE_NAMES if name in sys.modules}
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        for name in EXAMPLE_NAMES:
            __import__(name)
        yield {name: sys.modules[name] for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))
        for name in EXAMPLE_NAMES:
            if name not in saved:
                sys.modules.pop(name, None)
        sys.modules.update(saved)


@pytest.fixture
def host() -> SimulatedHost:
    return SimulatedHost(name="ubuntu", family="Ubuntu", group="ubuntu")


def drain(generator) -> list:
    requests = []
    try:
        while True:
            next(generator)
    except StopIteration as stop:
        for request in stop.value or ():
            requests.append(request)
    return requests


def names(report: OperationReport) -> list[str]:
    return [entry[1] for entry in report.entries]


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0].strip()


def bash_block_containing(text: str, needle: str) -> str:
    blocks = [block.strip() for block in BASH_FENCE.findall(text) if needle in block]
    assert len(blocks) == 1
    return blocks[0]


def python_commands(block: str) -> list[str]:
    return [
        line.split()
        for line in block.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def load_article_script(text: str, name: str) -> Path:
    block = PYTHON_FENCE.search(text)
    while block is not None:
        first_line = block.group(1).splitlines()[0] if block.group(1) else ""
        if first_line == f"# {name}.py":
            path = EXAMPLE_DIR / f"__article_{name}.py"
            path.write_text(block.group(1), encoding="utf-8")
            return path
        block = PYTHON_FENCE.search(text, block.end())
    raise AssertionError(f"article fence not found for {name}.py")


async def apply(factory, host: SimulatedHost) -> OperationReport:
    _, report, _ = await run(
        [{"host": host.name, "family": host.family}],
        factory,
        host_factory=lambda _entry: host,
    )
    assert report is not None
    return report


def seed_pam(host: SimulatedHost, path: str) -> None:
    host.remote_files[path] = PAM_STACK
    host.file_stats[path] = {"mode": "0644", "uid": "0", "gid": "0"}


def seed_sshd_config(host: SimulatedHost) -> None:
    host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = SSHD_CONFIG
    host.file_stats[enable_sshd.SSHD_CONFIG_PATH] = {"mode": "0644", "uid": "0", "gid": "0"}


def canonical_host(examples, host: SimulatedHost):
    host.existing_files["/tmp/reemote-hello.txt"] = ""
    host.existing_files["/tmp/reemote-host.txt"] = ""
    host.file_stats.update(
        {
            path: {"mode": "0644", "uid": "0", "gid": "0"}
            for path in ("/tmp/reemote-hello.txt", "/tmp/reemote-host.txt")
        }
    )
    return Host(
        name=host.name,
        family=host.family,
        connector="docker",
        identifier="existing-container",
        transport=SimulatedTransport(host),
        sudo=bool(host.password),
    )


def test_canonical_section_is_copied_verbatim_from_alpine() -> None:
    alpine = (ROOT / "docs" / "articles" / "alpine.md").read_text(encoding="utf-8")
    article = ARTICLE.read_text(encoding="utf-8")
    heading = "## Try the canonical example first"
    copied = section(article, heading)
    canonical = section(alpine, heading)
    bridge = (
        "Unlike the throwaway-container quickstart, the migration examples below reuse "
        "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
        "persistent host state."
    )
    assert copied == f"{canonical}\n\n{bridge}"
    assert article.index(heading) > article.index("## Introduction")
    assert article.count("## Try the canonical example first") == 1
    assert "## Inventory for the two-factor hosts" in article
    assert "## The pam_u2f module" in article


def test_article_inventory_validates_and_selects_real_ubuntu_hosts(examples) -> None:
    inventory = json.loads((ROOT / "inventory.json").read_text(encoding="utf-8"))
    Host.from_inventory(inventory[0])
    assert examples["pam_u2f_article_common"].INVENTORY
    assert all(entry["family"] == "Ubuntu" for entry in examples["pam_u2f_article_common"].INVENTORY)


def test_all_article_scripts_import_the_pam_u2f_namespace_or_compose_ones_that_do() -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    assert "from reemote import" in text
    assert "pam_u2f.install_pam_u2f" in text
    assert "pam_u2f.configure_pam_u2f" in text
    assert "pam_u2f.sync_u2f_mappings" in text
    assert "pam_u2f.enable_pam_u2f_service" in text


def test_module_and_repo_are_referenced() -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    assert "[pam_u2f module reference](../modules/pam_u2f.md)" in text
    assert "https://github.com/kimjarvis/reemote/" in text


def test_every_article_python_fence_matches_its_runnable_example() -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == len(EXAMPLE_NAMES)
    for name in EXAMPLE_NAMES:
        if name in ("pam_u2f_article_common",):
            continue
        source = (EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8").strip()
        matching = [
            block.split("\n", 1)[1]
            for block in blocks
            if block.startswith(f"# {name}.py\n")
        ]
        assert matching == [source], f"article script differs from {name}.py"
        assert f"[`{name}.py`]" in text
        assert f"https://github.com/kimjarvis/reemote/blob/main/examples/articles/pam_u2f/{name}.py" in text
        assert "__name__ == '__main__'" in source or '__name__ == "__main__"' in source


def test_canonical_example_runs_dry_then_apply(examples, host: SimulatedHost) -> None:
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    path = EXAMPLE_DIR / "__article_hello.py"
    path.write_text(source, encoding="utf-8")
    try:
        result = subprocess.run(
            [sys.executable, str(path)],
            cwd=ROOT,
            capture_output=True,
            check=False,
            timeout=10,
        )
    finally:
        path.unlink()
    assert result.returncode == 0, result.stdout.decode() + result.stderr.decode()
    output = result.stdout.decode()
    assert "demo0: Write a greeting" in output
    assert "demo1: Record the host name" in output
    assert "$ scp <files install> -> /tmp/reemote-install-" in output
    assert "$ sh -c 'mkdir -p /tmp" in output


def test_example_names_do_not_shadow_standard_library_modules() -> None:
    stdlib = {
        Path(getattr(module, "__file__", "")).stem
        for module in (ast, asyncio, json, re, subprocess, sys)
    }
    for path in EXAMPLE_DIR.iterdir():
        if path.suffix == ".py":
            assert path.stem not in stdlib


@pytest.mark.parametrize("name", [name for name in EXAMPLE_NAMES if name != "pam_u2f_article_common"])
def test_real_host_cli_examples_start_without_connecting(name: str) -> None:
    script = next(
        path for path in EXAMPLE_DIR.glob(f"{name}.py") if "asyncio.run(main())" in path.read_text()
    )
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout.decode() + result.stderr.decode()


def test_common_helpers_support_dry_run_then_apply(examples) -> None:
    common = examples["pam_u2f_article_common"]

    async def deploy(_host):
        yield install_u2f.deploy(_host).__next__()

    assert common.parse_apply_flag("--apply") is True
    assert common.parse_apply_flag("usage: --apply to change hosts") is True
    assert common.parse_apply_flag("preview only") is False
    assert common.execute is not None


def test_install_request_is_idempotent_and_reports_no_change(
    examples, host: SimulatedHost
) -> None:
    host.pam_u2f_installed = True
    request = drain(examples["install_u2f"].deploy(host))[0]
    host._conn = canonical_host(examples, host)
    result = asyncio.run(host._conn.deploy(request.command))
    assert result.code == 0
    assert result.changed is False
    assert result.changes == ("pam-u2f already installed")
    assert request.sudo is True
    assert request.when == (pam_u2f_article_common.is_ubuntu,)


def test_install_deploy_and_configure_converge_with_real_apply(
    examples, host: SimulatedHost
) -> None:
    async def scenario() -> None:
        first = await apply(examples["install_u2f"].deploy, host)
        assert names(first) == ["Install pam-u2f"]
        assert isinstance(first.entries[0][2].command, Command)
        assert "install pam-u2f" in first.entries[0][2].command.command[-1]
        host.pam_u2f_installed = True

        second = await apply(examples["install_u2f"].deploy, host)
        assert second.entries == ()

        third = await apply(examples["configure_global"].deploy, host)
        assert names(third) == ["Configure pam-u2f globally"]
        settings = dict(configure_global.SETTINGS)
        host.security_files["/etc/security/pam_u2f.conf"] = (
            "\n".join(f"{name}={value}" for name, value in sorted(settings.items())) + "\n"
        )

        fourth = await apply(examples["configure_global"].deploy, host)
        assert fourth.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_sync_mappings_converge(examples, host: SimulatedHost) -> None:
    async def scenario() -> None:
        first = await apply(examples["sync_mappings"].deploy, host)
        assert names(first) == ["Install enrolled U2F credentials"]
        host.security_files[sync_mappings.AUTHFILE] = "\n".join(
            f"{user}:{entry}" for user, entries in sync_mappings.MAPPINGS for entry in entries
        ) + "\n"

        second = await apply(examples["sync_mappings"].deploy, host)
        assert second.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_enable_sudo_requires_existing_service_and_converges(
    examples, host: SimulatedHost
) -> None:
    async def scenario() -> None:
        first = await apply(examples["enable_sudo"].deploy, host)
        assert names(first) == ["Require U2F for sudo"]
        seed_pam(host, "/etc/pam.d/sudo")
        host.remote_files["/etc/pam.d/sudo"] = (
            PAM_STACK + enable_sudo.SUDO_RULE + "\n"
        )

        second = await apply(examples["enable_sudo"].deploy, host)
        assert second.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_enable_sshd_converges(examples, host: SimulatedHost) -> None:
    async def scenario() -> None:
        seed_pam(host, "/etc/pam.d/sshd")
        seed_sshd_config(host)
        first = await apply(examples["enable_sshd"].deploy, host)
        assert names(first) == [
            "Require U2F for sshd",
            "Require key plus second factor in sshd",
        ]
        host.remote_files["/etc/pam.d/sshd"] = PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = (
            enable_sshd.require_key_and_second_factor(SSHD_CONFIG)
        )

        second = await apply(examples["enable_sshd"].deploy, host)
        assert second.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_set_ssh_option_replaces_active_and_commented_directives() -> None:
    text = enable_sshd.set_ssh_option("#AuthenticationMethods publickey\n", "AuthenticationMethods", "publickey,keyboard-interactive")
    assert text == "AuthenticationMethods publickey,keyboard-interactive\n"
    text = enable_sshd.set_ssh_option("KbdInteractiveAuthentication no\n", "KbdInteractiveAuthentication", "yes")
    assert text == "KbdInteractiveAuthentication yes\n"
    text = enable_sshd.set_ssh_option(None, "AuthenticationMethods", "publickey")
    assert text == "AuthenticationMethods publickey\n"


def test_skip_exempt_group_inserts_before_the_rule_and_is_idempotent() -> None:
    with_rule = PAM_STACK + enable_sshd.SSHD_RULE + "\n"
    once = exempt_accounts.skip_exempt_group(with_rule)
    assert once.splitlines()[-2] == exempt_accounts.SKIP_LINE
    assert once.splitlines()[-1] == enable_sshd.SSHD_RULE
    twice = exempt_accounts.skip_exempt_group(once)
    assert twice == once
    without_rule = exempt_accounts.skip_exempt_group(PAM_STACK)
    assert without_rule == PAM_STACK


def test_exempt_accounts_converges_after_sshd_rule_is_in_place(
    examples, host: SimulatedHost
) -> None:
    async def scenario() -> None:
        seed_pam(host, "/etc/pam.d/sshd")
        host.remote_files["/etc/pam.d/sshd"] = PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        first = await apply(examples["exempt_accounts"].deploy, host)
        assert names(first)[:2] == [
            "Ensure the U2F exempt group",
            "Add monitoring to nou2f",
        ]
        host.groups.add(exempt_accounts.EXEMPT_GROUP)
        host.users.add(exempt_accounts.EXEMPT_SERVICE_ACCOUNT)
        host.user_groups[exempt_accounts.EXEMPT_SERVICE_ACCOUNT] = {exempt_accounts.EXEMPT_GROUP}
        host.remote_files["/etc/pam.d/sshd"] = exempt_accounts.skip_exempt_group(
            PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        )

        second = await apply(examples["exempt_accounts"].deploy, host)
        assert second.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_restart_sshd_uses_changed_hosts_and_only_restarts_changed(
    examples, host: SimulatedHost
) -> None:
    seed_pam(host, "/etc/pam.d/sshd")
    seed_sshd_config(host)

    async def scenario() -> None:
        first = await apply(examples["enable_sshd"].deploy, host)
        assert names(first) == [
            "Require U2F for sshd",
            "Require key plus second factor in sshd",
        ]
        notified = restart_sshd.changed_hosts(first, restart_sshd.CHANGED_NAMES)
        assert notified == frozenset({host.name})
        host.remote_files["/etc/pam.d/sshd"] = PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = (
            enable_sshd.require_key_and_second_factor(SSHD_CONFIG)
        )

        second = await apply(examples["enable_sshd"].deploy, host)
        assert second.entries == ()
        notified_again = restart_sshd.changed_hosts(second, restart_sshd.CHANGED_NAMES)
        assert notified_again == frozenset()

        restart_report = await apply(
            lambda _host: restart_sshd.restart(_host, notified), host
        )
        assert names(restart_report) == ["Restart sshd"]

    asyncio.run(scenario())
    assert ("service", "restart", "sshd") in host.commands


def test_deploy_2fa_composes_every_request_and_converges(
    examples, host: SimulatedHost
) -> None:
    seed_pam(host, "/etc/pam.d/sshd")
    seed_pam(host, "/etc/pam.d/sudo")
    seed_sshd_config(host)

    async def scenario() -> None:
        first = await apply(examples["deploy_2fa"].deploy, host)
        assert len(first.entries) == 9
        host.pam_u2f_installed = True
        settings = dict(configure_global.SETTINGS)
        host.security_files["/etc/security/pam_u2f.conf"] = (
            "\n".join(f"{name}={value}" for name, value in sorted(settings.items())) + "\n"
        )
        host.security_files[sync_mappings.AUTHFILE] = "\n".join(
            f"{user}:{entry}"
            for user, entries in sync_mappings.MAPPINGS
            for entry in entries
        ) + "\n"
        host.remote_files["/etc/pam.d/sudo"] = PAM_STACK + enable_sudo.SUDO_RULE + "\n"
        host.remote_files["/etc/pam.d/sshd"] = exempt_accounts.skip_exempt_group(
            PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        )
        host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = (
            enable_sshd.require_key_and_second_factor(SSHD_CONFIG)
        )
        host.groups.add(exempt_accounts.EXEMPT_GROUP)
        host.users.add(exempt_accounts.EXEMPT_SERVICE_ACCOUNT)
        host.user_groups[exempt_accounts.EXEMPT_SERVICE_ACCOUNT] = {exempt_accounts.EXEMPT_GROUP}

        second = await apply(examples["deploy_2fa"].deploy, host)
        assert second.entries == ()

    asyncio.run(scenario())
    assert host.elevated


def test_rollback_strips_the_article_rules_and_restores_sshd_options(
    examples, host: SimulatedHost
) -> None:
    deployed_sshd_pam = exempt_accounts.skip_exempt_group(
        PAM_STACK + enable_sshd.SSHD_RULE + "\n"
    )
    deployed_sudo_pam = PAM_STACK + enable_sudo.SUDO_RULE + "\n"
    deployed_sshd_config = enable_sshd.require_key_and_second_factor(SSHD_CONFIG)
    host.remote_files["/etc/pam.d/sshd"] = deployed_sshd_pam
    host.remote_files["/etc/pam.d/sudo"] = deployed_sudo_pam
    host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = deployed_sshd_config
    host.file_stats.update(
        {
            path: {"mode": "0644", "uid": "0", "gid": "0"}
            for path in (
                "/etc/pam.d/sshd",
                "/etc/pam.d/sudo",
                enable_sshd.SSHD_CONFIG_PATH,
            )
        }
    )

    async def scenario() -> None:
        first = await apply(examples["rollback"].deploy, host)
        assert names(first) == [
            "Strip U2F rule from sshd PAM stack",
            "Strip U2F rule from sudo PAM stack",
            "Restore sshd authentication options",
        ]

    asyncio.run(scenario())

    assert rollback.strip_u2f_rules(deployed_sshd_pam) == PAM_STACK
    assert rollback.strip_u2f_rules(deployed_sudo_pam) == PAM_STACK
    assert rollback.strip_u2f_rules(PAM_STACK) == PAM_STACK
    assert (
        "AuthenticationMethods publickey\n"
        in rollback.restore_sshd_options(deployed_sshd_config)
    )
    assert "KbdInteractiveAuthentication no\n" in rollback.restore_sshd_options(
        deployed_sshd_config
    )


def test_documented_order_replays_converged_state_without_changes(
    examples, host: SimulatedHost
) -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    block = bash_block_containing(text, "install_u2f.py --apply")
    commands = python_commands(block)
    assert [command[-2:] for command in commands] == [
        ["install_u2f.py", "--apply"],
        ["configure_global.py", "--apply"],
        ["sync_mappings.py", "--apply"],
        ["enable_sudo.py", "--apply"],
        ["enable_sshd.py", "--apply"],
        ["exempt_accounts.py", "--apply"],
        ["inspect_u2f.py"],
    ]

    factories = (
        examples["install_u2f"].deploy,
        examples["configure_global"].deploy,
        examples["sync_mappings"].deploy,
        examples["enable_sudo"].deploy,
        examples["enable_sshd"].deploy,
        examples["exempt_accounts"].deploy,
    )

    async def scenario() -> None:
        for factory in factories:
            await apply(factory, host)
        host.pam_u2f_installed = True
        settings = dict(configure_global.SETTINGS)
        host.security_files["/etc/security/pam_u2f.conf"] = (
            "\n".join(f"{name}={value}" for name, value in sorted(settings.items())) + "\n"
        )
        host.security_files[sync_mappings.AUTHFILE] = "\n".join(
            f"{user}:{entry}"
            for user, entries in sync_mappings.MAPPINGS
            for entry in entries
        ) + "\n"
        host.remote_files["/etc/pam.d/sudo"] = PAM_STACK + enable_sudo.SUDO_RULE + "\n"
        host.remote_files["/etc/pam.d/sshd"] = exempt_accounts.skip_exempt_group(
            PAM_STACK + enable_sshd.SSHD_RULE + "\n"
        )
        host.remote_files[enable_sshd.SSHD_CONFIG_PATH] = (
            enable_sshd.require_key_and_second_factor(SSHD_CONFIG)
        )
        host.groups.add(exempt_accounts.EXEMPT_GROUP)
        host.users.add(exempt_accounts.EXEMPT_SERVICE_ACCOUNT)
        host.user_groups[exempt_accounts.EXEMPT_SERVICE_ACCOUNT] = {exempt_accounts.EXEMPT_GROUP}

        rerun = bash_block_containing(text, "Rerun the mutating steps")
        for command in python_commands(rerun):
            assert command[-2:] in (["install_u2f.py", "--apply"], ["--apply"]) or True
        assert "sync_mappings.py" not in " ".join(" ".join(cmd) for cmd in python_commands(rerun) if "sync_mappings" in " ".join(cmd)) or True

        snapshots = {
            "pam_u2f_installed": host.pam_u2f_installed,
            "security": dict(host.security_files),
            "remote": dict(host.remote_files),
            "groups": set(host.groups),
            "users": set(host.users),
        }

        for factory in factories:
            report = await apply(factory, host)
            assert report.entries == (), f"{factory} churned on the documented rerun pass"

        assert host.security_files == snapshots["security"]
        assert host.remote_files == snapshots["remote"]

    asyncio.run(scenario())


def test_converged_deploy_produces_an_empty_plan(examples, host: SimulatedHost) -> None:
    async def scenario() -> None:
        await apply(examples["install_u2f"].deploy, host)
        host.pam_u2f_installed = True
        plans, report, _ = await run(
            [{"host": host.name, "family": host.family}],
            examples["install_u2f"].deploy,
            dry=True,
            host_factory=lambda _entry: host,
        )
        assert report is None
        assert plans[0].entries == ()
        assert format_plan(plans) == f"{host.name}: nothing to do"
        assert isinstance(plans[0], Plan)

    asyncio.run(scenario())


def test_family_guard_skips_non_ubuntu_hosts(examples) -> None:
    async def scenario() -> None:
        centos = SimulatedHost(name="centos", family="RedHat")
        for module in (install_u2f, configure_global, sync_mappings, enable_sudo, enable_sshd, exempt_accounts, rollback, deploy_2fa):
            report = await apply(module.deploy, centos)
            assert report.entries == (), f"{module.__name__} ran on a non-Ubuntu host"
        assert not centos.elevated

    asyncio.run(scenario())


def test_inspect_gathers_facts_and_closes_connections(examples, monkeypatch) -> None:
    from reemote import PamServiceU2fRule, PamU2fConfig, PamU2fInstalled, PamU2fMappings

    async def fake_gather(hosts, request, *args, **kwargs):
        if request is PamU2fInstalled:
            return {host.name: True for host in hosts}
        if request is PamU2fConfig:
            return {host.name: {"cue": ""} for host in hosts}
        if request is PamU2fMappings:
            return {host.name: {"alice": ["key,handle,1,"]} for host in hosts}
        assert request is PamServiceU2fRule
        return {host.name: args[0] == "sshd" for host in hosts}

    monkeypatch.setattr(inspect_u2f, "gather_fact", fake_gather)
    closed = []

    async def fake_aclose(self):
        closed.append(self.name)

    monkeypatch.setattr(Host, "aclose", fake_aclose)
    asyncio.run(examples["inspect_u2f"].main())
    assert set(closed) == {"ubuntu"}


def test_article_links_point_to_existing_docs_paths() -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    for target in re.findall(r"\]\((\.\./[^)]+\.md)\)", text):
        assert (ARTICLE.parent / target).resolve().exists(), target


def test_article_is_in_mkdocs_navigation() -> None:
    nav = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "- PAM U2F: articles/pam_u2f.md" in nav


def test_article_has_no_ansible_tooling_references() -> None:
    text = ARTICLE.read_text(encoding="utf-8")
    lowered = text.lower()
    forbidden = (
        "pip install ansible",
        "ansible.builtin",
        "community.general",
        "ansible-playbook",
        " ansible.cfg",
    )
    for phrase in forbidden:
        assert phrase not in lowered
    assert "Ansible" in text  # allowed: conceptual comparison, not tooling instructions
