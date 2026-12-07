# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for SSH connectivity error handling (``HostConnectionError``).

Two layers keep an asyncssh transport failure from leaking a raw traceback:
``Host.connect`` wraps the transport error into a generic
``HostConnectionError`` naming the host, and ``drivers.run_prepare`` merges the
per-host failures from a concurrent inventory into one aggregate naming every
unreachable host, while any other exception still propagates unchanged. The
cached transport is liveness-checked on every read and a mid-command drop is
wrapped by ``_run_shell`` (and cleared from the cache), so one lost
connection never strands the host for the rest of a run (issue #120).
"""

import sys
import types
from collections.abc import Generator

import pytest

from reemote import OperationRequest, op
from reemote.drivers import run, run_prepare
from reemote.hosts import Host, HostConnectionError
from reemote.modules import dnf


class UnreachableHost(Host):
    """A ``Host`` whose transport always fails with a wrapped connect error.

    Stands in for a real host that cannot be reached: ``run_shell`` raises the
    same ``HostConnectionError`` ``Host.connect`` would, so the driver-level
    aggregation can be exercised without opening a socket.
    """

    async def run_shell(self, shell: str) -> str:
        address = self.connection.get("address", "?")
        cause = ConnectionResetError(104, "Connection reset by peer")
        raise HostConnectionError([(self.name, address, cause)]) from cause


class BoomHost(Host):
    """A ``Host`` whose transport fails with an *unexpected* error."""

    async def run_shell(self, shell: str) -> str:
        raise RuntimeError("boom")


def deploy(host: Host) -> Generator[OperationRequest]:
    """A single fact-reading operation, enough to trigger the transport."""
    yield op(dnf.packages, name="Install httpd", packages=("httpd",))


def unreachable_factory(entry: dict) -> UnreachableHost:
    return UnreachableHost(name=entry["host"], connection=dict(entry["connection"]))


def _install_fake_asyncssh(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Install a stub ``asyncssh`` module and return it.

    The stub exposes an ``Error`` base (standing in for ``asyncssh.Error``),
    a ``DEVNULL`` marker for the channel stdin, and a ``connect`` coroutine
    the test replaces to raise or return whatever it needs.
    """
    module = types.ModuleType("asyncssh")

    class _FakeError(Exception):
        """Stand-in for ``asyncssh.Error``."""

    module.Error = _FakeError  # type: ignore[attr-defined]
    module.DEVNULL = object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "asyncssh", module)
    return module


class _FakeConn:
    """Minimal stand-in for ``asyncssh.SSHClientConnection``.

    ``is_closed`` answers the liveness probe ``Host.connect`` consults (the
    real asyncssh API has no ``is_active`` -- issue #121); a
    ``run_error`` makes every command raise it, standing in for a transport
    that drops between uses or mid-command.
    """

    def __init__(self, *, closed: bool = False, run_error: Exception | None = None):
        self.closed = closed
        self.run_error = run_error
        self.shells: list[str] = []

    def is_closed(self) -> bool:
        return self.closed

    async def run(self, shell: str, **kwargs: object):
        self.shells.append(shell)
        if self.run_error is not None:
            raise self.run_error
        return types.SimpleNamespace(exit_status=0, stdout="ok", stderr="")


# --- Host.connect wraps the transport error -----------------------------------


async def test_connect_wraps_os_error(monkeypatch: pytest.MonkeyPatch):
    module = _install_fake_asyncssh(monkeypatch)

    async def _connect(address, **kwargs):
        raise ConnectionResetError(104, "Connection reset by peer")

    module.connect = _connect  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})

    with pytest.raises(HostConnectionError) as excinfo:
        await host.connect()

    assert excinfo.value.host_names == ("web1",)
    assert isinstance(excinfo.value.__cause__, ConnectionResetError)


async def test_connect_wraps_asyncssh_error(monkeypatch: pytest.MonkeyPatch):
    # An asyncssh.Error (e.g. a host-key or authentication rejection) is not an
    # OSError, so this proves the second arm of the ``except`` clause catches it.
    module = _install_fake_asyncssh(monkeypatch)

    async def _connect(address, **kwargs):
        raise module.Error("host key not verifiable")  # type: ignore[attr-defined]

    module.connect = _connect  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})

    with pytest.raises(HostConnectionError) as excinfo:
        await host.connect()

    assert excinfo.value.host_names == ("web1",)
    assert isinstance(excinfo.value.__cause__, module.Error)  # type: ignore[attr-defined]


# --- The cached transport is liveness-checked (issue #120) ---------------------


async def test_connect_hands_back_an_active_cached_connection(
    monkeypatch: pytest.MonkeyPatch,
):
    module = _install_fake_asyncssh(monkeypatch)

    async def _connect(address, **kwargs):
        raise AssertionError("an alive cached transport must not trigger a reconnect")

    module.connect = _connect  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})
    live = _FakeConn()
    host._conn = live

    assert await host.connect() is live


async def test_connect_reopens_a_dead_cached_connection(monkeypatch: pytest.MonkeyPatch):
    # A transport that died between uses (server restart, dropped keepalive)
    # must not be handed back forever: the stale cache is dropped and a real
    # reconnect happens.
    module = _install_fake_asyncssh(monkeypatch)
    fresh = _FakeConn()

    async def _connect(address, **kwargs):
        return fresh

    module.connect = _connect  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})
    host._conn = _FakeConn(closed=True)

    assert await host.connect() is fresh


async def test_run_shell_wraps_a_lost_transport_and_the_host_recovers(
    monkeypatch: pytest.MonkeyPatch,
):
    # The sweep's php_versions undo shape: the transport is alive at the
    # liveness check, dies while running the command, and asyncssh raises its
    # ``ConnectionLost`` -- an ``OSError``. That must surface as the library's
    # ``HostConnectionError`` naming the host, with the dead transport dropped
    # so the *next* command reconnects instead of failing forever. No blind
    # retry of the failed command.
    module = _install_fake_asyncssh(monkeypatch)
    lost = OSError("SSH connection closed")
    dying = _FakeConn(run_error=lost)
    fresh = _FakeConn()
    conns = iter((dying, fresh))

    async def _connect(address, **kwargs):
        return next(conns)

    module.connect = _connect  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})

    with pytest.raises(HostConnectionError) as excinfo:
        await host.run_shell("apt-get purge php-common")
    assert excinfo.value.host_names == ("web1",)
    assert "10.0.0.1" in str(excinfo.value)
    assert excinfo.value.__cause__ is lost
    assert host._conn is None
    assert dying.shells == ["apt-get purge php-common"]  # ran once, not retried

    # The next call reconnects: the undo pass can complete.
    assert await host.run_shell("apt-get update") == "ok"
    assert fresh.shells == ["apt-get update"]


async def test_run_shell_wraps_an_asyncssh_error(monkeypatch: pytest.MonkeyPatch):
    # The second arm of the ``except``: an ``asyncssh.Error`` that is not an
    # ``OSError`` (e.g. a disconnect delivery error) is wrapped identically.
    module = _install_fake_asyncssh(monkeypatch)
    dropped = module.Error("Connection closed")  # type: ignore[attr-defined]
    host = Host(name="web1", connection={"address": "10.0.0.1"})
    host._conn = _FakeConn(run_error=dropped)

    with pytest.raises(HostConnectionError) as excinfo:
        await host._run_shell("true")

    assert excinfo.value.__cause__ is dropped
    assert host._conn is None


# --- run_prepare aggregates per-host failures ---------------------------------


async def test_run_prepare_reports_every_unreachable_host():
    hosts = [
        UnreachableHost(name="web1", connection={"address": "10.0.0.1"}),
        UnreachableHost(name="web2", connection={"address": "10.0.0.2"}),
    ]

    with pytest.raises(HostConnectionError) as excinfo:
        await run_prepare(hosts, deploy)

    err = excinfo.value
    assert err.host_names == ("web1", "web2")
    assert "2 hosts" in str(err)
    assert "web1" in str(err) and "web2" in str(err)
    assert isinstance(err.__cause__, ConnectionResetError)


async def test_run_prepare_reports_a_single_unreachable_host():
    hosts = [UnreachableHost(name="web1", connection={"address": "10.0.0.1"})]

    with pytest.raises(HostConnectionError) as excinfo:
        await run_prepare(hosts, deploy)

    assert excinfo.value.host_names == ("web1",)
    assert "1 host:" in str(excinfo.value)


async def test_run_prepare_propagates_non_connection_errors():
    hosts = [BoomHost(name="web1", connection={"address": "10.0.0.1"})]

    with pytest.raises(RuntimeError) as excinfo:
        await run_prepare(hosts, deploy)

    assert not isinstance(excinfo.value, HostConnectionError)
    assert "boom" in str(excinfo.value)


async def test_run_surfaces_the_aggregate_and_still_closes_hosts():
    inventory = [
        {"host": "web1", "family": "Ubuntu", "connection": {"address": "10.0.0.1"}},
        {"host": "web2", "family": "Ubuntu", "connection": {"address": "10.0.0.2"}},
    ]

    with pytest.raises(HostConnectionError) as excinfo:
        await run(inventory, deploy, host_factory=unreachable_factory)

    assert excinfo.value.host_names == ("web1", "web2")


# --- The optional hint channel -------------------------------------------------


def test_default_message_is_unchanged_and_a_hint_is_appended():
    cause = ConnectionResetError(104, "Connection reset by peer")
    failures = [("web1", "10.0.0.1", cause)]

    plain = HostConnectionError(failures)
    assert plain.hint is None
    assert str(plain) == "SSH connectivity error on 1 host: web1 (10.0.0.1)"

    hinted = HostConnectionError(failures, hint="create the container first")
    assert str(hinted) == (
        "SSH connectivity error on 1 host: web1 (10.0.0.1)\ncreate the container first"
    )
    # A hint is connector-authored guidance, never detail scraped from the cause.
    assert "Connection reset by peer" not in str(hinted)


def test_aggregate_keeps_distinct_hints_and_deduplicates():
    cause = ConnectionResetError(104, "Connection reset by peer")
    first = HostConnectionError([("web1", "10.0.0.1", cause)], hint="alpha")
    second = HostConnectionError([("web2", "10.0.0.2", cause)], hint="alpha")
    third = HostConnectionError([("web3", "10.0.0.3", cause)], hint="beta")
    plain = HostConnectionError([("web4", "10.0.0.4", cause)])

    merged = HostConnectionError.aggregate([first, second, third, plain])

    assert merged.hint == "alpha\nbeta"
    assert str(merged).count("alpha") == 1
    assert merged.host_names == ("web1", "web2", "web3", "web4")
    # An inventory with no guidance at all keeps the bare generic message.
    assert HostConnectionError.aggregate([plain]).hint is None
