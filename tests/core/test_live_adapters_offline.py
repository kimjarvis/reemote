# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Offline tests for tests/fixtures/live adapters, gates, and tripwires."""

from __future__ import annotations

import asyncio
import json
import os
import posixpath
import re
import shlex
import socket
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import asyncssh
import pytest
from reemote_testing.live import (
    LIVE_COUNTERS,
    LiveSession,
    ScenarioCase,
    SchemaError,
    check_manifest,
    validate_tree,
)

import tests.fixtures.live.conftest as live_conftest
import tests.fixtures.live.test_facts as live_test_facts
import tests.fixtures.live.test_operations as live_test_operations
from reemote.hosts import CommandError, Host
from reemote.modules.files.files import (
    ChmodCommand,
    FileCommand,
    MkdirCommand,
    PutCommand,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_ROOT = REPO_ROOT / "tests" / "fixtures" / "live"
EPL_LINES = (
    "# Copyright (c) 2026 Kim Jarvis.",
    "# SPDX-License-Identifier: EPL-2.0",
)
OS_RELEASE_TEXT = {
    "Ubuntu": "ID=ubuntu\nID_LIKE=debian\n",
    "RedHat": "ID=rhel\nID_LIKE=fedora\n",
    "Alpine": "ID=alpine\n",
}


class FakeLiveHost(Host):
    """Plain Host double driving the real send_command/fact code paths."""

    def _ensure_state(self) -> None:
        # Host has no __post_init__, so dataclass __init__ never calls ours.
        if "remote_files" in self.__dict__:
            return
        self.remote_files: dict[str, bytes] = {}
        self.file_stats: dict[str, dict[str, Any]] = {}
        self.directory_stats: dict[str, dict[str, Any]] = {}
        self.dirs: set[str] = {"/"}
        self.ran_shells: list[str] = []
        self.closed_count = 0
        self.fail_token: str | None = None
        self.password_hint = ""

    def login_path_visible(self, path: str) -> bool:
        return True

    def login_can_read(self, path: str) -> bool:
        return True

    def _write_file(self, path: str, data: bytes) -> None:
        self._ensure_state()
        self.remote_files[path] = data
        old = self.file_stats.get(path, {})
        self.file_stats[path] = {
            "user": old.get("user", "tester"),
            "group": old.get("group", "tester"),
            "mode": old.get("mode", 644),
            "size": len(data),
        }

    def _mkdir(self, path: str) -> None:
        self._ensure_state()
        self.dirs.add(path)
        self.directory_stats[path] = {"mode": 755}

    def execute_command(self, cmd: Any, *, sudo: bool = False, su: bool = False, doas: bool = False) -> None:
        self._ensure_state()
        if isinstance(cmd, PutCommand):
            cmd.src.seek(0)
            raw = cmd.src.read()
            data = raw.encode() if isinstance(raw, str) else bytes(raw)
            self._write_file(cmd.dest, data)
        elif isinstance(cmd, FileCommand):
            if not cmd.present:
                self.remote_files.pop(cmd.path, None)
                self.file_stats.pop(cmd.path, None)
            else:
                parent = posixpath.dirname(cmd.path)
                if parent and parent not in self.dirs:
                    raise CommandError(
                        self.name,
                        f"touch {cmd.path}",
                        1,
                        f"touch: cannot touch '{cmd.path}': No such file or directory",
                    )
                if cmd.path not in self.remote_files:
                    self._write_file(cmd.path, b"")
        elif isinstance(cmd, ChmodCommand):
            if cmd.path in self.file_stats:
                self.file_stats[cmd.path]["mode"] = int(cmd.mode)
        elif isinstance(cmd, MkdirCommand):
            self._mkdir(cmd.path)
        else:
            raise TypeError(f"unexpected command in fake live host: {cmd!r}")

    async def _run_shell(self, shell: str) -> Any:
        self._ensure_state()
        self.ran_shells.append(shell)
        if self.fail_token and self.fail_token in shell:
            return SimpleNamespace(
                exit_status=9,
                stdout="",
                stderr=f"oracle failed with password={self.password_hint}",
            )
        if shell == "true":
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        if shell == "cat /etc/os-release":
            return SimpleNamespace(
                exit_status=0,
                stdout=OS_RELEASE_TEXT.get(self.family or "Ubuntu", "ID=ubuntu\n"),
                stderr="",
            )
        if shell.startswith("mkdir -p"):
            tokens = shlex.split(shell.split(" && ", 1)[0])
            self._mkdir(tokens[-1])
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        if shell.startswith("printf ") and " > " in shell:
            target = shlex.split(shell.rsplit(" > ", 1)[1])[0]
            self._write_file(target, b"line one\nline two\n")
            return SimpleNamespace(exit_status=0, stdout="", stderr="")
        if shell.startswith("test -f "):
            target = shlex.split(shell[len("test -f ") :])[0]
            return SimpleNamespace(
                exit_status=0 if target in self.remote_files else 1,
                stdout="",
                stderr="",
            )
        if shell.startswith("test ! -e "):
            target = shlex.split(shell[len("test ! -e ") :])[0]
            return SimpleNamespace(
                exit_status=0 if target not in self.remote_files else 1,
                stdout="",
                stderr="",
            )
        if shell.startswith("cat "):
            target = shlex.split(shell[4:])[0]
            if target in self.remote_files:
                return SimpleNamespace(
                    exit_status=0,
                    stdout=self.remote_files[target].decode(),
                    stderr="",
                )
            return SimpleNamespace(exit_status=1, stdout="", stderr="cat: missing file")
        return SimpleNamespace(exit_status=0, stdout="", stderr="")

    async def aclose(self) -> None:
        self._ensure_state()
        self.closed_count += 1
        await super().aclose()


class _FakeConfig:
    def __init__(self, options: dict[str, Any]):
        self._options = options

    def getoption(self, name: str, default: Any = None) -> Any:
        return self._options.get(name, default)


@pytest.fixture
def _socket_tripwire(monkeypatch):
    def _forbidden(*args, **kwargs):
        raise AssertionError(f"network forbidden in offline test: {args!r}")

    monkeypatch.setattr(socket, "create_connection", _forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", _forbidden)
    monkeypatch.setattr(socket.socket, "connect", _forbidden)
    monkeypatch.setattr(asyncio, "open_connection", _forbidden)
    monkeypatch.setattr(asyncssh, "connect", _forbidden)
    LIVE_COUNTERS.reset()
    yield
    LIVE_COUNTERS.reset()


def _make_fake_live_session(
    monkeypatch,
    hosts: list[FakeLiveHost],
    entries: list[dict[str, Any]],
    *,
    fail_token: str | None = None,
):
    def _factory(inventory_path: str | None = None, **kwargs):
        kwargs.pop("inventory", None)

        def _host_factory(entry: dict[str, Any]) -> FakeLiveHost:
            host = FakeLiveHost.from_inventory(entry)
            host._ensure_state()
            host.password_hint = str(entry.get("connection", {}).get("password", ""))
            host.fail_token = fail_token
            hosts.append(host)
            return host

        return LiveSession(
            inventory=entries,
            host_factory=_host_factory,
            **kwargs,
        )

    monkeypatch.setattr(live_conftest, "LiveSession", _factory)


def _generated_methods(module: Any) -> list[tuple[Any, str]]:
    found = []
    for name, obj in sorted(vars(module).items()):
        if name.startswith("TestLive") and isinstance(obj, type):
            for mname in sorted(dir(obj)):
                if mname.startswith("test_") and callable(getattr(obj, mname)):
                    found.append((obj, mname))
    return found


def test_live_manifest_completeness_and_cli_validate_offline(_socket_tripwire):
    assert validate_tree(LIVE_ROOT) == []
    manifest = check_manifest(LIVE_ROOT / "manifest.json", LIVE_ROOT)
    assert set(manifest["facts"]) >= {"files.File", "files.FileContents"}
    assert set(manifest["operations"]) >= {"files.file", "files.put"}

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "reemote_testing.live",
            "validate",
            "--data-root",
            str(LIVE_ROOT),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Live validation OK" in proc.stdout


def test_explicit_live_and_offline_paths_collect_without_module_mismatch(_socket_tripwire):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/fixtures/live/test_facts.py",
            "tests/fixtures/live/test_operations.py",
            "tests/fixtures/modules/test_facts.py",
            "tests/fixtures/modules/test_operations.py",
            "--collect-only",
            "-q",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    assert "import file mismatch" not in proc.stderr
    assert "import file mismatch" not in proc.stdout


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


def test_unarmed_explicit_pytest_zero_network_and_notice(_socket_tripwire, tmp_path):
    env = dict(os.environ)
    env.pop("REEMOTE_LIVE_INVENTORY", None)
    env.pop("REEMOTE_LIVE_ALLOW_SYSTEM_WIDE", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            TRIPWIRE_SCRIPT,
            "tests/fixtures/live",
            "-q",
            "-o",
            "addopts=",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    expected_cases = sum(
        1
        for kind in ("facts", "operations")
        for c in live_conftest.discover_cases(kind)
        if c.status == "enabled"
    )
    assert f"{expected_cases} passed" in proc.stdout, proc.stdout
    expected_skipped = sum(
        1
        for kind in ("facts", "operations")
        for c in live_conftest.discover_cases(kind)
        if c.status != "enabled"
    )
    if expected_skipped:
        assert f"{expected_skipped} skipped" in proc.stdout, proc.stdout
    else:
        assert re.search(r"[1-9]\d* skipped", proc.stdout) is None
    assert live_conftest.UNARMED_NOTICE in proc.stdout
    assert "executed_pairs=0" in proc.stdout
    assert "selected_hosts=0" in proc.stdout


def test_default_pytest_config_excludes_live_tree(_socket_tripwire):
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    opts = data["tool"]["pytest"]["ini_options"]
    assert "tests/fixtures" in opts["norecursedirs"]
    assert not any("tests/fixtures" in item for item in opts.get("testpaths", []))


def test_layout_package_markers_and_epl_headers(_socket_tripwire):
    py_files = sorted(LIVE_ROOT.rglob("*.py"))
    assert py_files
    for path in py_files:
        rel = path.relative_to(LIVE_ROOT)
        lines = path.read_text(encoding="utf-8").splitlines()
        assert tuple(lines[:2]) == EPL_LINES, path
        if rel.name == "__init__.py" and rel.parent != Path("."):
            pytest.fail(f"__init__.py inside live data subtree: {path}")
    assert (LIVE_ROOT / "__init__.py").is_file()
    for ignored in LIVE_ROOT.rglob("__init__.py"):
        assert ignored == LIVE_ROOT / "__init__.py"


def test_armed_adapter_passes_all_smoke_cases_and_closes_hosts(_socket_tripwire, monkeypatch, tmp_path):
    inv = tmp_path / "inv.json"
    entries = [
        {
            "host": "u1",
            "family": "Ubuntu",
            "connection": {"host": "127.0.0.1", "password": "PwSuperSecret99"},
        },
        {
            "host": "a1",
            "family": "Alpine",
            "connection": {"host": "127.0.0.1", "password": "PwSuperSecret99"},
        },
    ]
    inv.write_text(json.dumps(entries), encoding="utf-8")
    hosts: list[FakeLiveHost] = []
    _make_fake_live_session(monkeypatch, hosts, entries)
    monkeypatch.setitem(
        live_conftest._STATE,
        "config",
        _FakeConfig({"live_inventory": str(inv), "live_capture": False}),
    )

    smoke_classes = {
        "TestLiveFact_files_File",
        "TestLiveFact_files_FileContents",
        "TestLiveOp_files_file",
        "TestLiveOp_files_put",
    }
    methods = [
        (cls, mname)
        for cls, mname in _generated_methods(live_test_facts)
        + _generated_methods(live_test_operations)
        if cls.__name__ in smoke_classes
    ]
    assert len(methods) >= 6
    for cls, mname in methods:
        case_instance = cls(methodName=mname)
        getattr(case_instance, mname)()

    assert hosts, "expected FakeLiveHost instances to be created"
    # Each host is used by cases matching its family; every opened session closes all hosts.
    assert all(h.closed_count >= 1 for h in hosts)
    counters = LIVE_COUNTERS.to_dict()
    # 4 scenarios cover all families (2 Ubuntu + 2 Alpine per case where matching),
    # and create_and_idempotent / regular_file / etc. all list Ubuntu + Alpine defaults.
    assert counters["failed_pairs"] == 0, counters
    assert counters["executed_pairs"] > 0


def test_armed_adapter_fails_loudly_and_redacts_and_na_passes(_socket_tripwire, monkeypatch, tmp_path):
    entries = [
        {
            "host": "u1",
            "family": "Ubuntu",
            "connection": {"host": "127.0.0.1", "password": "LeakMePassword42"},
        }
    ]
    hosts: list[FakeLiveHost] = []
    # fail_token matches the shell oracle so its stderr (with secret) surfaces.
    _make_fake_live_session(monkeypatch, hosts, entries, fail_token="cat ")
    monkeypatch.setitem(
        live_conftest._STATE,
        "config",
        _FakeConfig({"live_inventory": str(tmp_path / "unused.json"), "live_capture": False}),
    )

    bad_case = ScenarioCase(
        kind="facts",
        key="files.File",
        case_name="bad_expect",
        data=None,
        status="enabled",
        path=str(tmp_path / "bad.yaml"),
    )
    (tmp_path / "bad.yaml").write_text(
        "setup:\n"
        "  - op: files.put\n"
        "    kwargs:\n"
        '      src: "io:hello"\n'
        '      dest: "${RUN_DIR}/x.txt"\n'
        'arg: "${RUN_DIR}/x.txt"\nexpect:\n  contains: {mode: 644}\n'
        "  shell:\n    - cmd: \"cat '${RUN_DIR}/x.txt'\"\n",
        encoding="utf-8",
    )
    _, test_method = live_conftest.make_case_test(bad_case)
    test_method.__name__ = "test_bad"
    holder = unittest.TestCase("run")
    bound = test_method.__get__(holder, unittest.TestCase)
    with pytest.raises(AssertionError) as exc_info:
        bound()
    message = str(exc_info.value)
    assert "LeakMePassword42" not in message
    assert "***REDACTED***" in message
    assert "host=u1" in message

    # not_applicable family mismatch on matching scenario is a clean pass.
    na_case = ScenarioCase(
        kind="facts",
        key="files.File",
        case_name="alpine_only",
        data=None,
        status="enabled",
        path=str(tmp_path / "na.yaml"),
    )
    (tmp_path / "na.yaml").write_text(
        'families: [Alpine]\narg: "/tmp/x"\nexpect:\n  contains: {mode: 644}\n',
        encoding="utf-8",
    )
    _, na_method = live_conftest.make_case_test(na_case)
    na_method.__get__(holder, unittest.TestCase)()

    # Disabled case skips via skipTest.
    dis_case = ScenarioCase(
        kind="facts",
        key="files.File",
        case_name="off",
        data=None,
        status="disabled",
        reason="not ready",
    )
    _, dis_method = live_conftest.make_case_test(dis_case)
    with pytest.raises(unittest.SkipTest):
        dis_method.__get__(holder, unittest.TestCase)()


def test_discovery_defers_bad_yaml_to_its_own_test_and_disabled_skips(
    _socket_tripwire, monkeypatch, tmp_path
):
    root = tmp_path / "live"
    (root / "files/File").mkdir(parents=True)
    (root / "files/File/broken.yaml").write_text("expect: {}\n", encoding="utf-8")
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "facts": {
                    "files.File": {"status": "enabled"},
                    "files.FileContents": {"status": "disabled", "reason": "todo"},
                },
                "operations": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(live_conftest, "LIVE_DATA_FOLDER", root)
    monkeypatch.setattr(live_conftest, "MANIFEST_PATH", root / "manifest.json")
    live_conftest.check_live_manifest()

    fact_cases = live_conftest.discover_cases("facts")
    enabled = [c for c in fact_cases if c.status == "enabled"]
    disabled = [c for c in fact_cases if c.status == "disabled"]
    assert len(enabled) == 1 and len(disabled) == 1

    monkeypatch.setitem(
        live_conftest._STATE,
        "config",
        _FakeConfig({"live_inventory": "/nonexistent/inv.json"}),
    )
    # Validation failure (or inventory file read) fails inside this test only:
    # broken.yaml fails schema validation before LiveSession is constructed.
    _, broken_method = live_conftest.make_case_test(enabled[0])
    holder = unittest.TestCase("run")
    with pytest.raises(SchemaError):
        broken_method.__get__(holder, unittest.TestCase)()

    _, dis_method = live_conftest.make_case_test(disabled[0])
    with pytest.raises(unittest.SkipTest, match="todo"):
        dis_method.__get__(holder, unittest.TestCase)()
