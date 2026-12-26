# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the ``FindInFiles`` ``SimulatedHost`` ``grep_files`` seam.

Real-transport ``grep -rlE`` command construction and line-list parsing live in
the YAML fixtures under ``tests/fixtures/modules/files/FindInFiles/``. Retained
here: the ``(path, pattern)``-keyed seam (absent key -> [], copy-on-read) and
``gather_fact`` argument forwarding.
"""

from reemote.drivers import gather_fact
from reemote.modules.files.files import FindInFiles
from tests.simulated_host import SimulatedHost

PATH = "/etc/php/conf.d"


PATTERN = "opcache.enable"


MATCHES = ["/etc/php/conf.d/10-opcache.ini", "/etc/php/conf.d/99-local.ini"]


async def test_find_in_files_reads_the_path_pattern_keyed_seam():
    host = SimulatedHost(name="h", grep_files={(PATH, PATTERN): MATCHES})
    assert await FindInFiles.process(host, PATH, PATTERN) == MATCHES
    # The pattern is part of the question: another pattern is unseeded -> [].
    assert await FindInFiles.process(host, PATH, "other") == []


async def test_find_in_files_seam_absent_key_reads_empty_not_none():
    # Unlike FindInFile, a recursive search always answers with a list.
    host = SimulatedHost(name="h")
    assert await FindInFiles.process(host, "/no/such/dir", PATTERN) == []


async def test_find_in_files_seam_returns_a_copy():
    host = SimulatedHost(name="h", grep_files={(PATH, PATTERN): MATCHES})
    paths = await FindInFiles.process(host, PATH, PATTERN)
    paths.append("/injected")
    assert host.grep_files[(PATH, PATTERN)] == MATCHES


async def test_find_in_files_gather_fact_forwards_path_and_pattern():
    hosts = [
        SimulatedHost(name="web1", grep_files={(PATH, PATTERN): MATCHES}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, FindInFiles, PATH, PATTERN) == {
        "web1": MATCHES,
        "web2": [],
    }
