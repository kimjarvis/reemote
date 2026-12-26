# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the ``File``, ``Directory``, ``Link`` and ``SameFile`` SimulatedHost seams.

Real-transport command construction and stat/``ls -ld`` parsing (including the
pyinfra baseline fixtures and parser edge cases) are covered by the YAML
fixtures under ``tests/fixtures/modules/files/{File,Directory,Link,SameFile}/``.
This module retains what the fixture harness does not model: the separate
``file_stats`` / ``directory_stats`` / ``link_stats`` / ``same_files`` seams
(three-way dict/False/None answers, caller-path keying, copy-on-read, symmetry
and shell bypass), typed-sibling command inheritance, and ``gather_fact``
argument forwarding.
"""

from datetime import datetime

from reemote.drivers import gather_fact
from reemote.modules.files.files import Directory, File, Link, SameFile
from tests.simulated_host import SimulatedHost

EPOCH = datetime(1970, 1, 1)


STAT = {
    "user": "root",
    "group": "root",
    "mode": 644,
    "atime": datetime(2020, 7, 15, 9, 19, 27),
    "mtime": datetime(2020, 7, 15, 9, 19, 27),
    "ctime": EPOCH,
    "size": 127,
}


async def test_file_reads_the_simulated_seam():
    host = SimulatedHost(name="h", file_stats={"/etc/hosts": STAT, "/etc": False})
    assert await File.process(host, "/etc/hosts") == STAT
    # A non-file path reads as False, an absent key as None -- the same
    # three answers the real transport's guard/stat chain produces.
    assert await File.process(host, "/etc") is False
    assert await File.process(host, "/no/such/file") is None


async def test_file_seam_is_keyed_by_the_caller_supplied_path():
    # The command leaves ~/ for the remote shell, so the seam keys on the
    # path string the caller passed, tilde prefix included.
    host = SimulatedHost(name="h", file_stats={"~/.bashrc": STAT})
    assert await File.process(host, "~/.bashrc") == STAT
    assert await File.process(host, "/root/.bashrc") is None


async def test_file_seam_returns_a_copy():
    host = SimulatedHost(name="h", file_stats={"/etc/hosts": STAT})
    stats = await File.process(host, "/etc/hosts")
    stats["mode"] = 777
    assert host.file_stats["/etc/hosts"]["mode"] == 644


async def test_file_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", file_stats={"/etc/hosts": STAT}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, File, "/etc/hosts") == {
        "web1": STAT,
        "web2": None,
    }


def test_directory_command_is_files_command():
    # The baseline's Directory subclasses File without touching the command;
    # the same guard/stat/ls chain (tilde branch included) is inherited.
    assert Directory.command("/etc") == File.command("/etc")
    assert Directory.command("~/My Documents") == File.command("~/My Documents")


DIR_STAT = {
    "user": "root",
    "group": "root",
    "mode": 755,
    "atime": datetime(2020, 7, 15, 9, 16, 23),
    "mtime": datetime(2020, 7, 15, 9, 16, 23),
    "ctime": EPOCH,
    "size": 4096,
}


async def test_directory_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", directory_stats={"/etc": DIR_STAT, "/etc/hosts": False}
    )
    assert await Directory.process(host, "/etc") == DIR_STAT
    # A non-directory path reads as False, an absent key as None -- the
    # same three answers the real transport's guard/stat chain produces.
    assert await Directory.process(host, "/etc/hosts") is False
    assert await Directory.process(host, "/no/such/dir") is None


async def test_directory_seam_is_separate_from_file_stats():
    # A metadata dict carries no type flag, so the two typed facts read
    # separate stores: the same path can be a directory to Directory and
    # a non-file (False) to File.
    host = SimulatedHost(
        name="h",
        file_stats={"/etc": False},
        directory_stats={"/etc": DIR_STAT},
    )
    assert await Directory.process(host, "/etc") == DIR_STAT
    assert await File.process(host, "/etc") is False


async def test_directory_seam_is_keyed_by_the_caller_supplied_path():
    # The command leaves ~/ for the remote shell, so the seam keys on the
    # path string the caller passed, tilde prefix included.
    host = SimulatedHost(name="h", directory_stats={"~/Projects": DIR_STAT})
    assert await Directory.process(host, "~/Projects") == DIR_STAT
    assert await Directory.process(host, "/root/Projects") is None


async def test_directory_seam_returns_a_copy():
    host = SimulatedHost(name="h", directory_stats={"/etc": DIR_STAT})
    stats = await Directory.process(host, "/etc")
    stats["mode"] = 777
    assert host.directory_stats["/etc"]["mode"] == 755


async def test_directory_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", directory_stats={"/etc": DIR_STAT}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Directory, "/etc") == {
        "web1": DIR_STAT,
        "web2": None,
    }


def test_link_command_is_files_command():
    # The baseline's Link subclasses File without touching the command; the
    # same guard/stat/ls chain (tilde branch included) is inherited.
    assert Link.command("/usr/bin/vi") == File.command("/usr/bin/vi")
    assert Link.command("~/My Documents") == File.command("~/My Documents")


LINK_STAT = {
    "user": "root",
    "group": "root",
    "mode": 777,
    "atime": datetime(2020, 7, 15, 9, 19, 34),
    "mtime": datetime(2020, 7, 15, 9, 19, 30),
    "ctime": EPOCH,
    "size": 12,
    "link_target": "/bin/busybox",
}


async def test_link_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h", link_stats={"/usr/bin/vi": LINK_STAT, "/etc/hosts": False}
    )
    assert await Link.process(host, "/usr/bin/vi") == LINK_STAT
    # A non-link path reads as False, an absent key as None -- the same
    # three answers the real transport's guard/stat chain produces.
    assert await Link.process(host, "/etc/hosts") is False
    assert await Link.process(host, "/no/such/link") is None


async def test_link_seam_is_separate_from_file_and_directory_stats():
    # A metadata dict carries no type flag, so the three typed facts read
    # separate stores: the same path can be a link to Link and a non-file
    # (False) to File, without either store answering for the other.
    host = SimulatedHost(
        name="h",
        file_stats={"/usr/bin/vi": False},
        link_stats={"/usr/bin/vi": LINK_STAT},
    )
    assert await Link.process(host, "/usr/bin/vi") == LINK_STAT
    assert await File.process(host, "/usr/bin/vi") is False
    assert await Directory.process(host, "/usr/bin/vi") is None


async def test_link_seam_is_keyed_by_the_caller_supplied_path():
    # The command leaves ~/ for the remote shell, so the seam keys on the
    # path string the caller passed, tilde prefix included.
    host = SimulatedHost(name="h", link_stats={"~/current": LINK_STAT})
    assert await Link.process(host, "~/current") == LINK_STAT
    assert await Link.process(host, "/root/current") is None


async def test_link_seam_returns_a_copy():
    host = SimulatedHost(name="h", link_stats={"/usr/bin/vi": LINK_STAT})
    stats = await Link.process(host, "/usr/bin/vi")
    stats["link_target"] = "/elsewhere"
    assert host.link_stats["/usr/bin/vi"]["link_target"] == "/bin/busybox"


async def test_link_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", link_stats={"/usr/bin/vi": LINK_STAT}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Link, "/usr/bin/vi") == {
        "web1": LINK_STAT,
        "web2": None,
    }


async def test_same_file_reads_the_simulated_seam():
    host = SimulatedHost(name="h", same_files={("/foo/hardlink", "/foo/file")})
    assert await SameFile.process(host, "/foo/hardlink", "/foo/file") is True
    assert await SameFile.process(host, "/foo/other", "/foo/file") is False


async def test_same_file_seam_is_symmetric():
    # ``-ef`` asks a symmetric question, so the seam answers whichever way
    # the pair is stored -- a hard link is no more "of" one name than the
    # other, and the simulated ln makes no ordering promise.
    host = SimulatedHost(name="h", same_files={("/foo/hardlink", "/foo/file")})
    assert await SameFile.process(host, "/foo/file", "/foo/hardlink") is True


async def test_same_file_seam_bypasses_the_shell():
    # A SimulatedHost never shells out: an empty store answers False
    # without any command recorded (the seam is the whole read path).
    host = SimulatedHost(name="h")
    assert await SameFile.process(host, "/foo/hardlink", "/foo/file") is False


async def test_same_file_gather_fact_forwards_both_arguments():
    hosts = [
        SimulatedHost(name="web1", same_files={("/foo/hardlink", "/foo/file")}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, SameFile, "/foo/hardlink", "/foo/file") == {
        "web1": True,
        "web2": False,
    }
