# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Fixture fact tests generated from tests/fixtures/facts/."""

import json
import re
import unittest
from pathlib import Path

from reemote_testing.facts import make_fact_tests

FACTS_BASE_IMPORT_PATH = "reemote.modules"
FIXTURES_ROOT = Path(__file__).resolve().parent.parent
FACTS_TESTS_BASE_FOLDER = FIXTURES_ROOT / "facts"
MANIFEST = json.loads(
    (FIXTURES_ROOT / "manifest.json").read_text(encoding="utf-8")
)["facts"]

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


fact_dirs = sorted(
    p.name for p in FACTS_TESTS_BASE_FOLDER.iterdir() if p.is_dir()
)
if set(fact_dirs) != set(MANIFEST):
    raise RuntimeError(
        f"manifest/facts mismatch: "
        f"missing={set(fact_dirs) - set(MANIFEST)}, "
        f"extra={set(MANIFEST) - set(fact_dirs)}"
    )
_validate_manifest(MANIFEST)


def _disabled_case(reason: str):
    class TestDisabled(unittest.TestCase):
        def test_disabled(self):
            self.skipTest(reason)

    return TestDisabled


for fact_name in fact_dirs:
    entry = MANIFEST[fact_name]
    cls_name = "TestFact_" + re.sub(r"\W", "_", fact_name)
    if entry["status"] == "disabled":
        cls = _disabled_case(entry["reason"])
    else:
        cls = make_fact_tests(
            FACTS_BASE_IMPORT_PATH,
            fact_name,
            FACTS_TESTS_BASE_FOLDER / fact_name,
            target_name=entry.get("target"),
            family=entry.get("family", "Ubuntu"),
        )
    cls.__name__ = cls_name
    globals()[cls_name] = cls
    del cls
