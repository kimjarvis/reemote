# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the ``Socket`` fact's command inheritance and SimulatedHost seam.

Real-transport socket row parsing and False/None answers live in the YAML
fixtures under ``tests/fixtures/modules/files/Socket/`` (and ``File``'s socket
rejection under ``File/``). Retained here: ``Socket``/``File`` command identity
and the ``socket_stats`` seam (separation from ``file_stats``, tilde keying,
copy-on-read) and ``gather_fact`` forwarding.
"""

from datetime import datetime

from reemote.drivers import gather_fact
from reemote.modules.files.files import File, Socket
from tests.simulated_host import SimulatedHost

EPOCH = datetime(1970, 1, 1)


SOCKET_STAT = {
    "user": "root",
    "group": "root",
    "mode": 777,
    "atime": datetime(2020, 7, 15, 9, 19, 27),
    "mtime": datetime(2020, 7, 15, 9, 19, 27),
    "ctime": EPOCH,
    "size": 0,
}


def test_socket_command_is_files_command():
    # The baseline's Socket subclasses File without touching the command; the
    # same guard/stat/ls chain (tilde branch included) is inherited.
    assert Socket.command("/var/run/docker.sock") == File.command(
        "/var/run/docker.sock"
    )
    assert Socket.command("~/agent.sock") == File.command("~/agent.sock")


async def test_socket_reads_the_simulated_seam():
    host = SimulatedHost(
        name="h",
        socket_stats={"/var/run/docker.sock": SOCKET_STAT, "/etc/hosts": False},
    )
    assert await Socket.process(host, "/var/run/docker.sock") == SOCKET_STAT
    # A non-socket path reads as False, an absent key as None -- the same
    # three answers the real transport's guard/stat chain produces.
    assert await Socket.process(host, "/etc/hosts") is False
    assert await Socket.process(host, "/no/such.sock") is None


async def test_socket_seam_is_separate_from_file_stats():
    # A metadata dict carries no type flag, so file_stats alone cannot
    # answer the socket-typed question for the same path (the
    # Directory/Link precedent).
    host = SimulatedHost(
        name="h",
        file_stats={"/var/run/docker.sock": False},
        socket_stats={"/var/run/docker.sock": SOCKET_STAT},
    )
    assert await Socket.process(host, "/var/run/docker.sock") == SOCKET_STAT
    assert await File.process(host, "/var/run/docker.sock") is False


async def test_socket_seam_is_keyed_by_the_caller_supplied_path():
    # The command leaves ~/ for the remote shell, so the seam keys on the
    # path string the caller passed, tilde prefix included.
    host = SimulatedHost(name="h", socket_stats={"~/agent.sock": SOCKET_STAT})
    assert await Socket.process(host, "~/agent.sock") == SOCKET_STAT
    assert await Socket.process(host, "/root/agent.sock") is None


async def test_socket_seam_returns_a_copy():
    host = SimulatedHost(name="h", socket_stats={"/var/run/docker.sock": SOCKET_STAT})
    stats = await Socket.process(host, "/var/run/docker.sock")
    stats["mode"] = 660
    assert host.socket_stats["/var/run/docker.sock"]["mode"] == 777


async def test_socket_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", socket_stats={"/var/run/docker.sock": SOCKET_STAT}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Socket, "/var/run/docker.sock") == {
        "web1": SOCKET_STAT,
        "web2": None,
    }
