# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and Python fence in migrate.md.

The scripts are imported from ``examples/articles/migrate`` and exercised against
SimulatedHost. No SSH, Docker, package-manager or network connection is opened.
"""

import ast
import importlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from reemote import (
    ApplyReport,
    Host,
    InventoryError,
    OperationRequest,
    apt,
    files,
    run,
    run_waves,
    systemd,
)
from reemote.drivers import LogEntry
from reemote.stages import Barrier
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "migrate"
ARTICLE = REPO_ROOT / "docs" / "articles" / "migrate.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "migrate_article_common",
    "migrate_install",
    "migrate_probe",
    "migrate_page",
    "migrate_configure",
    "migrate_modules",
    "migrate_handler",
    "migrate_role",
)
SCRIPT_NAMES = EXAMPLE_NAMES[1:]

# A stand-in roster, so the runner mechanics are proved whatever inventory the
# reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]


@pytest.fixture(scope="module")
def examples():
    """Import the article helpers by their real sibling names."""
    names = tuple(EXAMPLE_NAMES)
    previous = {name: sys.modules.pop(name, None) for name in names}
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        return {name: importlib.import_module(name) for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))
        for name in names:
            sys.modules.pop(name, None)
        for name, module in previous.items():
            if module is not None:
                sys.modules[name] = module


@pytest.fixture
def host() -> SimulatedHost:
    return SimulatedHost(name="ubuntu", family="Ubuntu")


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


def drain(factory, host: Host, *, barriers: bool = False, **kwargs):
    """Drain requests, optionally stopping inclusively at the first barrier."""
    requests = []
    for item in factory(host, **kwargs):
        if isinstance(item, Barrier):
            assert barriers, f"unexpected barrier from {factory.__name__}"
            break
        assert isinstance(item, OperationRequest), item
        hash(item)
        requests.append(item)
    assert requests, f"{factory.__name__} built no requests"
    return requests


def names(requests) -> set[str]:
    return {request.name for request in requests}


def inventory_for(host: SimulatedHost) -> list[dict]:
    return [{"host": host.name, "family": host.family, "connection": {}}]


def seed_apache(host: SimulatedHost) -> None:
    """Model the files and links that Ubuntu's apache2 package installs."""
    ports = "/etc/apache2/ports.conf"
    host.remote_files[ports] = b"Listen 80\n"
    host.existing_files.add(ports)
    host.file_stats[ports] = {"user": "root", "group": "root", "mode": 0o644}
    host.directory_stats = {
        path: {"mode": 0o755, "user": "root", "group": "root"}
        for path in (
            "/etc/apache2",
            "/etc/apache2/mods-available",
            "/etc/apache2/mods-enabled",
            "/etc/apache2/sites-available",
            "/etc/apache2/sites-enabled",
        )
    }
    host.links = {
        "/etc/apache2/sites-enabled/000-default.conf": (
            "/etc/apache2/sites-available/000-default.conf"
        )
    }
    host.link_stats = {
        path: {"mode": 0o777, "user": "root", "group": "root", "link_target": target}
        for path, target in host.links.items()
    }


def test_canonical_section_is_verbatim_from_alpine():
    heading = "## Try the canonical example first"
    assert section(ARTICLE.read_text(encoding="utf-8"), heading).strip() == section(
        ALPINE_ARTICLE.read_text(encoding="utf-8"), heading
    ).strip()


def test_every_script_and_python_fence_agrees(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(blocks) == 9
    for block in blocks:
        ast.parse(block)

    by_heading = {}
    for block in blocks[1:]:
        first_line = block.splitlines()[0]
        assert first_line.startswith("# "), first_line
        name = first_line.removeprefix("# ").removesuffix(".py")
        by_heading[name] = block

    assert set(by_heading) == set(EXAMPLE_NAMES)
    for name in EXAMPLE_NAMES:
        path = EXAMPLE_DIR / f"{name}.py"
        actual = without_module_docstring(path.read_text(encoding="utf-8"))
        documented = without_module_docstring(by_heading[name])
        assert ast.dump(actual) == ast.dump(documented), name


def test_inventory_index_order_and_navigation(examples):
    text = ARTICLE.read_text(encoding="utf-8")
    inventory_heading = "## Inventory for the migration hosts"
    examples_heading = "## Runnable examples for the Ubuntu inventory hosts"
    assert text.index(inventory_heading) < text.index(examples_heading)
    index = section(text, examples_heading)
    assert "git clone https://github.com/kimjarvis/reemote.git" in index
    assert "--apply" in index
    for name in EXAMPLE_NAMES:
        assert f"[`{name}.py`]" in index
        assert f"examples/articles/migrate/{name}.py" in index

    indexed_order = (
        "migrate_install.py",
        "migrate_probe.py",
        "migrate_page.py",
        "migrate_configure.py",
        "migrate_modules.py",
        "migrate_handler.py",
        "migrate_role.py",
    )
    positions = [index.index(f"[`{name}`]") for name in indexed_order]
    assert positions == sorted(positions)

    # The runners load an Ubuntu-only roster themselves; no shared module-level
    # INVENTORY attribute is kept on the helper.
    assert not hasattr(examples["migrate_article_common"], "INVENTORY")

    article_inventory = json.loads(JSON_FENCE.findall(text)[0])
    assert article_inventory[0]["family"] == "Ubuntu"
    assert ("Migrating Ansible Roles", "articles/migrate.md") in nav_entries()


def test_migrate_inventory_loader_keeps_only_ubuntu(examples, tmp_path, monkeypatch):
    common = examples["migrate_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    roster = [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ]
    path.write_text(json.dumps(roster), encoding="utf-8")
    assert common._load_ubuntu_inventory() == [roster[0]]
    # An inventory with no Ubuntu host is valid: the examples do nothing.
    path.write_text("[]", encoding="utf-8")
    assert common._load_ubuntu_inventory() == []


def test_lesson_order_matches_the_ubuntu_task_graph():
    text = ARTICLE.read_text(encoding="utf-8")
    headings = re.findall(r"^## Step (\d+): (.+)$", text, re.MULTILINE)
    assert headings == [
        ("1", "translate package installation"),
        ("2", "migrate a registered command result"),
        ("3", "make file content explicit"),
        ("4", "translate ports, templates, links and service state"),
        ("5", "turn Ansible loops into Python loops"),
        ("6", "migrate notify and the restart handler"),
        ("7", "use the completed library role"),
    ]
    assert text.index("## Step 2:") < text.index("## Step 4:")


def test_article_bridges_throwaway_and_persistent_host_idempotence():
    text = ARTICLE.read_text(encoding="utf-8")
    canonical = section(text, "## Try the canonical example first")
    role = section(text, "## Meet the Ansible role")
    page = section(text, "## Step 3: make file content explicit")
    assert "every run start fresh" in canonical
    assert "persistent host state" in role
    assert "not a task from the upstream Apache role" in page


def test_live_sequence_previews_modules_before_handler():
    text = ARTICLE.read_text(encoding="utf-8")
    live = section(text, "## Test every intermediate step")
    module_preview = "uv run python examples/articles/migrate/migrate_modules.py\n"
    handler_apply = "uv run python examples/articles/migrate/migrate_handler.py --apply"
    assert module_preview in live
    assert "migrate_modules.py --apply" not in live
    assert handler_apply in live
    assert live.index(module_preview) < live.index(handler_apply)


def test_apply_flag_is_explicit_opt_in(examples, monkeypatch):
    parse = examples["migrate_article_common"].parse_apply_flag
    monkeypatch.setattr(sys, "argv", ["example.py"])
    assert parse("example") is False
    monkeypatch.setattr(sys, "argv", ["example.py", "--apply"])
    assert parse("example") is True


@pytest.mark.parametrize(
    ("runner", "uses_factory"),
    (
        ("execute", False),
        ("execute_waves", False),
        ("execute_waves_factory", True),
    ),
)
async def test_runner_previews_before_opt_in(examples, monkeypatch, runner, uses_factory):
    common = examples["migrate_article_common"]
    # The runners load the inventory themselves, so the test feeds the
    # stand-in through the loader rather than a module attribute.
    monkeypatch.setattr(
        common, "_load_ubuntu_inventory", lambda: STAND_IN_INVENTORY
    )
    calls = []
    report = SimpleNamespace(tree=lambda **kwargs: "tree")

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append((dry, deploy))
        return ([], None if dry else report, [])

    async def fake_waves(inventory, deploy, *, dry=False):
        calls.append((dry, deploy))
        return report, []

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "run_waves", fake_waves)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(
        common, "format_log", lambda result, **kwargs: "log"
    )
    execute = getattr(common, runner)

    def empty(host):
        yield from ()

    argument = (lambda _inventory: empty) if uses_factory else empty

    assert await execute(argument, apply_changes=False) is None
    assert [call[0] for call in calls] == [True]
    calls.clear()
    assert await execute(argument, apply_changes=True) is report
    assert [call[0] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]


async def test_wave_factory_validation_uses_runner_error_path(examples, capsys):
    common = examples["migrate_article_common"]

    def invalid_factory(_inventory):
        raise ValueError("invalid role variables")

    with pytest.raises(SystemExit) as excinfo:
        await common.execute_waves_factory(invalid_factory, apply_changes=False)
    assert excinfo.value.code == 1
    assert "ERROR: invalid role variables" in capsys.readouterr().err


@pytest.mark.parametrize(
    "runner", ("execute", "execute_waves", "execute_waves_factory")
)
@pytest.mark.parametrize(
    "error",
    (
        FileNotFoundError("missing inventory"),
        json.JSONDecodeError("invalid inventory", "{", 0),
        InventoryError("no Ubuntu hosts found"),
    ),
)
async def test_inventory_errors_use_runner_error_path(
    examples, monkeypatch, capsys, runner, error
):
    common = examples["migrate_article_common"]

    def invalid_inventory():
        raise error

    async def unexpected_run(*args, **kwargs):
        pytest.fail("inventory errors must stop execution before host contact")

    def empty(host):
        yield from ()

    argument = (lambda _inventory: empty) if runner == "execute_waves_factory" else empty
    monkeypatch.setattr(common, "_load_ubuntu_inventory", invalid_inventory)
    monkeypatch.setattr(common, "run", unexpected_run)
    monkeypatch.setattr(common, "run_waves", unexpected_run)

    with pytest.raises(SystemExit) as excinfo:
        await getattr(common, runner)(argument, apply_changes=False)
    assert excinfo.value.code == 1
    assert f"ERROR: {error}" in capsys.readouterr().err


def test_install_maps_setup_tasks(examples, host):
    requests = drain(examples["migrate_install"].deploy, host)
    assert [request.func for request in requests] == [apt.update, apt.packages]
    assert requests[0].kwargs["cache_valid_time"] == 3600
    assert requests[1].kwargs["packages"] == ("apache2", "apache2-utils")
    assert all(request.sudo.elevates() for request in requests)


async def test_install_converges(examples):
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    inventory = inventory_for(host)
    _, first, _ = await run(
        inventory, examples["migrate_install"].deploy, host_factory=lambda _: host
    )
    assert all(entry.changed for entry in first.log)
    assert set(host.apt_packages) == {"apache2", "apache2-utils"}
    _, second, _ = await run(
        inventory, examples["migrate_install"].deploy, host_factory=lambda _: host
    )
    assert all(not entry.changed for entry in second.log)


def test_page_installs_explicit_content(examples, host):
    requests = drain(examples["migrate_page"].deploy, host)
    assert [request.func for request in requests] == [files.directory, files.install]
    assert requests[1].kwargs["content"] == examples["migrate_page"].PAGE
    assert requests[1].kwargs["dest"].endswith("/index.html")
    assert all(request.sudo.elevates() for request in requests)


async def test_page_converges(examples):
    module = examples["migrate_page"]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    inventory = inventory_for(host)
    _, first, _ = await run(inventory, module.deploy, host_factory=lambda _: host)
    assert all(entry.changed for entry in first.log)
    _, second, _ = await run(inventory, module.deploy, host_factory=lambda _: host)
    assert all(not entry.changed for entry in second.log)


@pytest.mark.parametrize(
    ("current", "expected"),
    (
        (None, "Listen 8080\n"),
        ("Listen 80\n", "Listen 8080\n"),
        ("Listen 80\nListen 443\n", "Listen 80\nListen 8080\n"),
        ("# Listen 80\n", "# Listen 80\nListen 8080\n"),
    ),
)
def test_listen_transform_is_a_fixpoint(examples, current, expected):
    transform = examples["migrate_configure"].listen_transform
    assert transform(current) == expected
    assert transform(transform(current)) == expected


def test_render_vhost_contains_all_required_directives(examples):
    rendered = examples["migrate_configure"].render_vhost("example.test", "/srv/www")
    assert "<VirtualHost *:8080>" in rendered
    assert "ServerName example.test" in rendered
    assert 'DocumentRoot "/srv/www"' in rendered
    assert "Require all granted" in rendered
    assert rendered.endswith("</VirtualHost>\n")


def test_configure_builds_ports_vhost_and_service_requests(examples, host):
    requests = drain(examples["migrate_configure"].deploy, host)
    assert [request.func for request in requests] == [
        files.transform,
        files.file,
        files.install,
        files.link,
        systemd.service,
    ]
    assert requests[0].kwargs["transform"] is examples["migrate_configure"].listen_transform
    assert requests[2].kwargs["content"] == examples["migrate_configure"].render_vhost(
        examples["migrate_configure"].VHOST_NAME, examples["migrate_page"].DOCUMENT_ROOT
    )
    assert requests[-1].kwargs["service"] == "apache2"
    assert all(request.sudo.elevates() for request in requests)


def test_modules_loop_emits_named_hashable_links(examples, host):
    requests = drain(examples["migrate_modules"].deploy, host)
    module_requests = [
        request for request in requests if request.name.startswith("Enable Apache mod ")
    ]
    assert [request.name for request in module_requests] == [
        "Enable Apache mod rewrite",
        "Enable Apache mod ssl",
    ]
    assert all(request.func is files.link for request in module_requests)
    assert all(request.sudo.elevates() for request in requests)


async def test_documented_module_preview_then_handler_restarts(examples):
    """Replay the article's Step 4 apply, Step 5 preview and Step 6 apply."""
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    seed_apache(host)
    inventory = inventory_for(host)
    _, _, _ = await run(
        inventory, examples["migrate_configure"].deploy, host_factory=lambda _: host
    )
    module_plans, module_report, _ = await run(
        inventory,
        examples["migrate_modules"].deploy,
        host_factory=lambda _: host,
        dry=True,
    )
    assert module_report is None
    assert any(
        plan.request.name == "Enable Apache mod rewrite"
        for plan in module_plans[host.name]
    )
    assert not any(
        str(path).endswith("mods-enabled/rewrite.load") for path in host.links
    )

    handler_report, _ = await run_waves(
        inventory, examples["migrate_handler"].deploy, host_factory=lambda _: host
    )
    restarts = [
        entry for entry in handler_report.merged().log if "(handler)" in entry.name
    ]
    assert [entry.host for entry in restarts] == [host.name]
    assert any(str(path).endswith("mods-enabled/rewrite.load") for path in host.links)


async def test_handler_restarts_only_after_change_and_converges(examples):
    module = examples["migrate_handler"]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    seed_apache(host)
    inventory = inventory_for(host)
    first, _ = await run_waves(inventory, module.deploy, host_factory=lambda _: host)
    restarts = [entry for entry in first.merged().log if "(handler)" in entry.name]
    assert [entry.host for entry in restarts] == [host.name]

    second, _ = await run_waves(inventory, module.deploy, host_factory=lambda _: host)
    assert all(not entry.changed for entry in second.merged().log)
    assert not any("(handler)" in entry.name for entry in second.merged().log)


def test_handler_dry_preview_stops_at_first_barrier(examples, host):
    stream = examples["migrate_handler"].deploy(host)
    requests = []
    for item in stream:
        if isinstance(item, Barrier):
            break
        requests.append(item)
    assert requests
    assert all(isinstance(request, OperationRequest) for request in requests)


@pytest.mark.parametrize(
    ("stdout", "expected"),
    (
        ("Server version: Apache/2.4.58 (Ubuntu)\nServer built: today\n", "2.4.58"),
        ("Server version: Apache/2.2.22 (Debian)\n", "2.2.22"),
    ),
)
def test_parse_apache_version(examples, stdout, expected):
    assert examples["migrate_probe"].parse_version(stdout) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    (
        ("2.4.58", ("2.4", "000-default.conf")),
        ("2.2.22", ("2.2", "000-default")),
    ),
)
def test_select_version_settings(examples, version, expected):
    assert examples["migrate_probe"].select_version_settings(version) == expected


def test_select_version_settings_rejects_unknown_version(examples):
    with pytest.raises(ValueError, match="unsupported Apache version"):
        examples["migrate_probe"].select_version_settings("3.0.0")


@pytest.mark.parametrize("stdout", ["", "Apache", "Server version: Apache"])
def test_parse_apache_version_rejects_malformed_output(examples, stdout):
    with pytest.raises(ValueError, match="cannot parse Apache version"):
        examples["migrate_probe"].parse_version(stdout)


def test_probe_barrier_follows_install_requests(examples, host):
    stream = examples["migrate_probe"].deploy(host)
    assert [next(stream).func, next(stream).func] == [apt.update, apt.packages]
    assert isinstance(next(stream), Barrier)


async def test_probe_runs_after_install_and_records_version(examples):
    module = examples["migrate_probe"]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    host.shell_results[module.PROBE] = {
        "exit_status": 0,
        "stdout": "Server version: Apache/2.4.58 (Ubuntu)\n",
        "stderr": "",
    }
    report, _ = await run_waves(
        inventory_for(host), module.deploy, host_factory=lambda _: host
    )
    entries = report.merged().log
    assert [entry.name for entry in entries] == [
        "Update apt cache",
        "Install Apache",
        "Record Apache version and vars",
    ]
    assert host.remote_files["/var/lib/apache2/migrated-version"] == (
        b"2.4.58\n2.4\n000-default.conf\n"
    )
    assert module.PROBE in host.ran_shells


async def test_probe_uses_legacy_settings_for_apache_22(examples):
    module = examples["migrate_probe"]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    host.shell_results[module.PROBE] = {
        "exit_status": 0,
        "stdout": "Server version: Apache/2.2.22 (Debian)\n",
        "stderr": "",
    }
    await run_waves(inventory_for(host), module.deploy, host_factory=lambda _: host)
    assert host.remote_files["/var/lib/apache2/migrated-version"] == (
        b"2.2.22\n2.2\n000-default\n"
    )


async def test_probe_nonzero_exit_is_checked_by_body(examples):
    module = examples["migrate_probe"]
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    host.shell_results[module.PROBE] = {
        "exit_status": 127,
        "stdout": "",
        "stderr": "apache2: not found",
    }
    with pytest.raises(ValueError, match="Apache probe failed"):
        await run_waves(inventory_for(host), module.deploy, host_factory=lambda _: host)


async def test_shipped_role_converges_and_gates_handler(examples):
    host = SimulatedHost(name="ubuntu", family="Ubuntu")
    seed_apache(host)
    host.shell_results["/usr/sbin/apache2 -v"] = {
        "exit_status": 0,
        "stdout": "Server version: Apache/2.4.58 (Ubuntu)\n",
        "stderr": "",
    }
    deploy = examples["migrate_role"].build_deploy(inventory_for(host))
    inventory = inventory_for(host)
    first, _ = await run_waves(inventory, deploy, host_factory=lambda _: host)
    assert any(entry.changed for entry in first.merged().log)
    assert any("(handler)" in entry.name for entry in first.merged().log)
    assert host.remote_files["/etc/apache2/ports.conf"] == b"Listen 8080\n"

    second, _ = await run_waves(inventory, deploy, host_factory=lambda _: host)
    assert all(not entry.changed for entry in second.merged().log)
    assert not any("(handler)" in entry.name for entry in second.merged().log)


def test_role_variables_are_validated_before_execution(examples):
    module = examples["migrate_role"]
    deploy = module.build_deploy(STAND_IN_INVENTORY)
    assert callable(deploy)
    assert module.OVERRIDES["listen_port"] == 8080
    assert isinstance(module.OVERRIDES["vhosts"], tuple)


async def test_role_main_uses_shared_wave_factory(examples, monkeypatch):
    module = examples["migrate_role"]
    calls = []

    async def fake_execute_factory(factory, *, apply_changes):
        calls.append((factory, apply_changes))

    monkeypatch.setattr(module, "execute_waves_factory", fake_execute_factory)
    monkeypatch.setattr(module, "parse_apply_flag", lambda _description: False)
    await module.main()
    assert calls == [(module.build_deploy, False)]


def test_changed_hosts_ignores_unrelated_and_unchanged_entries(examples):
    report = ApplyReport(
        [
            LogEntry(host="ubuntu", name="Install Apache vhost", changed=True, reason="test"),
            LogEntry(host="other", name="Start and enable Apache", changed=True, reason="test"),
            LogEntry(host="third", name="Install Apache vhost", changed=False, reason="test"),
        ]
    )
    from reemote import changed_hosts

    assert changed_hosts(report, ("Install Apache vhost",)) == frozenset({"ubuntu"})
