# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Pytest options and thin adapters for live fixture scenarios.

Unarmed runs (no ``--live-inventory`` or ``REEMOTE_LIVE_INVENTORY``) return from
test bodies before constructing ``LiveSession``/``Host`` objects or touching
``asyncssh``, so explicit invocation performs zero network I/O.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import unittest
from pathlib import Path
from typing import Any

import pytest
import yaml
from reemote_testing.live import (
    LIVE_COUNTERS,
    LiveSession,
    ScenarioCase,
    SchemaError,
    check_manifest,
)
from reemote_testing.live.manifest import (
    entry_defaults,
    load_manifest,
    validated_case_data,
)

LIVE_DATA_FOLDER = Path(__file__).resolve().parent
MANIFEST_PATH = LIVE_DATA_FOLDER / "manifest.json"
SCENARIO_SUFFIXES = (".yaml", ".yml", ".json")
UNARMED_NOTICE = (
    "LIVE FIXTURES NOT ARMED: pass --live-inventory PATH (or REEMOTE_LIVE_INVENTORY) "
    "to run; 0 live cases executed."
)
FAMILIES = ("Ubuntu", "RedHat", "Alpine")

_STATE: dict[str, Any] = {"config": None, "unarmed_cases": 0, "armed_cases": 0}


def pytest_addoption(parser: Any) -> None:
    group = parser.getgroup("live-fixtures", "Live fixture runs on real SSH hosts")
    group.addoption(
        "--live-inventory",
        action="store",
        default=None,
        help="Path to an SSH inventory JSON file (or REEMOTE_LIVE_INVENTORY env var).",
    )
    group.addoption(
        "--live-allow-system-wide",
        action="store_true",
        default=False,
        help="Allow system-wide tier scenarios (or REEMOTE_LIVE_ALLOW_SYSTEM_WIDE=1).",
    )
    group.addoption(
        "--live-family",
        action="append",
        default=None,
        choices=FAMILIES,
        help="Only run on selected host families (repeatable).",
    )
    group.addoption(
        "--live-host",
        action="append",
        default=None,
        help="Only run on hosts matching name or glob (repeatable).",
    )
    group.addoption(
        "--live-capture",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable diagnostic capture on failure (default: true).",
    )


def pytest_configure(config: Any) -> None:
    _STATE["config"] = config


def pytest_unconfigure(config: Any) -> None:
    if _STATE.get("config") is config:
        _STATE["config"] = None


def _option(name: str, default: Any = None) -> Any:
    config = _STATE.get("config")
    if config is None:
        return default
    value = config.getoption(name, default)
    return default if value is None else value


def live_inventory_path() -> str | None:
    value = _option("live_inventory") or os.environ.get("REEMOTE_LIVE_INVENTORY") or ""
    value = str(value).strip()
    return value or None


def live_allow_system_wide() -> bool:
    env_flag = os.environ.get("REEMOTE_LIVE_ALLOW_SYSTEM_WIDE", "").strip().lower()
    return bool(_option("live_allow_system_wide", False)) or env_flag in ("1", "true", "yes")


def pytest_sessionfinish(session: Any, exitstatus: Any) -> None:
    counters = LIVE_COUNTERS.to_dict()
    print(
        "\nLIVE FIXTURES COUNTERS: "
        + " ".join(f"{key}={value}" for key, value in counters.items()),
        flush=True,
    )
    if not live_inventory_path():
        print(UNARMED_NOTICE, flush=True)


def check_live_manifest() -> dict[str, Any]:
    """Import-time manifest structure and disk-completeness gate (offline only)."""
    return check_manifest(MANIFEST_PATH, LIVE_DATA_FOLDER)


def _case_files(leaf_dir: Path) -> list[Path]:
    if not leaf_dir.is_dir():
        return []
    return sorted(
        (
            path
            for path in leaf_dir.iterdir()
            if path.is_file() and path.suffix in SCENARIO_SUFFIXES
        ),
        key=lambda path: path.name,
    )


def discover_cases(kind: str) -> list[ScenarioCase]:
    """Discover scenario cases from filenames only; YAML is read in test bodies."""
    manifest = load_manifest(MANIFEST_PATH)
    cases: list[ScenarioCase] = []
    for key, entry in sorted(manifest[kind].items()):
        module_name, attr_name = key.rsplit(".", 1)
        leaf_dir = LIVE_DATA_FOLDER / module_name / attr_name
        files = _case_files(leaf_dir)
        status = entry["status"]
        reason = entry.get("reason")
        target = entry.get("target")
        defaults = entry_defaults(entry)
        if not files:
            if status == "disabled":
                cases.append(
                    ScenarioCase(
                        kind=kind,
                        key=key,
                        case_name="disabled",
                        data=None,
                        status=status,
                        reason=reason,
                        target=target,
                        defaults=defaults,
                    )
                )
            continue
        for path in files:
            cases.append(
                ScenarioCase(
                    kind=kind,
                    key=key,
                    case_name=path.stem,
                    data=None,
                    status=status,
                    reason=reason,
                    target=target,
                    defaults=defaults,
                    path=str(path),
                )
            )
    return cases


def _read_case_yaml(case: ScenarioCase) -> Any:
    try:
        return yaml.safe_load(Path(case.path or "").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SchemaError(f"cannot read live scenario {case.path}: {exc}") from exc


def _case_with_data(case: ScenarioCase) -> ScenarioCase:
    return ScenarioCase(
        kind=case.kind,
        key=case.key,
        case_name=case.case_name,
        data=_read_case_yaml(case),
        status=case.status,
        reason=case.reason,
        target=case.target,
        defaults=case.defaults,
        path=case.path,
    )


def pytest_runtestloop(session: Any) -> None:
    """Design 5: armed system-wide selection without flag fails before any test.

    Lists every offending scenario ID and never silently skips them. Runs after
    `-k`/path selection, so narrowed runs only gate what was actually selected.
    """
    if not live_inventory_path() or live_allow_system_wide():
        return
    offending: list[str] = []
    for item in session.items:
        cls = getattr(item, "cls", None)
        mapping = getattr(cls, "_live_cases_by_method", {})
        case = mapping.get(item.name)
        if case is None or case.status != "enabled":
            continue
        prepared = _case_with_data(case)
        _, validated_data = validated_case_data(prepared)
        if validated_data["tier"] == "system-wide":
            offending.append(prepared.scenario_id)
    if offending:
        raise pytest.UsageError(
            "system-wide live scenarios selected without --live-allow-system-wide "
            f"({len(offending)} offending): {sorted(offending)}. Pass "
            "--live-allow-system-wide or narrow the selection with -k / paths."
        )


def make_case_test(case: ScenarioCase):
    """Build one synchronous unittest.TestCase method for a scenario case."""

    async def _run_armed(data: Any):
        inv = live_inventory_path()
        async with LiveSession(
            inventory_path=inv,
            allow_system_wide=live_allow_system_wide(),
            families=_option("live_family") or None,
            host_filters=_option("live_host") or None,
            capture_enabled=bool(_option("live_capture", True)),
        ) as session:
            batch = await session.run_one(
                case.kind,
                case.key,
                case.case_name,
                data,
                status=case.status,
                reason=case.reason,
                target=case.target,
                defaults=case.defaults,
            )
            detail = None
            if batch.status not in ("passed", "not_applicable", "skipped"):
                passed_hosts = sum(1 for r in batch.reports if r.status == "passed")
                lines = [
                    (
                        f"{case.scenario_id}: batch status={batch.status}, "
                        f"{passed_hosts}/{len(batch.reports)} hosts passed"
                    )
                ]
                for report in batch.reports:
                    lines.append(
                        f"host={report.host_name} family={report.family} "
                        f"status={report.status} phase={report.phase} "
                        f"error_type={report.error_type} error={report.error_message} "
                        f"secondary_error={report.secondary_error} "
                        f"capture={report.capture_path} message={report.message}"
                    )
                    if report.traceback_tail:
                        lines.append(report.traceback_tail)
                detail = session.redact("\n".join(lines))
            return batch.status, batch.reason, detail

    def test_live_case(self) -> None:
        if case.status == "disabled":
            self.skipTest(case.reason or "disabled in live manifest")
        if not live_inventory_path():
            _STATE["unarmed_cases"] += 1
            return
        _STATE["armed_cases"] += 1
        prepared = _case_with_data(case)
        data = prepared.data
        # Design 9.2 step 3: schema-validate before opening a LiveSession.
        validated_case_data(prepared)
        status, reason, detail = asyncio.run(_run_armed(data))
        if status == "passed":
            return
        if status == "not_applicable":
            if reason:
                print(f"Live scenario not applicable: {reason}")
            return
        if status == "skipped":
            self.skipTest(reason or "skipped by live manifest")
        raise AssertionError(detail or f"{case.scenario_id} failed with status {status}")

    method_name = "test_" + re.sub(r"\W", "_", case.case_name)
    test_live_case.__name__ = method_name
    test_live_case.__qualname__ = method_name
    return method_name, test_live_case


def build_test_classes(kind: str) -> dict[str, type]:
    """Build TestLiveFact_<module>_<attr> / TestLiveOp_<module>_<op> classes."""
    label = "Fact" if kind == "facts" else "Op"
    grouped: dict[str, list[ScenarioCase]] = {}
    for case in discover_cases(kind):
        grouped.setdefault(case.key, []).append(case)

    classes: dict[str, type] = {}
    for key in sorted(grouped):
        safe_key = re.sub(r"\W", "_", key)
        cls_name = f"TestLive{label}_{safe_key}"
        namespace: dict[str, Any] = {
            "__module__": f"tests.fixtures.live.{kind}",
            "_live_cases_by_method": {},
        }
        for case in grouped[key]:
            method_name, method = make_case_test(case)
            namespace[method_name] = method
            namespace["_live_cases_by_method"][method_name] = case
        classes[cls_name] = type(cls_name, (unittest.TestCase,), namespace)
    return classes
