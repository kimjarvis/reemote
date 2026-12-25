# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example and configuration block in logrotate.md."""

import ast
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

from reemote import Host, OperationRequest, run, validate_inventory
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "logrotate"
ARTICLE = REPO_ROOT / "docs" / "articles" / "logrotate.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
BASH_FENCE = re.compile(r"```bash\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "logrotate_article_common",
    "stage_logs",
    "install_package",
    "app_rule",
    "multi_app",
    "size_based",
    "timer_state",
    "inspect_logrotate",
    "rotate_now",
    "remove_rules",
)
# Exactly the text logrotate.rule renders for app_rule.py's typed arguments.
APP_DROPIN_TEXT = """\
/var/log/reemote-logrotate-article/app.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    create 0640 root adm
    sharedscripts
    postrotate
        /usr/local/sbin/reemote-logrotate-article-reload.sh
    endscript
}
"""


# A stand-in roster, so the runner mechanics are proved whatever inventory
# the reader happens to have brought.
STAND_IN_INVENTORY = [{"host": "ubuntu", "family": "Ubuntu", "connection": {}}]

# One host per family the article runs on, for the tests that prove an
# escalation or package-manager choice per family rather than per runner.
MIXED_INVENTORY = [
    {"host": f"host-{family.lower()}", "family": family, "connection": {}}
    for family in ("Ubuntu", "RedHat", "Alpine")
]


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
    """One simulated host per supported family, so family-only mistakes fail."""
    return SimulatedHost(name=f"host-{request.param.lower()}", family=request.param)


@pytest.fixture
def ubuntu_host() -> SimulatedHost:
    """A systemd host, for the timer example that skips the OpenRC Alpine fleet."""
    return SimulatedHost(name="ubuntu", family="Ubuntu")


def escalation(request: OperationRequest) -> str:
    """The escalation tool a request asks for, or ``""`` when it asks for none."""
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


def entry(report, name: str):
    matches = [item for item in report.log if item.name == name]
    assert len(matches) == 1, name
    return matches[0]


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
    tree = ast.parse(source, filename=f"logrotate.md:{name}")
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


async def apply(host: SimulatedHost, deploy):
    inventory = [{"host": host.name, "family": "Ubuntu", "connection": {}}]
    _, report, _ = await run(inventory, deploy, host_factory=lambda _entry: host)
    assert report is not None
    return report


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
    assert text.startswith("# Configure log rotation with Python\n")
    assert "Logrotate is the mechanism" in text.split("## ", 1)[0]
    assert "Reemote is a pure-Python" in text.split("## ", 1)[0]


async def test_canonical_example_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "logrotate_canonical_hello")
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
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
            "/tmp/reemote-host.txt": f"written on {host.name}\n".encode(),
        }
    assert (
        capsys.readouterr().out.strip()
        == TEXT_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0].strip()
    )


def test_every_article_python_fence_matches_its_runnable_example(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert len(blocks) == len(EXAMPLE_NAMES)
    for block in blocks:
        ast.parse(block, filename="logrotate.md")

    for name in tuple(examples):
        if name == "logrotate_article_common":
            continue
        source = (EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8").strip()
        matching = [
            block.split("\n", 1)[1]
            for block in blocks
            if block.startswith(f"# {name}.py\n")
        ]
        assert matching == [source], name
        assert f"[`{name}.py`]" in ARTICLE.read_text(encoding="utf-8"), name
        assert f"examples/articles/logrotate/{name}.py" in ARTICLE.read_text(
            encoding="utf-8"
        ), name
        tree = ast.parse(source)
        assert any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
            for node in tree.body
        ), name


def test_example_names_do_not_shadow_standard_library_modules(examples):
    for name in examples:
        assert name not in sys.stdlib_module_names, name


def test_real_host_cli_examples_start_without_connecting(examples):
    for name in EXAMPLE_NAMES:
        if name in {"logrotate_article_common", "inspect_logrotate"}:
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

    common = examples["logrotate_article_common"]
    # Nothing is filtered out by family: every script shares the common roster.
    for name, module in examples.items():
        assert module.INVENTORY is common.INVENTORY, name
    assert common.BECOME_METHODS == {
        "Ubuntu": "sudo",
        "RedHat": "sudo",
        "Alpine": "doas",
    }


def test_logrotate_inventory_loader_keeps_every_family(
    examples, tmp_path, monkeypatch
):
    common = examples["logrotate_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    path.write_text(json.dumps(MIXED_INVENTORY), encoding="utf-8")
    assert common._load_inventory() == MIXED_INVENTORY
    # A roster with no hosts at all is valid: the examples do nothing.
    path.write_text("[]", encoding="utf-8")
    assert common._load_inventory() == []


@pytest.mark.parametrize(
    ("example_name", "expected_count", "guarded"),
    [
        ("stage_logs", 7, False),
        ("install_package", 1, False),
        ("app_rule", 1, False),
        ("multi_app", 3, False),
        ("size_based", 2, False),
        ("timer_state", 1, True),
        ("rotate_now", 1, False),
        ("remove_rules", 7, False),
    ],
)
def test_deploys_build_hashable_requests_that_elevate_per_family(
    examples, host, example_name, expected_count, guarded
):
    requests = drain(examples[example_name].deploy, host)
    assert len(requests) == expected_count
    common = examples["logrotate_article_common"]
    if guarded:
        # Only the systemd timer keeps a family guard: the OpenRC Alpine hosts
        # have no logrotate.timer, so the operation is skipped rather than run.
        assert all(request.when == (common.is_systemd_host,) for request in requests)
    else:
        assert all(request.when == () for request in requests)
    expected = common.BECOME_METHODS[host.family]
    assert all(escalation(request) == expected for request in requests)


def test_stage_logs_names_and_owns_every_fixture(examples, host):
    stage = examples["stage_logs"]
    requests = drain(stage.deploy, host)

    assert [request.name for request in requests] == [
        "Create fixture log directory",
        "Stage app.log",
        "Stage api.log",
        "Stage worker.log",
        "Stage proxy.log",
        "Stage large.log",
        "Install reload script",
    ]
    assert requests[0].kwargs == {
        "path": stage.LOG_DIR,
        "user": "root",
        "group": "adm",
        "mode": "0755",
    }
    assert requests[-1].kwargs["dest"] == stage.RELOAD_SCRIPT
    assert requests[-1].kwargs["mode"] == "0755"


async def test_stage_logs_installs_root_owned_fixtures_and_converges(examples, host):
    stage = examples["stage_logs"]
    first = await apply(host, stage.deploy)
    second = await apply(host, stage.deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    for path, content in stage.LOG_FILES.items():
        assert host.remote_files[path] == content.encode()
        assert host.file_stats[path]["user"] == "root"
        assert host.file_stats[path]["group"] == "adm"
        assert host.file_stats[path]["mode"] == 640
    assert host.remote_files[stage.RELOAD_SCRIPT] == stage.RELOAD_SCRIPT_TEXT.encode()
    assert host.file_stats[stage.RELOAD_SCRIPT]["mode"] == 755
    assert host.file_stats[stage.RELOAD_SCRIPT]["user"] == "root"
    assert host.directory_stats[stage.LOG_DIR] == {
        "user": "root",
        "group": "adm",
        "mode": 755,
    }
    assert stage.RELOAD_LOG.startswith(stage.LOG_DIR)


async def test_install_package_converges_on_the_family_package_store(examples, host):
    install = examples["install_package"]
    assert install.PACKAGES == ("logrotate",)

    first = await apply(host, install.deploy)
    second = await apply(host, install.deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    # Each family installs through its own manager into its own seam store.
    store = {
        "Ubuntu": host.apt_packages,
        "RedHat": host.packages,
        "Alpine": host.apk_packages,
    }[host.family]
    assert "logrotate" in store


async def test_app_rule_installs_the_rendered_dropin_and_converges(examples, host):
    app = examples["app_rule"]
    first = await apply(host, app.deploy)
    second = await apply(host, app.deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert host.remote_files[app.APP_DROPIN] == APP_DROPIN_TEXT.encode()
    assert host.file_stats[app.APP_DROPIN]["user"] == "root"
    assert host.file_stats[app.APP_DROPIN]["group"] == "root"
    assert host.file_stats[app.APP_DROPIN]["mode"] == 0o644
    # the spool is consumed by the install, never left behind
    assert not any(path.startswith("/tmp/reemote-logrotate-") for path in host.remote_files)

    article_text = ARTICLE.read_text(encoding="utf-8")
    assert APP_DROPIN_TEXT.strip() in article_text


async def test_app_rule_reinstalls_after_foreign_edit(examples, host):
    app = examples["app_rule"]
    await apply(host, app.deploy)
    host.remote_files[app.APP_DROPIN] = b"# hand-edited\n"
    host.file_stats[app.APP_DROPIN]["mode"] = 0o600

    report = await apply(host, app.deploy)

    assert report.log[0].changed
    assert host.remote_files[app.APP_DROPIN] == APP_DROPIN_TEXT.encode()


def test_multi_app_rules_cover_disjoint_logs(examples, host):
    multi = examples["multi_app"]
    stage = examples["stage_logs"]
    requests = drain(multi.deploy, host)

    assert [request.name for request in requests] == [
        "Rotate api daily",
        "Rotate worker weekly",
        "Rotate proxy daily",
    ]
    managed = [request.kwargs["paths"] for request in requests]
    assert managed == [(stage.API_LOG,), (stage.WORKER_LOG,), (stage.PROXY_LOG,)]
    flat = [path for paths in managed for path in paths]
    assert len(flat) == len(set(flat))
    assert not set(flat) & {stage.APP_LOG, stage.LARGE_LOG}


async def test_multi_app_deploys_three_dropins_and_converges(examples, host):
    multi = examples["multi_app"]
    first = await apply(host, multi.deploy)
    second = await apply(host, multi.deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    for basename, path, frequency, rotate, mode in multi.RULES:
        text = host.remote_files[f"{multi.DROPIN_DIR}/{basename}"].decode()
        assert text.startswith(f"{path} {{\n    {frequency}\n    rotate {rotate}\n")
        assert f"    create {mode} root adm\n" in text


async def test_size_based_owns_whole_file_and_revalidates_every_pass(examples, host):
    size = examples["size_based"]
    for directive in ("maxsize 5M", "copytruncate", "dateext", "weekly"):
        assert directive in size.LARGE_DROPIN_CONTENT

    first = await apply(host, size.deploy)
    second = await apply(host, size.deploy)

    assert all(entry.changed for entry in first.log)
    assert entry(second, "Install size-based drop-in").changed is False
    assert entry(second, "Validate size-based drop-in").changed is True
    assert host.remote_files[size.LARGE_DROPIN] == size.LARGE_DROPIN_CONTENT.encode()
    assert host.file_stats[size.LARGE_DROPIN]["mode"] == 644


async def test_timer_state_converges_and_repairs_manual_stop(examples, ubuntu_host):
    # The timer example is guarded to systemd hosts, so drive it on Ubuntu; a
    # separate test below proves the request is skipped on the Alpine fleet.
    timer = examples["timer_state"]
    host = ubuntu_host
    first = await apply(host, timer.deploy)
    second = await apply(host, timer.deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    assert host.services["logrotate.timer"] == "active"
    assert "logrotate.timer" in host.enabled_services

    host.services["logrotate.timer"] = "inactive"
    host.enabled_services.discard("logrotate.timer")
    third = await apply(host, timer.deploy)
    fourth = await apply(host, timer.deploy)

    assert third.log[0].changed
    assert not fourth.log[0].changed
    assert host.services["logrotate.timer"] == "active"
    assert "logrotate.timer" in host.enabled_services


def test_timer_state_skips_the_openrc_alpine_hosts(examples):
    common = examples["logrotate_article_common"]
    alpine = SimulatedHost(name="alpine", family="Alpine")
    (request,) = drain(examples["timer_state"].deploy, alpine)
    assert request.when == (common.is_systemd_host,)
    # The guard's whole purpose: an OpenRC host is filtered out before run.
    assert common.is_systemd_host(alpine) is False
    assert common.is_systemd_host(SimulatedHost(name="alma", family="RedHat")) is True


async def test_inspect_gathers_three_structured_facts_and_closes_hosts(
    examples, monkeypatch, capsys
):
    inspect = examples["inspect_logrotate"]
    monkeypatch.setattr(inspect, "INVENTORY", STAND_IN_INVENTORY)
    inspected = SimulatedHost(
        name="ubuntu",
        family="Ubuntu",
        logrotate_version="3.22.0",
        remote_files={
            "/etc/logrotate.d/seed": (
                b"/var/log/seed.log {\n    daily\n    rotate 3\n}\n"
            ),
        },
    )
    # the state file is root-owned mode 0640, so the script reads it elevated
    assert inspect.STATUS_SHELL.startswith("sh -c ")
    inspected.shell_results[f"sudo {inspect.STATUS_SHELL}"] = {
        "exit_status": 0,
        "stdout": (
            'logrotate state -- version 2\n'
            '"/var/log/seed.log" 2026-11-30-3:12:45\n'
        ),
        "stderr": "",
    }
    monkeypatch.setattr(
        inspect,
        "Host",
        SimpleNamespace(from_inventory=lambda _entry: inspected),
    )
    aclose = AsyncMock(wraps=inspected.aclose)
    monkeypatch.setattr(inspected, "aclose", aclose)

    await inspect.main()

    output = capsys.readouterr().out
    assert "3.22.0" in output
    assert '"source": "/etc/logrotate.d/seed"' in output
    assert '"frequency": "daily"' in output
    assert '"rotate": 3' in output
    assert '"last_rotated": "2026-11-30T03:12:45"' in output
    assert aclose.await_count == 1


async def test_rotate_now_is_intentionally_non_idempotent(examples, host):
    rotate = examples["rotate_now"]
    await apply(host, examples["app_rule"].deploy)

    first = await apply(host, rotate.deploy)
    second = await apply(host, rotate.deploy)

    assert first.log[0].changed
    assert second.log[0].changed
    assert "non-idempotent" in Path(EXAMPLE_DIR / "rotate_now.py").read_text(encoding="utf-8")


async def test_remove_rules_deletes_only_managed_files_and_converges(examples, host):
    stage = examples["stage_logs"]
    for name in ("stage_logs", "app_rule", "multi_app", "size_based"):
        await apply(host, examples[name].deploy)
    unrelated = "/etc/logrotate.d/unrelated"
    host.remote_files[unrelated] = b"/var/log/other.log {\n    weekly\n}\n"

    remove = examples["remove_rules"]
    requests = drain(remove.deploy, host)
    assert [request.name for request in requests] == [
        "Remove reemote-logrotate-article-app",
        "Remove reemote-logrotate-article-large",
        "Remove reemote-logrotate-article-api",
        "Remove reemote-logrotate-article-worker",
        "Remove reemote-logrotate-article-proxy",
        "Remove fixture log directory",
        "Remove reload script",
    ]
    assert all(request.kwargs["present"] is False for request in requests)

    first = await apply(host, remove.deploy)
    second = await apply(host, remove.deploy)

    assert all(item.changed for item in first.log)
    assert not any(item.changed for item in second.log)
    for config_file in remove.ALL_DROPINS:
        assert config_file not in host.remote_files
    # the simulated rm -rf clears exactly the named directory; a real host
    # also drops the fixture logs it contains
    assert stage.LOG_DIR not in host.directory_stats
    assert stage.LOG_DIR not in host.existing_files
    assert stage.RELOAD_SCRIPT not in host.remote_files
    assert host.remote_files[unrelated].startswith(b"/var/log/other.log {")


async def test_common_execute_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["logrotate_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, dry=False):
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


def test_apply_flag_defaults_to_preview(examples):
    parse = examples["logrotate_article_common"].parse_apply_flag
    assert parse("example", []) is False
    assert parse("example", ["--apply"]) is True


def test_real_host_workflows_apply_then_converge_then_clean_up():
    text = ARTICLE.read_text(encoding="utf-8")
    initial_workflow = bash_block_containing(text, "install_package.py --apply")
    convergence_workflow = bash_block_containing(
        text, "# Every command below should report no changes."
    )
    cleanup_workflow = bash_block_containing(text, "rotate_now.py --apply")

    assert python_commands(initial_workflow) == [
        "uv run python examples/articles/logrotate/stage_logs.py --apply",
        "uv run python examples/articles/logrotate/install_package.py --apply",
        "uv run python examples/articles/logrotate/app_rule.py --apply",
        "uv run python examples/articles/logrotate/multi_app.py --apply",
        "uv run python examples/articles/logrotate/size_based.py --apply",
        "uv run python examples/articles/logrotate/timer_state.py --apply",
        "uv run python examples/articles/logrotate/inspect_logrotate.py",
    ]
    assert python_commands(convergence_workflow) == [
        "uv run python examples/articles/logrotate/stage_logs.py --apply",
        "uv run python examples/articles/logrotate/app_rule.py --apply",
        "uv run python examples/articles/logrotate/multi_app.py --apply",
        "uv run python examples/articles/logrotate/timer_state.py --apply",
    ]
    assert python_commands(cleanup_workflow) == [
        "uv run python examples/articles/logrotate/rotate_now.py --apply",
        "uv run python examples/articles/logrotate/inspect_logrotate.py",
        "uv run python examples/articles/logrotate/remove_rules.py --apply",
        "uv run python examples/articles/logrotate/remove_rules.py --apply",
    ]


async def test_documented_sequence_reaches_zero_changes_then_cleans_up(examples, host):
    text = ARTICLE.read_text(encoding="utf-8")
    initial_workflow = bash_block_containing(text, "install_package.py --apply")
    convergence_workflow = bash_block_containing(
        text, "# Every command below should report no changes."
    )

    for command in python_commands(initial_workflow):
        name = script_stem(command)
        if name != "inspect_logrotate":
            await apply(host, examples[name].deploy)

    before = dict(host.remote_files)
    for command in python_commands(convergence_workflow):
        name = script_stem(command)
        report = await apply(host, examples[name].deploy)
        assert not any(entry.changed for entry in report.log), name
    assert host.remote_files == before

    rotate_report = await apply(host, examples["rotate_now"].deploy)
    assert rotate_report.log[0].changed

    remove = examples["remove_rules"]
    first = await apply(host, remove.deploy)
    second = await apply(host, remove.deploy)
    assert all(item.changed for item in first.log)
    assert not any(item.changed for item in second.log)


def test_article_covers_logrotate_background_and_reemote_references():
    text = ARTICLE.read_text(encoding="utf-8")
    required = (
        "https://betterstack.com/community/guides/logging/how-to-manage-log-files-with-logrotate-on-ubuntu-20-04/",
        "https://www.dash0.com/guides/log-rotation-linux-logrotate",
        "https://www.datadoghq.com/blog/log-file-control-with-logrotate/",
        "https://www.redhat.com/en/blog/setting-logrotate",
        "https://reemote.org/modules/logrotate/",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/logrotate/",
        "https://reemote.org/connectors/ssh/",
        "https://reemote.org/modules/crontab/",
        "present=False",
        "maxsize",
        "copytruncate",
        "logrotate.timer",
        "/etc/logrotate.d",
        "Implementation summary",
    )
    for value in required:
        assert value in text, value
    for forbidden in ("ansiblebyexample.com", "oneuptime.com"):
        assert forbidden not in text


def test_article_is_in_zensical_navigation():
    assert ("Logrotate", "articles/logrotate.md") in nav_entries()
