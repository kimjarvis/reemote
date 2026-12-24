# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Fixture operation tests generated from tests/fixtures/operations/."""

import json
import re
import unittest
from pathlib import Path

from reemote_testing.operations import make_operation_tests

OPS_BASE_IMPORT_PATH = "reemote.modules"
FIXTURES_ROOT = Path(__file__).resolve().parent.parent
OPS_TESTS_BASE_FOLDER = FIXTURES_ROOT / "operations"
MANIFEST = json.loads(
    (FIXTURES_ROOT / "manifest.json").read_text(encoding="utf-8")
)["operations"]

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


operation_dirs = sorted(
    p.name for p in OPS_TESTS_BASE_FOLDER.iterdir() if p.is_dir()
)
if set(operation_dirs) != set(MANIFEST):
    raise RuntimeError(
        f"manifest/operations mismatch: "
        f"missing={set(operation_dirs) - set(MANIFEST)}, "
        f"extra={set(MANIFEST) - set(operation_dirs)}"
    )
_validate_manifest(MANIFEST)


def _disabled_case(reason: str):
    class TestDisabled(unittest.TestCase):
        def test_disabled(self):
            self.skipTest(reason)

    return TestDisabled


for operation_name in operation_dirs:
    entry = MANIFEST[operation_name]
    cls_name = "TestOp_" + re.sub(r"\W", "_", operation_name)
    if entry["status"] == "disabled":
        cls = _disabled_case(entry["reason"])
    else:
        cls = make_operation_tests(
            OPS_BASE_IMPORT_PATH,
            operation_name,
            OPS_TESTS_BASE_FOLDER / operation_name,
            target_name=entry.get("target"),
            family=entry.get("family", "Ubuntu"),
            allowed_dropped_kwargs=entry.get("allowed_dropped_kwargs", ()),
            elevated=entry.get("elevated", False),
            time=entry.get("time"),
        )
    cls.__name__ = cls_name
    globals()[cls_name] = cls
    del cls
