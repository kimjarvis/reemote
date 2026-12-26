# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the hash fact family's ``SimulatedHost`` seams and ``gather_fact``.

Real-transport command chains and digest parsing for ``Sha256File``,
``Sha384File``, ``Md5File`` and ``RemoteFileSha1`` (including wrong-length,
non-hex and uppercase cases) live in the YAML fixtures under
``tests/fixtures/modules/files/{Sha256File,Sha384File,Md5File,Sha1File}/``
(``Sha1File`` is an alias leaf targeting ``RemoteFileSha1``). Retained here:
the ``remote_files``-derived ``SimulatedHost`` seam and ``gather_fact``
argument forwarding.
"""

import hashlib

from reemote.drivers import gather_fact
from reemote.modules.files.files import Md5File, RemoteFileSha1, Sha256File, Sha384File
from tests.simulated_host import SimulatedHost


async def test_hash_family_derives_from_the_remote_files_store():
    # The shared content store answers at zero wiring cost: the digest is
    # hashlib over the stored bytes, exactly as the real tool reads them.
    host = SimulatedHost(name="h", remote_files={"/f": b"hello"})
    assert await Sha256File.process(host, "/f") == hashlib.sha256(b"hello").hexdigest()
    assert await Sha384File.process(host, "/f") == hashlib.sha384(b"hello").hexdigest()
    assert await Md5File.process(host, "/f") == hashlib.md5(b"hello").hexdigest()
    # An absent path reads None, like the guarded real transport.
    assert await Sha256File.process(host, "/no/such") is None


async def test_remote_file_sha1_derives_from_the_remote_files_store():
    # The same remote_files content store answers both facts, each with its algorithm.
    digest = hashlib.sha1(b"hello").hexdigest()
    sim = SimulatedHost(name="h", remote_files={"/f": b"hello"})
    assert await RemoteFileSha1.process(sim, "/f") == digest
    assert await Sha256File.process(sim, "/f") == hashlib.sha256(b"hello").hexdigest()


async def test_hash_gather_fact_forwards_the_path():
    hosts = [
        SimulatedHost(name="web1", remote_files={"/f": b"hello"}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, Sha256File, "/f") == {
        "web1": hashlib.sha256(b"hello").hexdigest(),
        "web2": None,
    }
