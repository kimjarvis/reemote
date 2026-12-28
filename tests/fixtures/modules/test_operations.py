# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Fixture operation tests generated from tests/fixtures/modules/<module>/."""

import json
import re
import unittest
from pathlib import Path

from reemote_testing.operations import make_operation_tests

OPS_BASE_IMPORT_PATH = "reemote.modules"
MODULES_DATA_FOLDER = Path(__file__).resolve().parent
FIXTURES_ROOT = MODULES_DATA_FOLDER.parent
_MANIFEST_DOC = json.loads(
    (FIXTURES_ROOT / "manifest.json").read_text(encoding="utf-8")
)
MANIFEST = _MANIFEST_DOC["operations"]
OTHER_MANIFEST = _MANIFEST_DOC["facts"]

_VALID_STATUSES = {"enabled", "alias", "disabled"}


def _validate_manifest(entries):
    problems = []
    for name, entry in entries.items():
        if not isinstance(entry, dict):
            problems.append(f"{name}: entry must be an object")
            continue
        status = entry.get("status")
        if status not in _VALID_STATUSES:
            problems.append(f"{name}: invalid status {status!r}")
            continue
        if status == "alias":
            target = entry.get("target")
            if not isinstance(target, str) or not target:
                problems.append(f"{name}: alias requires non-empty target")
        if status == "disabled":
            reason = entry.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                problems.append(f"{name}: disabled requires non-empty reason")
    if problems:
        raise RuntimeError("Invalid manifest entries:\n" + "\n".join(problems))


_validate_manifest(MANIFEST)


def _discover_fixture_dirs(modules_folder: Path) -> dict[str, Path]:
    """Map '<module>.<attr>' keys to flat per-module fixture folders."""
    found: dict[str, Path] = {}
    for module_dir in sorted(modules_folder.iterdir()):
        if not module_dir.is_dir() or module_dir.name == "__pycache__":
            continue
        stray_files = [p.name for p in module_dir.iterdir() if p.is_file()]
        if stray_files:
            raise RuntimeError(
                f"unexpected files in module folder {module_dir}: {stray_files}"
            )
        for fixture_dir in sorted(module_dir.iterdir()):
            if not fixture_dir.is_dir() or fixture_dir.name == "__pycache__":
                continue
            key = f"{module_dir.name}.{fixture_dir.name}"
            if key in found:
                raise RuntimeError(f"duplicate fixture folder key {key!r}")
            found[key] = fixture_dir
    return found


def _check_manifest_matches_disk(
    fact_manifest: dict,
    operation_manifest: dict,
    modules_folder: Path,
) -> dict[str, Path]:
    collision = set(fact_manifest) & set(operation_manifest)
    if collision:
        raise RuntimeError(
            "fact and operation entries share a flat fixture folder: "
            f"{sorted(collision)}"
        )
    found = _discover_fixture_dirs(modules_folder)
    expected = set(fact_manifest) | set(operation_manifest)
    # Disabled entries emit skip-only cases and need no fixture folder on disk.
    required = {
        name
        for manifest in (fact_manifest, operation_manifest)
        for name, entry in manifest.items()
        if entry["status"] != "disabled"
    }
    missing = required - set(found)
    unclassified = set(found) - expected
    if missing or unclassified:
        raise RuntimeError(
            "manifest/fixtures mismatch: "
            f"missing_on_disk={sorted(missing)}, "
            f"unclassified_on_disk={sorted(unclassified)}"
        )
    return found


_fixture_dirs = _check_manifest_matches_disk(
    MANIFEST, OTHER_MANIFEST, MODULES_DATA_FOLDER
)


def _disabled_case(reason: str):
    class TestDisabled(unittest.TestCase):
        def test_disabled(self):
            self.skipTest(reason)

    return TestDisabled


for operation_name in sorted(MANIFEST):
    entry = MANIFEST[operation_name]
    cls_name = "TestOp_" + re.sub(r"\W", "_", operation_name)
    if entry["status"] == "disabled":
        cls = _disabled_case(entry["reason"])
    else:
        cls = make_operation_tests(
            OPS_BASE_IMPORT_PATH,
            operation_name,
            _fixture_dirs[operation_name],
            target_name=entry.get("target"),
            family=entry.get("family", "Ubuntu"),
            allowed_dropped_kwargs=entry.get("allowed_dropped_kwargs", ()),
            elevated=entry.get("elevated", False),
            time=entry.get("time"),
        )
    cls.__name__ = cls_name
    globals()[cls_name] = cls
    del cls
