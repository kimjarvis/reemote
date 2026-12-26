# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the ``FindInFile`` ``SimulatedHost`` ``grep_lines`` seam.

Real-transport ``grep`` command construction (interpolation, ``extended_regex``,
quoting) and output/sentinel parsing live in the YAML fixtures under
``tests/fixtures/modules/files/FindInFile/``. Retained here: the
``(path, pattern)``-keyed seam ([] vs None vs absent key, copy-on-read) and
``gather_fact`` argument forwarding.
"""

from reemote.drivers import gather_fact
from reemote.modules.files.files import FindInFile
from tests.simulated_host import SimulatedHost

PATH = "/home/reemote/mylink"


MATCHES = ["thing test thing", "another test"]


async def test_find_in_file_reads_the_path_pattern_keyed_seam():
    host = SimulatedHost(name="h", grep_lines={(PATH, "test"): MATCHES})
    assert await FindInFile.process(host, PATH, "test") == MATCHES
    # The pattern is part of the question: another pattern is unseeded.
    assert await FindInFile.process(host, PATH, "other") is None


async def test_find_in_file_seam_distinguishes_empty_from_absent():
    # [] = the file exists but nothing matches; an absent key = missing.
    host = SimulatedHost(name="h", grep_lines={(PATH, "test"): []})
    assert await FindInFile.process(host, PATH, "test") == []
    assert await FindInFile.process(host, "/no/such/file", "test") is None


async def test_find_in_file_seam_returns_a_copy():
    host = SimulatedHost(name="h", grep_lines={(PATH, "test"): MATCHES})
    lines = await FindInFile.process(host, PATH, "test")
    lines.append("injected")
    assert host.grep_lines[(PATH, "test")] == MATCHES


async def test_find_in_file_gather_fact_forwards_path_and_pattern():
    hosts = [
        SimulatedHost(name="web1", grep_lines={(PATH, "test"): MATCHES}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, FindInFile, PATH, "test") == {
        "web1": MATCHES,
        "web2": None,
    }
