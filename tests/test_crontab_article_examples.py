# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline checks for every runnable example and configuration block in crontab.md."""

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
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "crontab"
ARTICLE = REPO_ROOT / "docs" / "articles" / "crontab.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
BASH_FENCE = re.compile(r"```bash\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "crontab_article_common",
    "environment",
    "inspect_crontab",
    "remove",
    "remove_system",
    "schedule",
    "seed_maintenance",
    "special_time",
    "stage_jobs",
    "system_cron",
    "update",
)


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


def bash_block_containing(text: str, marker: str) -> str:
    matches = [block for block in BASH_FENCE.findall(text) if marker in block]
    assert len(matches) == 1, marker
    return matches[0]


def python_commands(block: str) -> list[str]:
    return [line for line in block.splitlines() if line.startswith("python ")]


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"crontab.md:{name}")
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
        "the same Ubuntu hosts, so repeated runs demonstrate convergence against "
        "persistent host state."
    )
    text = ARTICLE.read_text(encoding="utf-8")
    canonical = section(ALPINE_ARTICLE.read_text(encoding="utf-8"), heading).strip()
    copied = section(text, heading).strip()

    assert copied == f"{canonical}\n\n{bridge}"
    assert text.startswith("# Manage Crontab on servers in Python\n")
    assert "Crontab is the per-user table" in text.split("## ", 1)[0]
    assert "Reemote is a pure-Python" in text.split("## ", 1)[0]


async def test_canonical_example_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "crontab_canonical_hello")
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
        ast.parse(block, filename="crontab.md")

    for name in tuple(examples):
        if name == "crontab_article_common":
            continue
        source = (EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8").strip()
        matching = [
            block.split("\n", 1)[1]
            for block in blocks
            if block.startswith(f"# {name}.py\n")
        ]
        assert matching == [source], name
        assert f"[`{name}.py`]" in ARTICLE.read_text(encoding="utf-8"), name
        assert f"examples/articles/crontab/{name}.py" in ARTICLE.read_text(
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
        if name in {"crontab_article_common", "inspect_crontab"}:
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


def test_article_inventory_validates_and_selects_real_ubuntu_hosts(examples):
    inventory = json.loads(JSON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0])
    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.name == "ubuntu"
    assert host.family == "Ubuntu"

    repository = json.loads((REPO_ROOT / "inventory.json").read_text(encoding="utf-8"))
    ubuntu = [entry for entry in repository if entry["family"] == "Ubuntu"]
    # An inventory with no Ubuntu host is valid: the examples do nothing.
    for name, module in examples.items():
        assert module.INVENTORY == ubuntu, name


@pytest.mark.parametrize(
    ("example_name", "expected_count", "elevated"),
    [
        ("schedule", 3, False),
        ("seed_maintenance", 1, False),
        ("special_time", 2, False),
        ("update", 1, False),
        ("remove", 6, False),
        ("environment", 1, True),
        ("system_cron", 1, True),
        ("remove_system", 2, True),
    ],
)
def test_deploys_build_hashable_family_guarded_requests(
    examples, host, example_name, expected_count, elevated
):
    requests = drain(examples[example_name].deploy, host)
    assert len(requests) == expected_count
    assert all(
        request.when == (examples["crontab_article_common"].is_ubuntu,)
        for request in requests
    )
    assert all(request.sudo.elevates() is elevated for request in requests)


def test_stage_jobs_elevates_only_root_assets(examples, host):
    stage = examples["stage_jobs"]
    requests = drain(stage.deploy, host)

    assert len(requests) == 6
    assert all(
        request.when == (examples["crontab_article_common"].is_ubuntu,)
        for request in requests
    )
    assert [request.name for request in requests] == [
        "Create root-owned system script directory",
        "Install record.sh",
        "Install backup.sh",
        "Install startup.sh",
        "Install root-owned system backup script",
        "Create root-owned system backup log",
    ]
    assert [request.sudo.elevates() for request in requests] == [
        True,
        False,
        False,
        False,
        True,
        True,
    ]
    assert requests[0].kwargs == {
        "path": stage.ROOT_DIR,
        "user": "root",
        "group": "root",
        "mode": "0755",
    }
    assert requests[4].kwargs["user"] == "root"
    assert requests[4].kwargs["group"] == "root"
    assert requests[4].kwargs["dest"] == stage.ROOT_SCRIPT_PATH
    assert requests[5].kwargs["user"] == "root"
    assert requests[5].kwargs["group"] == "root"
    assert requests[5].kwargs["path"] == stage.ROOT_LOG_PATH


async def test_common_execute_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["crontab_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, dry=False):
        calls.append((inventory, deploy, dry))
        return ([], None if dry else report, [])

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(common, "format_log", lambda result: "log")

    def empty_deploy(host):
        yield from ()

    assert await common.execute(empty_deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute(empty_deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]


def test_apply_flag_defaults_to_preview(examples):
    parse = examples["crontab_article_common"].parse_apply_flag
    assert parse("example", []) is False
    assert parse("example", ["--apply"]) is True


async def test_stage_jobs_installs_user_and_root_assets_and_converges(
    examples, host
):
    stage = examples["stage_jobs"]
    first = await apply(host, stage.deploy)
    second = await apply(host, stage.deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    for path, content in stage.SCRIPTS.items():
        assert host.remote_files[path] == content.encode()
        assert host.file_stats[path]["mode"] == 755
    assert host.remote_files[stage.ROOT_SCRIPT_PATH] == stage.SYSTEM_SCRIPT.encode()
    assert host.file_stats[stage.ROOT_SCRIPT_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 755,
        "size": len(stage.SYSTEM_SCRIPT.encode()),
    }
    assert stage.ROOT_LOG_PATH in host.existing_files
    assert host.file_stats[stage.ROOT_LOG_PATH]["user"] == "root"
    assert host.file_stats[stage.ROOT_LOG_PATH]["group"] == "root"
    assert host.file_stats[stage.ROOT_LOG_PATH]["mode"] == 644
    assert host.directory_stats[stage.ROOT_DIR] == {
        "user": "root",
        "group": "root",
        "mode": 755,
    }


async def test_stage_jobs_preserves_existing_system_log_contents(examples, host):
    stage = examples["stage_jobs"]
    host.remote_files[stage.ROOT_LOG_PATH] = b"existing system log line\n"
    host.file_stats[stage.ROOT_LOG_PATH] = {
        "user": "root",
        "group": "root",
        "mode": 644,
    }

    report = await apply(host, stage.deploy)

    assert host.remote_files[stage.ROOT_LOG_PATH] == b"existing system log line\n"
    log_entry = next(
        entry for entry in report.log if entry.name == "Create root-owned system backup log"
    )
    assert not log_entry.changed


def test_staged_scripts_write_separate_user_and_system_logs(examples, tmp_path):
    stage = examples["stage_jobs"]
    scripts = {**stage.SCRIPTS, stage.ROOT_SCRIPT_PATH: stage.SYSTEM_SCRIPT}
    for path, content in scripts.items():
        script = tmp_path / Path(path).name
        local_content = content.replace(stage.ARTICLE_DIR, str(tmp_path)).replace(
            stage.ROOT_LOG_PATH, str(tmp_path / "system-backup.log")
        )
        script.write_text(local_content, encoding="utf-8")
        subprocess.run(["sh", str(script)], check=True, capture_output=True, text=True)

    assert {path.name for path in tmp_path.glob("*.log")} == {
        "runs.log",
        "backup.log",
        "system-backup.log",
        "startup.log",
    }


def test_root_jobs_use_root_owned_paths_outside_tmp(examples, host):
    stage = examples["stage_jobs"]
    assert stage.ROOT_SCRIPT_PATH.startswith("/usr/local/sbin/")
    assert stage.ROOT_LOG_PATH.startswith("/var/log/")
    assert "/tmp/" not in stage.SYSTEM_SCRIPT

    root_jobs = [examples["environment"].CRON_ENV]
    for name in ("system_cron", "remove_system"):
        root_jobs.extend(
            request.kwargs["command"]
            for request in drain(examples[name].deploy, host)
            if "command" in request.kwargs
        )

    for job in root_jobs:
        assert stage.SYSTEM_COMMAND in job
        assert "/tmp/" not in job
        assert f"{stage.ARTICLE_DIR}/backup.sh" not in job
        assert f"{stage.ARTICLE_DIR}/backup.log" not in job


async def test_schedule_creates_expected_lines_and_converges(examples, host):
    host.crontab_text = "# keep me\nMAILTO=root\n0 1 * * * /usr/local/bin/unrelated\n"
    requests = drain(examples["schedule"].deploy, host)
    assert requests[0].kwargs["minute"] == "*/10"
    assert requests[1].kwargs["hour"] == 2
    assert requests[2].kwargs["minute"] == (0, 30)
    assert requests[2].kwargs["day_of_week"] == (1, 2, 3, 4, 5)

    first = await apply(host, examples["schedule"].deploy)
    second = await apply(host, examples["schedule"].deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert "# keep me\nMAILTO=root\n" in host.crontab_text
    assert "0 1 * * * /usr/local/bin/unrelated\n" in host.crontab_text
    assert "*/10 * * * * /tmp/reemote-crontab-article/record.sh\n" in host.crontab_text
    assert "0 2 * * * /tmp/reemote-crontab-article/backup.sh\n" in host.crontab_text
    assert (
        "0,30 * * * 1,2,3,4,5 /tmp/reemote-crontab-article/record.sh\n"
        in host.crontab_text
    )


async def test_special_time_creates_nicknames_and_converges(examples, host):
    first = await apply(host, examples["special_time"].deploy)
    second = await apply(host, examples["special_time"].deploy)

    assert all(entry.changed for entry in first.log)
    assert not any(entry.changed for entry in second.log)
    assert "@daily /tmp/reemote-crontab-article/record.sh\n" in host.crontab_text
    assert "@reboot /tmp/reemote-crontab-article/startup.sh\n" in host.crontab_text


async def test_update_replaces_seeded_named_entry_and_preserves_unrelated_lines(
    examples, host
):
    host.crontab_text = (
        "# unrelated\n"
        "0 1 * * * /usr/local/bin/unrelated\n"
    )
    seed_first = await apply(host, examples["seed_maintenance"].deploy)
    seed_second = await apply(host, examples["seed_maintenance"].deploy)

    assert seed_first.log[0].changed
    assert not seed_second.log[0].changed
    assert host.crontab_text == (
        "# unrelated\n"
        "0 1 * * * /usr/local/bin/unrelated\n"
        "\n"
        "# reemote-name=article-maintenance\n"
        "0 3 * * * /tmp/reemote-crontab-article/record.sh\n"
    )

    first = await apply(host, examples["update"].deploy)
    second = await apply(host, examples["update"].deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    assert host.crontab_text == (
        "# unrelated\n"
        "0 1 * * * /usr/local/bin/unrelated\n"
        "\n"
        "# reemote-name=article-maintenance\n"
        "15 4 * * * /tmp/reemote-crontab-article/backup.sh\n"
    )


async def test_environment_owns_complete_file_and_converges(examples, host):
    first = await apply(host, examples["environment"].deploy)
    second = await apply(host, examples["environment"].deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    assert host.remote_files[examples["environment"].CRON_PATH] == (
        examples["environment"].CRON_ENV.encode()
    )
    assert host.file_stats[examples["environment"].CRON_PATH]["mode"] == 644
    assert "PATH=/usr/local/sbin:/usr/local/bin" in examples["environment"].CRON_ENV
    assert 'MAILTO=""' in examples["environment"].CRON_ENV
    assert (
        f"0 45 * * * root {examples['stage_jobs'].SYSTEM_COMMAND}\n"
        in examples["environment"].CRON_ENV
    )


async def test_system_cron_preserves_environment_and_converges(examples, host):
    path = examples["system_cron"].CRON_PATH
    host.remote_files[path] = (
        b"# existing environment\nSHELL=/bin/sh\nPATH=/usr/bin:/bin\n"
    )
    host.file_stats[path] = {"user": "root", "group": "root", "mode": 0o644}
    first = await apply(host, examples["system_cron"].deploy)
    second = await apply(host, examples["system_cron"].deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    text = host.remote_files[path].decode()
    assert "# existing environment\nSHELL=/bin/sh\nPATH=/usr/bin:/bin\n" in text
    assert (
        f"30 3 * * * root {examples['stage_jobs'].SYSTEM_COMMAND}\n" in text
    )
    assert host.file_stats[path]["mode"] == 644


async def test_inspect_gathers_both_structured_facts_and_closes_hosts(
    examples, monkeypatch, capsys
):
    inspected = SimulatedHost(
        name="ubuntu",
        family="Ubuntu",
        crontab_text="# reemote-name=article-record\n*/10 * * * * record.sh\n",
        remote_files={
            "/etc/cron.d/reemote-crontab-article": (
                b"PATH=/usr/bin:/bin\n30 3 * * * root backup.sh\n"
            )
        },
        file_stats={
            "/etc/cron.d/reemote-crontab-article": {
                "user": "root",
                "group": "root",
                "mode": 0o644,
            }
        },
    )
    monkeypatch.setattr(examples["inspect_crontab"], "INVENTORY", STAND_IN_INVENTORY)
    monkeypatch.setattr(
        examples["inspect_crontab"],
        "Host",
        SimpleNamespace(from_inventory=lambda _entry: inspected),
    )
    aclose = AsyncMock(wraps=inspected.aclose)
    monkeypatch.setattr(inspected, "aclose", aclose)

    await examples["inspect_crontab"].main()

    output = capsys.readouterr().out
    assert '"command": "record.sh"' in output
    assert '"minute": "*/10"' in output
    assert '"user": "root"' in output
    assert '"command": "backup.sh"' in output
    assert '"env": "PATH=/usr/bin:/bin"' in output
    assert aclose.await_count == 1


async def test_remove_deletes_only_named_user_jobs_and_converges(examples, host):
    host.crontab_text = (
        "# reemote-name=article-record\n*/10 * * * * record.sh\n"
        "# unrelated\n0 1 * * * /usr/local/bin/unrelated\n"
    )
    requests = drain(examples["remove"].deploy, host)
    assert all(request.kwargs["present"] is False for request in requests)
    assert {request.kwargs["cron_name"] for request in requests} == {
        "article-record",
        "article-backup",
        "article-weekday",
        "article-daily",
        "article-startup",
        "article-maintenance",
    }

    first = await apply(host, examples["remove"].deploy)
    second = await apply(host, examples["remove"].deploy)

    assert [entry.changed for entry in first.log] == [True, False, False, False, False, False]
    assert not any(entry.changed for entry in second.log)
    assert host.crontab_text == "# unrelated\n0 1 * * * /usr/local/bin/unrelated\n"


async def test_remove_system_removes_whole_file_environment_and_converges(
    examples, host
):
    path = examples["remove_system"].CRON_PATH
    host.remote_files[path] = examples["environment"].CRON_ENV.encode()
    host.file_stats[path] = {"user": "root", "group": "root", "mode": 0o644}

    first = await apply(host, examples["remove_system"].deploy)
    second = await apply(host, examples["remove_system"].deploy)

    assert [entry.changed for entry in first.log] == [False, True]
    assert not any(entry.changed for entry in second.log)
    assert path not in host.remote_files
    assert path not in host.file_stats


async def test_system_ownership_transition_removes_whole_file_before_keyed_job(
    examples, host
):
    path = examples["system_cron"].CRON_PATH
    await apply(host, examples["environment"].deploy)
    assert examples["environment"].CRON_ENV.encode() == host.remote_files[path]

    await apply(host, examples["remove_system"].deploy)
    assert path not in host.remote_files

    first = await apply(host, examples["system_cron"].deploy)
    second = await apply(host, examples["system_cron"].deploy)

    assert first.log[0].changed
    assert not second.log[0].changed
    text = host.remote_files[path].decode()
    assert "# reemote-name=article-system-backup\n" in text
    assert text.count(examples["stage_jobs"].SYSTEM_COMMAND) == 1
    assert "SHELL=/bin/sh" not in text
    assert "0 45 * * *" not in text


def test_real_host_workflows_seed_update_and_clean_up_before_switching_models():
    text = ARTICLE.read_text(encoding="utf-8")
    user_workflow = bash_block_containing(text, "seed_maintenance.py --apply")
    system_workflow = bash_block_containing(text, "# Option A:")

    assert python_commands(user_workflow) == [
        "python examples/articles/crontab/stage_jobs.py --apply",
        "python examples/articles/crontab/schedule.py --apply",
        "python examples/articles/crontab/special_time.py --apply",
        "python examples/articles/crontab/seed_maintenance.py --apply",
        "python examples/articles/crontab/update.py --apply",
        "python examples/articles/crontab/inspect_crontab.py",
    ]
    assert python_commands(system_workflow) == [
        "python examples/articles/crontab/environment.py --apply",
        "python examples/articles/crontab/inspect_crontab.py",
        "python examples/articles/crontab/remove_system.py --apply",
        "python examples/articles/crontab/system_cron.py --apply",
        "python examples/articles/crontab/inspect_crontab.py",
        "python examples/articles/crontab/system_cron.py --apply",
        "python examples/articles/crontab/remove.py --apply",
        "python examples/articles/crontab/remove_system.py --apply",
        "python examples/articles/crontab/remove.py --apply",
        "python examples/articles/crontab/remove_system.py --apply",
    ]


async def test_documented_user_convergence_sequence_reaches_zero_changes(
    examples, host
):
    text = ARTICLE.read_text(encoding="utf-8")
    initial_workflow = bash_block_containing(text, "seed_maintenance.py --apply")
    convergence_workflow = bash_block_containing(
        text, "# Every command below should report no changes."
    )
    convergence_names = [
        Path(command.split()[1]).stem for command in python_commands(convergence_workflow)
    ]
    assert convergence_names == ["schedule", "special_time", "update"]

    for command in python_commands(initial_workflow):
        name = Path(command.split()[1]).stem
        if name != "inspect_crontab":
            await apply(host, examples[name].deploy)

    before = host.crontab_text
    for name in convergence_names:
        report = await apply(host, examples[name].deploy)
        assert not any(entry.changed for entry in report.log), name
    assert host.crontab_text == before


def test_article_covers_crontab_references():
    text = ARTICLE.read_text(encoding="utf-8")
    required = (
        "https://aws.plainenglish.io/crontab-in-linux-a-complete-beginner-friendly-guide-178b13d16d30",
        "https://blog.geekinstitute.org/2025/12/crontab-and-cron-jobs.html",
        "https://medium.com/@sigmaworks/a-beginners-guide-to-crontab-81a01d75633f",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/crontab.md",
        "https://github.com/kimjarvis/reemote/tree/main/examples/articles/crontab/",
        "https://github.com/kimjarvis/reemote/blob/main/docs/connectors/ssh.md",
        "### Reemote",
        "### Cron background",
        "present=False",
        "special_time=\"@daily\"",
        "user=\"root\"",
        "/usr/local/sbin/reemote-crontab-article",
        "/var/log/reemote-crontab-article-system-backup.log",
        "no root cron job executes from them",
    )
    for value in required:
        assert value in text, value
    assert "state=disabled" not in text


def test_article_is_in_mkdocs_navigation():
    nav = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "- Crontab: articles/crontab.md" in nav
