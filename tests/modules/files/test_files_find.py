# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the find-path fact family's ``_parse_size`` and SimulatedHost seam.

Real-transport ``find`` command construction (filters, ``args`` guards,
quoting, ``quote_path=False``) and line-list parsing for ``FindFiles``,
``FindDirectories`` and ``FindLinks`` live in the YAML fixtures under
``tests/fixtures/modules/files/{FindFiles,FindDirectories,FindLinks}/``.
Retained here: pure ``_parse_size`` unit/edge spellings (fact fixtures have no
``exception:`` support) and the command-keyed ``find_results`` ``SimulatedHost``
seam (per-filter keying, default [], copy-on-read, ``gather_fact`` kwargs).
"""

import pytest

from reemote.drivers import gather_fact
from reemote.modules.files.files import (
    FindDirectories,
    FindFiles,
    FindLinks,
    _parse_size,
)
from tests.simulated_host import SimulatedHost


def test_parse_size_accepts_ints_and_unit_spellings():
    assert _parse_size(1024) == 1024
    assert _parse_size("1B") == 1
    assert _parse_size("1GB") == 10**9
    assert _parse_size("1GiB") == 2**30
    assert _parse_size("2 kb") == 2000
    assert _parse_size("0.5KB") == 500
    assert _parse_size("1TiB") == 2**40


@pytest.mark.parametrize("size", ["1PB", "abc", "", "MB", "1.2.3KB"])
def test_parse_size_rejects_bad_spellings(size):
    with pytest.raises(ValueError):
        _parse_size(size)


CONF_D = "/etc/datadog-agent/conf.d"


CONF_YAML_FIND = FindFiles.command(CONF_D, fname="conf.yaml", maxdepth=2)


TRACKED_HITS = [
    f"{CONF_D}/cpu/conf.yaml",
    f"{CONF_D}/memory/conf.yaml",
    f"{CONF_D}/legacy_check/conf.yaml",
]


async def test_find_reads_the_command_keyed_seam():
    # The rendered command is the key: the same start path under different
    # filters asks a different question and reads independently.
    host = SimulatedHost(name="h", find_results={CONF_YAML_FIND: TRACKED_HITS})
    assert await FindFiles.process(host, CONF_D, fname="conf.yaml", maxdepth=2) == (
        TRACKED_HITS
    )
    # A different filter combination is unseeded -> [].
    assert await FindFiles.process(host, CONF_D, fname="conf.yaml") == []
    assert await FindFiles.process(host, CONF_D) == []


async def test_find_seam_defaults_to_empty_and_bypasses_the_shell():
    # An empty store answers [] without any transport: the seam is the
    # whole read path for a SimulatedHost.
    host = SimulatedHost(name="h")
    assert await FindFiles.process(host, CONF_D, fname="conf.yaml") == []
    assert await FindDirectories.process(host, CONF_D) == []
    assert await FindLinks.process(host, CONF_D) == []


async def test_find_seam_returns_a_copy():
    host = SimulatedHost(name="h", find_results={CONF_YAML_FIND: TRACKED_HITS})
    hits = await FindFiles.process(host, CONF_D, fname="conf.yaml", maxdepth=2)
    hits.append("/injected")
    assert host.find_results[CONF_YAML_FIND] == TRACKED_HITS


async def test_find_gather_fact_forwards_path_and_filters():
    hosts = [
        SimulatedHost(name="web1", find_results={CONF_YAML_FIND: TRACKED_HITS}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(
        hosts, FindFiles, CONF_D, fname="conf.yaml", maxdepth=2
    ) == {"web1": TRACKED_HITS, "web2": []}
