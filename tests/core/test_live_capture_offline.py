# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for Phase 4 live capture, redaction, and isolated promotion in reemote."""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import reemote_testing.live as live_pkg
import yaml
from reemote_testing.live import (
    LiveSession,
    process_pending_candidates,
    promote_candidate,
)
from reemote_testing.live import cli as live_cli

from reemote.hosts import Host

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_SRC = REPO_ROOT / "tests" / "fixtures"

PASSWORD = "LiveHarvestSecret42!"
PASSPHRASE = "LivePassphrase99#"
SUDO_PASSWORD = "SudoSecret777!"


class _FakeWorld:
    def __init__(self):
        self.exists = True
        self.fail_matching: list[str] = []
        self.fail_stderr = ""

    def __call__(self, shell: str) -> SimpleNamespace:
        if shell == "cat /etc/os-release":
            return SimpleNamespace(
                exit_status=0, stdout='NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n', stderr=""
            )
        if shell.startswith("command -v "):
            return SimpleNamespace(
                exit_status=0, stdout=f"/usr/bin/{shell.split()[-1]}\n", stderr=""
            )
        if "stat -c" in shell:
            m = re.search(r"ls -ld (.+) \)$", shell)
            quoted = m.group(1) if m else "'/tmp/x'"
            out = (
                "user=root group=root mode=-rw-r--r-- atime=1700000000 "
                f"mtime=1700000000 ctime=1700000000 size=5 {quoted}\n"
                if self.exists
                else ""
            )
            return SimpleNamespace(exit_status=0, stdout=out, stderr="")
        if "#reemote-path-hidden" in shell:
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        if any(needle in shell for needle in self.fail_matching):
            return SimpleNamespace(exit_status=1, stdout="", stderr=self.fail_stderr)
        if re.search(r"(^|\s|/)touch(\s|$)", shell):
            self.exists = True
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        return SimpleNamespace(exit_status=0, stdout="", stderr="")


@pytest.fixture
def fake_world(monkeypatch) -> _FakeWorld:
    world = _FakeWorld()

    async def fake_transport(self, shell: str):
        return world(shell)

    monkeypatch.setattr(Host, "_run_shell", fake_transport)
    return world


def test_phase4_pin_and_exports():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["tool"]["uv"]["sources"]["reemote-testing"]["tag"] == "v0.4.0"
    import importlib.metadata as md

    assert md.version("reemote-testing") == "0.4.0"
    for name in (
        "RecordingHost",
        "RecordingFactCache",
        "recording_window",
        "replay_candidate_snapshot",
        "process_pending_candidates",
        "promote_candidate",
        "write_diagnostic_bundle",
        "buffer_harvest_snapshot",
        "guard_capture_root",
        "CaptureRefusedError",
    ):
        assert hasattr(live_pkg, name), f"missing live export {name}"
        assert name in live_pkg.__all__


def test_live_fixtures_doc_and_nav_consistent():
    doc = (REPO_ROOT / "docs" / "live-fixtures.md").read_text(encoding="utf-8")
    assert doc.startswith("# Live Fixtures\n")
    from tests.navigation import nav_targets

    assert "live-fixtures.md" in nav_targets()

    parser = live_cli._build_parser()
    # Both run and harvest exist, expose documented filters, and require -i.
    subparsers_action = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    assert {"validate", "run", "harvest", "seeds"} <= set(subparsers_action.choices)
    for subcommand in ("run", "harvest"):
        sp = subparsers_action.choices[subcommand]
        actions = sp._actions
        opt_strings = {s for action in actions for s in action.option_strings}
        for flag in ("-i", "--inventory", "--module", "--attr", "--kind", "-k", "--allow-system-wide"):
            assert flag in opt_strings, (subcommand, flag)
        inv_action = next(a for a in actions if "--inventory" in a.option_strings)
        assert inv_action.required is True
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args([subcommand])
        assert exc_info.value.code == 2
        assert subcommand in doc


def _harvest_fake_candidates(tmp_path: Path, fake_world: _FakeWorld) -> Path:
    entries = [{"host": "h1", "family": "Ubuntu", "connection": {"address": "127.0.0.1"}}]
    spool = tmp_path / "spool"

    async def run():
        async with LiveSession(
            entries=entries,
            capture_enabled=True,
            harvest_enabled=True,
            capture_dir=spool,
        ) as session:
            fact_batch = await session.run_one(
                "facts",
                "files.File",
                "live_regular",
                {
                    "tier": "isolated",
                    "families": ["Ubuntu"],
                    "arg": ["${RUN_DIR}/probe.txt"],
                    "expect": {"contains": {"user": "root", "size": 5}},
                },
            )
            assert fact_batch.status == "passed", fact_batch.reports[0].error_message
            fake_world.exists = False
            op_batch = await session.run_one(
                "operations",
                "files.file",
                "live_create",
                {
                    "tier": "isolated",
                    "families": ["Ubuntu"],
                    "sudo": True,
                    "kwargs": {
                        "path": "${RUN_DIR}/managed.txt",
                        "mode": 644,
                        "create_remote_dir": False,
                    },
                    "expect": {"changed": True},
                },
            )
            assert op_batch.status == "passed", op_batch.reports[0].error_message
            assert session.pending_candidates
            return list(session.pending_candidates)

    snapshots = asyncio.run(run())
    report = process_pending_candidates(snapshots, spool, secrets=set())
    assert report["verified_count"] == 2, report
    assert report["rejected_count"] == 0
    return spool


def test_promoted_live_candidates_pass_real_offline_loaders_in_isolated_copy(
    tmp_path, fake_world, monkeypatch
):
    """Verified live captures promoted into an isolated fixture copy pass offline CI loaders."""
    real_manifest_before = (FIXTURES_SRC / "manifest.json").read_bytes()
    spool = _harvest_fake_candidates(tmp_path, fake_world)

    # Build an isolated copy of reemote's real offline fixture tree and loaders.
    iso_root = tmp_path / "isolated-reemote"
    dst_fixtures = iso_root / "tests" / "fixtures"
    dst_modules = dst_fixtures / "modules"
    shutil.copytree(
        FIXTURES_SRC / "modules",
        dst_modules,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for rel in ("__init__.py", "fixtures/__init__.py", "fixtures/manifest.json"):
        shutil.copy2(REPO_ROOT / "tests" / rel, iso_root / "tests" / rel)
    for loader in ("test_facts.py", "test_operations.py"):
        shutil.copy2(FIXTURES_SRC / "modules" / loader, dst_modules / loader)

    index = json.loads((spool / "verified" / "promotion.json").read_text(encoding="utf-8"))
    assert index["verified"] is True and index["count"] == 2
    meta_by_key = {m["manifest_key"]: (fn, m) for fn, m in index["candidates"].items()}
    assert {"files.File", "files.file"} <= set(meta_by_key)

    fact_stem = "live_harvest_promoted_fact"
    op_stem = "live_harvest_promoted_op"
    promoted_fact = promote_candidate(
        spool / "verified" / meta_by_key["files.File"][0],
        repo_root=iso_root,
        target_name=fact_stem,
    )
    promoted_op = promote_candidate(
        spool / "verified" / meta_by_key["files.file"][0],
        repo_root=iso_root,
        target_name=op_stem,
    )
    for target in (promoted_fact, promoted_op):
        data = yaml.safe_load(target.read_text(encoding="utf-8"))
        assert "capture" not in data

    manifest = json.loads((dst_fixtures / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["facts"]["files.File"]["status"] == "enabled"
    assert manifest["operations"]["files.file"]["status"] == "enabled"

    # Importing the copied loaders enforces manifest/disk completeness at import time;
    # pytest collection then executes the promoted cases via the real offline factories.
    import os

    env = dict(os.environ)
    src_root = str(REPO_ROOT / "src")
    engine_root = str(Path(live_pkg.__file__).resolve().parents[2])
    env["PYTHONPATH"] = f"{src_root}:{iso_root}:{engine_root}"
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(dst_modules / "test_facts.py"),
            str(dst_modules / "test_operations.py"),
            "-q",
            "-k",
            f"{fact_stem} or {op_stem}",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(iso_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    m = re.search(r"(\d+) passed", combined)
    assert m and int(m.group(1)) >= 2, combined
    # Shared checkout's real manifest was never modified.
    assert (FIXTURES_SRC / "manifest.json").read_bytes() == real_manifest_before


def test_redaction_of_secrets_in_candidates_bundles_and_reports(tmp_path, fake_world):
    """Secrets are stripped from verified YAML, failure JSON bundles, and report strings."""
    fake_world.fail_matching = ["fail-with-secret-stderr"]
    fake_world.fail_stderr = (
        f"password={PASSWORD} pass={PASSPHRASE} sudo={SUDO_PASSWORD} "
        f"b64={base64.b64encode(PASSWORD.encode()).decode()}"
    )
    entries = [
        {
            "host": "sec-host",
            "family": "Ubuntu",
            "connection": {
                "address": "127.0.0.1",
                "username": "tester",
                "password": PASSWORD,
                "passphrase": PASSPHRASE,
            },
            "privilege": {"sudo_password": SUDO_PASSWORD},
        }
    ]
    spool = tmp_path / "sec-spool"

    async def run():
        async with LiveSession(
            entries=entries, capture_enabled=True, harvest_enabled=False, capture_dir=spool
        ) as session:
            fail_batch = await session.run_one(
                "facts",
                "files.File",
                "failing",
                {
                    "tier": "isolated",
                    "families": ["Ubuntu"],
                    "arg": ["${RUN_DIR}/probe.txt"],
                    "expect": {"shell": [{"cmd": "fail-with-secret-stderr", "exit_status": 0}]},
                },
            )
            return fail_batch.reports[0], session.secrets, session.summary_counters()

    rep, secrets, counters = asyncio.run(run())
    assert rep.status == "failed" and counters["failed_pairs"] == 1
    assert rep.capture_path and Path(rep.capture_path).is_file()
    bundle_text = Path(rep.capture_path).read_text(encoding="utf-8")
    for secret in (PASSWORD, PASSPHRASE, SUDO_PASSWORD):
        assert secret not in bundle_text
        assert base64.b64encode(secret.encode()).decode() not in bundle_text
        assert secret not in (rep.error_message or "")
        assert secret not in (rep.traceback_tail or "")

    # Candidate replay runs before redaction; a secret in an ignored field (stderr
    # on exit 0) is redacted in the verified YAML output.
    fake_world.fail_matching.clear()
    # Use a valid primary command for files.File via real fact run, then inject stderr secret.
    async def get_clean_snap():
        async with LiveSession(
            entries=entries, capture_enabled=False, harvest_enabled=True, capture_dir=tmp_path / "s2"
        ) as session:
            b = await session.run_one(
                "facts",
                "files.File",
                "clean",
                {
                    "tier": "isolated",
                    "families": ["Ubuntu"],
                    "arg": ["/tmp/clean-p"],
                    "expect": {"contains": {"user": "root"}},
                },
            )
            assert b.status == "passed"
            return next(iter(session.pending_candidates))

    clean = asyncio.run(get_clean_snap())
    clean["candidate"]["stderr"] = f"note: token={PASSWORD} and {PASSPHRASE}"
    cand_report = process_pending_candidates([clean], tmp_path / "redacted-spool", secrets=secrets)
    assert cand_report["verified_count"] == 1, cand_report
    yaml_text = (tmp_path / "redacted-spool" / "verified" / cand_report["verified"][0]).read_text()
    assert PASSWORD not in yaml_text and PASSPHRASE not in yaml_text
    assert "***REDACTED***" in yaml_text


def test_private_key_payload_refuses_bundle(tmp_path, fake_world):
    pem = (
        "-----BEGIN OPENSSH PRIVATE KEY-----\n"
        "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZWQyNTUxOQAA\n"
        "-----END OPENSSH PRIVATE KEY-----"
    )
    entries = [
        {
            "host": "k1",
            "family": "Ubuntu",
            "connection": {"address": "127.0.0.1", "username": "u", "private_key": pem},
        }
    ]
    fake_world.fail_matching = ["trigger-key-leak"]
    fake_world.fail_stderr = f"leaked:\n{pem}"
    spool = tmp_path / "key-spool"

    async def run():
        async with LiveSession(
            entries=entries, capture_enabled=True, harvest_enabled=False, capture_dir=spool
        ) as session:
            b = await session.run_one(
                "facts",
                "files.File",
                "keyfail",
                {
                    "tier": "isolated",
                    "families": ["Ubuntu"],
                    "arg": ["${RUN_DIR}/k"],
                    "expect": {"shell": [{"cmd": "trigger-key-leak", "exit_status": 0}]},
                },
            )
            return b.reports[0], session.close_errors

    rep, close_errors = asyncio.run(run())
    assert rep.status == "failed" and rep.capture_path is None
    assert any("refused" in msg for msg in close_errors)
    assert not list(spool.rglob("*.json"))


def test_live_cli_validate_offline_subprocess_green():
    proc = subprocess.run(
        [sys.executable, "-m", "reemote_testing.live", "validate"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Live validation OK" in proc.stdout
