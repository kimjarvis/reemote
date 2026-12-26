# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for ``FindFilesInfo`` and ``DirectoryEntries`` SimulatedHost seams.

Real-transport command construction and ``-printf`` row parsing for
``FindFilesInfo`` and ``DirectoryEntries`` live in the YAML fixtures under
``tests/fixtures/modules/files/{FindFilesInfo,DirectoryEntries}/``. Retained
here: the ``found_files`` (command-keyed) and ``directory_entries``
(path-keyed) seams (defaults, per-dict copy-on-read) and ``gather_fact``
forwarding.
"""

from datetime import datetime

from reemote.drivers import gather_fact
from reemote.modules.files.files import DirectoryEntries, FindFilesInfo
from tests.simulated_host import SimulatedHost

MTIME = datetime(2020, 7, 15, 9, 19, 27)


CONF_D = "/etc/datadog-agent/conf.d"


INFO_FIND = FindFilesInfo.command(CONF_D, fname="conf.yaml", maxdepth=2)


FOUND = [
    {
        "path": f"{CONF_D}/cpu/conf.yaml",
        "size": 20,
        "mode": 644,
        "user": "dd-agent",
        "group": "dd-agent",
        "mtime": MTIME,
    }
]


async def test_find_files_info_reads_the_command_keyed_seam():
    host = SimulatedHost(name="h", found_files={INFO_FIND: FOUND})
    assert (
        await FindFilesInfo.process(host, CONF_D, fname="conf.yaml", maxdepth=2)
        == FOUND
    )
    # A different filter combination is a different question -> [].
    assert await FindFilesInfo.process(host, CONF_D) == []


async def test_find_files_info_seam_defaults_to_empty():
    assert await FindFilesInfo.process(SimulatedHost(name="h"), CONF_D) == []


async def test_find_files_info_seam_returns_per_dict_copies():
    host = SimulatedHost(name="h", found_files={INFO_FIND: FOUND})
    entries = await FindFilesInfo.process(host, CONF_D, fname="conf.yaml", maxdepth=2)
    entries[0]["size"] = 999
    entries.append({"path": "/injected"})
    assert host.found_files[INFO_FIND] == FOUND


async def test_find_files_info_gather_fact_forwards_path_and_filters():
    hosts = [
        SimulatedHost(name="web1", found_files={INFO_FIND: FOUND}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(
        hosts, FindFilesInfo, CONF_D, fname="conf.yaml", maxdepth=2
    ) == {"web1": FOUND, "web2": []}


LIST_D = "/etc/apt/sources.list.d"


ENTRIES = [
    {"name": "datadog.list", "type": "file"},
    {"name": "legacy.list", "type": "file"},
]


async def test_directory_entries_reads_the_path_keyed_seam():
    # The command has no filters, so the path alone identifies the
    # question -- unlike the command-keyed find seams.
    host = SimulatedHost(name="h", directory_entries={LIST_D: ENTRIES})
    assert await DirectoryEntries.process(host, LIST_D) == ENTRIES
    assert await DirectoryEntries.process(host, "/elsewhere") == []


async def test_directory_entries_seam_defaults_to_empty():
    assert await DirectoryEntries.process(SimulatedHost(name="h"), LIST_D) == []


async def test_directory_entries_seam_returns_per_dict_copies():
    host = SimulatedHost(name="h", directory_entries={LIST_D: ENTRIES})
    entries = await DirectoryEntries.process(host, LIST_D)
    entries[0]["name"] = "mutated"
    entries.append({"name": "injected", "type": "file"})
    assert host.directory_entries[LIST_D] == ENTRIES


async def test_directory_entries_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", directory_entries={LIST_D: ENTRIES}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, DirectoryEntries, LIST_D) == {
        "web1": ENTRIES,
        "web2": [],
    }
