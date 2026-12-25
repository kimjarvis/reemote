# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Live operation scenario tests from tests/fixtures/live/<module>/<op>/"""

from tests.fixtures.live.conftest import (
    build_test_classes,
    check_live_manifest,
)

check_live_manifest()
globals().update(build_test_classes("operations"))
