# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Offline Phase 3 tests: seed staging on real corpus, curated tree, tier gates."""

from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import asyncssh
import pytest
from reemote_testing.live import (
    LIVE_COUNTERS,
    LiveConfigError,
    LiveSession,
    SchemaError,
    check_manifest,
    validate_tree,
)
from reemote_testing.live.cli import main as cli_main
from reemote_testing.live.manifest import (
    load_manifest,
    load_scenario_cases,
    validated_case_data,
)
from reemote_testing.live.schema import SYSTEM_WIDE_OPERATIONS, validate_scenario
from reemote_testing.live.seeds import (
    classify_tier,
    format_seed_summary_lines,
    import_seeds,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_ROOT = REPO_ROOT / "tests" / "fixtures" / "live"
OFFLINE_DIR = REPO_ROOT / "tests" / "fixtures" / "modules"
OFFLINE_MANIFEST = REPO_ROOT / "tests" / "fixtures" / "manifest.json"
SHARED_MODULES = {"files", "server", "apt", "apk", "dnf", "crontab", "systemd"}

TRIPWIRE_SCRIPT = """
import asyncio, socket, sys
import asyncssh, pytest

def forbidden(*args, **kwargs):
    raise AssertionError(f"network operation forbidden: {args!r}")

socket.create_connection = forbidden
socket.getaddrinfo = forbidden
socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
asyncio.open_connection = forbidden
asyncssh.connect = forbidden
sys.exit(pytest.main(sys.argv[1:]))
"""


@pytest.fixture(autouse=True)
def _socket_tripwire(monkeypatch):
    def _forbidden(*args, **kwargs):
        raise AssertionError(f"network forbidden in offline test: {args!r}")

    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", _forbidden)
    monkeypatch.setattr(asyncio, "open_connection", _forbidden)
    monkeypatch.setattr(asyncssh, "connect", _forbidden)
    LIVE_COUNTERS.reset()
    yield
    LIVE_COUNTERS.reset()


def _tree_snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def test_seed_importer_stages_only_and_skeletons_fail_anti_vacuity(tmp_path):
    before_offline = _tree_snapshot(OFFLINE_DIR.parent)
    before_live = _tree_snapshot(LIVE_ROOT)
    out = tmp_path / "staging" / "live-seeds"

    report = import_seeds(
        OFFLINE_DIR,
        OFFLINE_MANIFEST,
        out=out,
        modules=sorted(SHARED_MODULES),
        include_disabled=True,
        limit=2,
    )

    assert _tree_snapshot(OFFLINE_DIR.parent) == before_offline
    assert _tree_snapshot(LIVE_ROOT) == before_live
    assert report["errors"] == []
    assert report["cases_written"] >= 100
    assert report["entries_selected"] >= 50

    lines = format_seed_summary_lines(report)
    assert any("dropped_facts_stubs=" in line for line in lines)
    assert any("dropped_kwargs=" in line for line in lines)

    saw_dropped_fact_stub = False
    saw_tier = {"isolated": 0, "system-wide": 0}
    for rec in report["results"]:
        staged = Path(rec["staged_file"])
        assert staged.is_relative_to(out)
        raw = yaml_safe_load(staged)
        assert staged.name in str(rec["staged_file"])
        assert rec["tier"] == classify_tier(rec["kind"], rec["resolved_key"])
        saw_tier[rec["tier"]] += 1
        assert "expect" not in raw and "expect_exception" not in raw
        assert raw.get("seeded_from")
        for banned in ("facts", "commands", "fact", "output", "shell_results", "local_files", "noop_description", "require_platform"):
            assert banned not in raw, (staged, banned)
        kwargs = raw.get("kwargs") or {}
        assert not ({"_sudo", "_su", "_doas", "_env"} & set(kwargs)), staged
        if rec["dropped_fact_stubs"]:
            saw_dropped_fact_stub = True
            assert "dropped" in str(raw.get("notes", ""))
        with pytest.raises(SchemaError):
            validate_scenario(raw, rec["kind"], key=rec["resolved_key"], label=str(staged))

    assert saw_dropped_fact_stub
    assert saw_tier["isolated"] > 0 and saw_tier["system-wide"] > 0

    # Default staging path .cache/live-seeds is gitignored (never lands in git tree).
    probe = subprocess.run(
        ["git", "check-ignore", "-q", ".cache/live-seeds/probe.yaml"],
        cwd=REPO_ROOT,
        check=False,
    )
    assert probe.returncode == 0

    # Staging inside the fixture tree is refused by API and CLI alike.
    with pytest.raises(ValueError, match="must not be inside"):
        import_seeds(OFFLINE_DIR, OFFLINE_MANIFEST, out=LIVE_ROOT / "staging")
    assert cli_main(["seeds", "--offline-dir", str(OFFLINE_DIR), "--out", str(LIVE_ROOT / "s2")]) == 2


def yaml_safe_load(path: Path) -> Any:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_cli_seeds_on_real_corpus_reports_summary(tmp_path, capsys):
    out = tmp_path / "cli-seeds"
    rc = cli_main(
        [
            "seeds",
            "--offline-dir",
            str(OFFLINE_DIR),
            "--manifest",
            str(OFFLINE_MANIFEST),
            "--module",
            "apk",
            "--attr",
            "packages",
            "--limit",
            "3",
            "--include-disabled",
            "--out",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    assert "SEED " in captured.out and "Seeds staged:" in captured.out
    # apk.packages offline manifest carries allowed_dropped_kwargs update/upgrade.
    assert "allowed_dropped_kwargs" in captured.out or "dropped_kwargs=" in captured.out
    assert (out / "import-report.json").is_file()
    for yml in out.rglob("*.yaml"):
        assert not str(yml.resolve()).startswith(str((REPO_ROOT / "tests").resolve()))


def test_curated_live_tree_covers_shared_modules_and_tiers():
    assert validate_tree(LIVE_ROOT) == []
    manifest = check_manifest(LIVE_ROOT / "manifest.json", LIVE_ROOT)
    loaded = load_manifest(LIVE_ROOT / "manifest.json")
    assert loaded["version"] == 1

    modules_present = {
        key.split(".", 1)[0]
        for section in ("facts", "operations")
        for key in manifest[section]
    }
    assert SHARED_MODULES <= modules_present

    cases = load_scenario_cases(loaded, LIVE_ROOT)
    enabled = [c for c in cases if c.status == "enabled"]
    assert len(enabled) >= 24

    tiers = {"isolated": 0, "system-wide": 0}
    for case in enabled:
        _, data = validated_case_data(case)
        tier = data["tier"]
        tiers[tier] += 1
        if tier == "isolated":
            assert case.key not in SYSTEM_WIDE_OPERATIONS
        if case.key in {"apt.packages", "dnf.packages", "apk.packages", "systemd.service"}:
            assert tier == "system-wide", case.scenario_id
        # Never combine sudo and doas on the same scenario/step.
        assert not (data.get("sudo") and data.get("doas"))
    assert tiers == {'isolated': 1218, 'system-wide': 1133}

    # CLI validate passes from repo root without --data-root override.
    proc = subprocess.run(
        [sys.executable, "-m", "reemote_testing.live", "validate"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Live validation OK" in proc.stdout

    # pyproject pin matches the published v0.5.0 capture/harvest release.
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"] + pyproject["project"].get("optional-dependencies", {}).get("test", [])
    group_deps = [
        d
        for group in pyproject.get("dependency-groups", {}).values()
        for d in group
    ]
    pins = [d for d in deps + group_deps if "reemote-testing" in d]
    assert pins, "reemote-testing must be a declared dependency"
    src_pin = pyproject["tool"]["uv"]["sources"]["reemote-testing"]
    assert src_pin["tag"] == "v0.5.0", src_pin
    import importlib.metadata as md

    assert md.version("reemote-testing") == "0.5.0"


class _NoTouchHost:
    """Minimal host double recording any transport method access."""

    def __init__(self, entry: dict[str, Any]):
        self.name = entry["host"]
        self.family = entry["family"]
        self.calls: list[str] = []

    async def aclose(self) -> None:
        self.calls.append("aclose")

    def __getattr__(self, name: str):
        def _record(*args, **kwargs):
            self.calls.append(name)
            raise AssertionError(f"unexpected host method {name} called during gate check")

        return _record


def test_system_wide_gate_unit_session_refuses_before_touching_hosts():
    from reemote_testing.live import ScenarioCase

    entries = [
        {
            "host": "u1",
            "family": "Ubuntu",
            "connection": {"host": "127.0.0.1", "username": "nobody"},
        }
    ]
    doubles: list[_NoTouchHost] = []

    def _host_factory(entry):
        d = _NoTouchHost(entry)
        doubles.append(d)
        return d

    sw_data = {"tier": "system-wide", "kwargs": {"packages": ["hello"]}, "expect": {"changed": True}}
    sw_case = ScenarioCase(kind="operations", key="apt.packages", case_name="sw", data=sw_data, status="enabled")
    iso_case = ScenarioCase(
        kind="operations",
        key="files.file",
        case_name="iso",
        data={"tier": "isolated", "kwargs": {"path": "${RUN_DIR}/x"}, "expect": {"changed": True}},
        status="enabled",
    )

    async def _check():
        async with LiveSession(inventory=entries, host_factory=_host_factory, allow_system_wide=False) as session:
            with pytest.raises(LiveConfigError, match="system-wide"):
                await session.run_one("operations", "apt.packages", "sw", sw_data)
            with pytest.raises(LiveConfigError, match="operations:apt.packages/sw") as exc_info:
                await session.run_all([iso_case, sw_case])
            assert "files.file" not in str(exc_info.value)
            assert session.reports == []
            assert session.touched_hosts == set()

    asyncio.run(_check())
    assert len(doubles) == 1
    assert all(call == "aclose" for call in doubles[0].calls)
    assert LIVE_COUNTERS.to_dict()["executed_pairs"] == 0


def test_pytest_gate_and_unarmed_tripwire_subprocesses(tmp_path):
    env = dict(os.environ)
    env.pop("REEMOTE_LIVE_INVENTORY", None)
    env.pop("REEMOTE_LIVE_ALLOW_SYSTEM_WIDE", None)

    def _run_pytest(*args: str):
        return subprocess.run(
            [sys.executable, "-c", TRIPWIRE_SCRIPT, *args, "-o", "addopts="],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    # 1. Unarmed explicit run passes all scenarios without --live-allow-system-wide.
    unarmed = _run_pytest("tests/fixtures/live", "-q")
    assert unarmed.returncode == 0, unarmed.stdout + unarmed.stderr
    assert "2351 passed" in unarmed.stdout
    assert "4 skipped" in unarmed.stdout  # dnf.module: EL10 retires modularity
    assert "executed_pairs=0" in unarmed.stdout
    assert "LIVE FIXTURES NOT ARMED" in unarmed.stdout

    # 2. Armed-looking selection with system-wide cases and no flag fails upfront
    # before any test runs (so nonexistent inventory is never even opened).
    gated = _run_pytest(
        "tests/fixtures/live",
        "-q",
        "--live-inventory",
        str(tmp_path / "nonexistent-inventory.json"),
    )
    assert gated.returncode == 4, gated.stdout + gated.stderr
    combined = gated.stdout + gated.stderr
    assert "INTERNALERROR" not in combined and "network operation forbidden" not in combined
    assert "system-wide live scenarios selected without --live-allow-system-wide" in combined
    assert "(1133 offending)" in combined
    assert "operations:apt.packages/install_hello_package" in combined
    assert "executed_pairs=0" in combined and "no tests ran" in combined

    # 3. Narrowing to a single system-wide case via -k reports just that offender.
    one = _run_pytest(
        "tests/fixtures/live",
        "-q",
        "--live-inventory",
        str(tmp_path / "nonexistent-inventory.json"),
        "-k",
        "test_install_hello_package",
    )
    assert one.returncode == 4, one.stdout + one.stderr
    assert "(1 offending)" in one.stderr and "install_hello_package" in one.stderr

    # 4. Narrowing to isolated-only cases passes the gate (then unarmed body path).
    # Combine narrowing with unarmed check separately so zero network is touched.
    narrowed_unarmed = _run_pytest(
        "tests/fixtures/live",
        "-q",
        "-k",
        "TestLiveOp_files or TestLiveFact_files",
    )
    assert narrowed_unarmed.returncode == 0, narrowed_unarmed.stdout + narrowed_unarmed.stderr
    assert "93 passed" in narrowed_unarmed.stdout
    assert re.search(r"[1-9]\d* skipped\b", narrowed_unarmed.stdout) is None
